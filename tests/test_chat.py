import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from zayona.app import create_app
from zayona.chat import BusyError, ChatService
from zayona.config import Settings
from zayona.context import ContextTooLargeError, build_context
from zayona.db import init_database
from zayona.ollama_provider import OllamaProvider
from zayona.provider import (
    ChatChunk,
    GenerationOptions,
    ModelInfo,
    ModelNotFoundError,
    ProviderError,
    ProviderTimeout,
    ProviderUnavailable,
)
from zayona.repository import ConversationRepo

STATS = {"eval_count": 10, "eval_duration": 500_000_000, "done_reason": "stop"}


class FakeProvider:
    """Scripted provider. Script items: str=token, number=sleep, 'HANG', Exception=raise."""

    def __init__(self, script=("Hello", " world"), models=("qwen3.5:4b",)):
        self.script, self.models, self.calls, self.unloaded = list(script), list(models), [], []
        self.loaded = []
        self.unavailable = False
        self.open_streams = 0

    async def list_models(self):
        if self.unavailable:
            raise ProviderUnavailable("Cannot connect to Ollama")
        return [ModelInfo(m, 123) for m in self.models]

    async def stream_chat(self, model, messages, options, tools=None):
        self.calls.append({"model": model, "messages": messages, "options": options})
        self.open_streams += 1
        try:
            for item in self.script:
                if isinstance(item, Exception):
                    raise item
                if item == "HANG":
                    await asyncio.Event().wait()
                elif isinstance(item, (int, float)):
                    await asyncio.sleep(item)
                else:
                    yield ChatChunk(content=item)
            yield ChatChunk(done=True, stats=STATS)
        finally:
            await asyncio.sleep(0.05)  # closing a real HTTP connection is asynchronous too
            self.open_streams -= 1

    async def load(self, model, keep_alive):
        if self.unavailable:
            raise ProviderUnavailable("Cannot connect to Ollama")
        self.loaded.append((model, keep_alive))

    async def unload(self, model):
        self.unloaded.append(model)

    async def aclose(self):
        pass


def settings_for(tmp_path, **kw) -> Settings:
    return Settings(
        data_dir=tmp_path, _env_file=None, ollama_url="http://127.0.0.1:1", ollama_timeout_s=0.2, **kw
    )


def sse(client, cid, content="hi", **extra):
    with client.stream("POST", f"/conversations/{cid}/chat", json={"content": content, **extra}) as r:
        if r.status_code != 200:
            r.read()
            return r.status_code, r.json()
        return 200, [json.loads(line[6:]) for line in r.iter_lines() if line.startswith("data: ")]


@pytest.fixture
def env(tmp_path):
    provider = FakeProvider()
    with TestClient(create_app(settings_for(tmp_path), provider=provider)) as client:
        cid = client.post("/conversations", json={"title": "t"}).json()["id"]
        yield client, cid, provider


def messages_of(client, cid):
    return [(m["role"], m["content"]) for m in client.get(f"/conversations/{cid}").json()["messages"]]


# ---- streaming API --------------------------------------------------------


def test_streams_tokens_and_saves_both_messages(env):
    client, cid, provider = env
    status, events = sse(client, cid, "hi there")
    assert status == 200
    assert [e["type"] for e in events] == ["start", "token", "token", "done"]
    assert [e["content"] for e in events if e["type"] == "token"] == ["Hello", " world"]
    done = events[-1]
    assert done["stopped"] is None and done["stats"]["tokens"] == 10 and done["stats"]["tokens_per_s"] == 20.0
    assert messages_of(client, cid) == [("user", "hi there"), ("assistant", "Hello world")]
    sent = provider.calls[0]["messages"]
    assert sent[0]["role"] == "system" and sent[-1] == {"role": "user", "content": "hi there"}


def test_context_is_maintained_across_turns(env):
    client, cid, provider = env
    sse(client, cid, "first")
    sse(client, cid, "second")
    second_call = provider.calls[1]["messages"]
    assert [(m["role"], m["content"]) for m in second_call[1:]] == [
        ("user", "first"),
        ("assistant", "Hello world"),
        ("user", "second"),
    ]


def test_thinking_off_by_default_and_hidden(env):
    client, cid, provider = env
    sse(client, cid)
    opts = provider.calls[0]["options"]
    assert opts.think is False and opts.max_tokens == 1024 and opts.num_ctx == 4096


def test_thinking_stream_shown_only_when_enabled(tmp_path):
    class Thinker(FakeProvider):
        async def stream_chat(self, model, messages, options):
            yield ChatChunk(thinking="hmm")
            yield ChatChunk(content="answer")
            yield ChatChunk(done=True, stats=STATS)

    with TestClient(create_app(settings_for(tmp_path), provider=Thinker())) as client:
        cid = client.post("/conversations", json={}).json()["id"]
        _, off = sse(client, cid, think=False)
        _, on = sse(client, cid, think=True)
        assert "thinking" not in [e["type"] for e in off]
        assert "thinking" in [e["type"] for e in on]
        assert messages_of(client, cid)[1] == ("assistant", "answer")  # thinking is never stored


def test_request_overrides_are_applied(env):
    client, cid, provider = env
    sse(client, cid, temperature=0.1, max_tokens=64, think=True)
    o = provider.calls[0]["options"]
    assert (o.temperature, o.max_tokens, o.think) == (0.1, 64, True)


def test_model_selection_is_persisted_and_reused(tmp_path):
    provider = FakeProvider(models=("qwen3.5:4b", "other:1b"))
    with TestClient(create_app(settings_for(tmp_path), provider=provider)) as client:
        cid = client.post("/conversations", json={}).json()["id"]
        sse(client, cid)
        assert provider.calls[-1]["model"] == "qwen3.5:4b"  # server default
        sse(client, cid, model="other:1b")
        assert client.get(f"/conversations/{cid}").json()["model"] == "other:1b"
        sse(client, cid)
        assert provider.calls[-1]["model"] == "other:1b"  # remembered for the conversation
        assert client.patch(f"/conversations/{cid}", json={"model": "qwen3.5:4b"}).json()["model"] == "qwen3.5:4b"
        sse(client, cid)
        assert provider.calls[-1]["model"] == "qwen3.5:4b"


def test_patch_requires_a_field(env):
    client, cid, _ = env
    assert client.patch(f"/conversations/{cid}", json={}).status_code == 422


def test_unknown_model_is_404_and_nothing_saved(env):
    client, cid, _ = env
    status, body = sse(client, cid, model="nope:1b")
    assert status == 404 and "not installed" in body["detail"]
    assert messages_of(client, cid) == []


def test_ollama_down_is_503_and_nothing_saved(env):
    client, cid, provider = env
    provider.unavailable = True
    status, body = sse(client, cid)
    assert status == 503 and "Cannot connect" in body["detail"]
    assert messages_of(client, cid) == []


def test_unknown_conversation_and_bad_input(env):
    client, cid, _ = env
    assert sse(client, "nope")[0] == 404
    assert client.post(f"/conversations/{cid}/chat", json={"content": ""}).status_code == 422
    assert client.post(f"/conversations/{cid}/chat", json={"content": "x", "temperature": 5}).status_code == 422
    assert client.post(f"/conversations/{cid}/chat", json={"content": "x", "max_tokens": 1}).status_code == 422


def test_message_too_large_for_context_is_413(env):
    client, cid, _ = env
    status, body = sse(client, cid, "x" * 20_000)
    assert status == 413 and "too long" in body["detail"]
    assert messages_of(client, cid) == []


def test_midstream_error_keeps_partial_reply(tmp_path):
    provider = FakeProvider(script=["Partial", ProviderError("boom")])
    with TestClient(create_app(settings_for(tmp_path), provider=provider)) as client:
        cid = client.post("/conversations", json={}).json()["id"]
        _, events = sse(client, cid)
        err = events[-1]
        assert err["type"] == "error" and err["code"] == "provider_error" and err["partial_saved"] is True
        assert messages_of(client, cid) == [("user", "hi"), ("assistant", "Partial")]
        provider.script = [ProviderUnavailable("gone")]
        _, events = sse(client, cid, "again")
        assert events[-1]["code"] == "unavailable" and events[-1]["partial_saved"] is False
        assert messages_of(client, cid)[-1] == ("user", "again")  # user message kept, no empty reply
        # and the service recovers for the next request
        provider.script = ["ok"]
        assert sse(client, cid, "third")[1][-1]["type"] == "done"


def test_empty_model_output_is_reported_not_saved(tmp_path):
    with TestClient(create_app(settings_for(tmp_path), provider=FakeProvider(script=[]))) as client:
        cid = client.post("/conversations", json={}).json()["id"]
        _, events = sse(client, cid)
        assert events[-1]["code"] == "empty_response"
        assert messages_of(client, cid) == [("user", "hi")]


def test_generation_timeout_saves_partial(tmp_path):
    provider = FakeProvider(script=["Slow", "HANG"])
    settings = settings_for(tmp_path, generation_timeout_s=0.5)
    with TestClient(create_app(settings, provider=provider)) as client:
        cid = client.post("/conversations", json={}).json()["id"]
        _, events = sse(client, cid)
        assert events[-1]["code"] == "timeout" and events[-1]["partial_saved"] is True
        assert messages_of(client, cid)[-1] == ("assistant", "Slow")
        provider.script = ["fine"]
        assert sse(client, cid, "next")[1][-1]["type"] == "done"  # slot was released


def test_cancel_endpoint_when_idle(env):
    client, cid, _ = env
    assert client.post(f"/conversations/{cid}/cancel").json() == {"cancelled": False}


def test_model_warmup_endpoint(env):
    client, _, provider = env
    assert client.post("/models/load", json={}).json() == {"loaded": "qwen3.5:4b"}
    assert provider.loaded == [("qwen3.5:4b", "5m")]
    provider.unavailable = True
    assert client.post("/models/load", json={}).status_code == 503


def test_models_endpoints(env):
    client, _, provider = env
    body = client.get("/models").json()
    assert body["default_model"] == "qwen3.5:4b" and body["models"] == [{"name": "qwen3.5:4b", "size_bytes": 123}]
    assert client.post("/models/unload", json={}).json() == {"unloaded": "qwen3.5:4b"}
    assert provider.unloaded == ["qwen3.5:4b"]
    provider.unavailable = True
    assert client.get("/models").status_code == 503


# ---- service-level: cancellation, disconnect, concurrency --------------------


@pytest.fixture
def service(tmp_path):
    settings = settings_for(tmp_path)
    engine = init_database(settings)
    from sqlalchemy.orm import sessionmaker

    sf = sessionmaker(engine, expire_on_commit=False)
    with sf() as s:
        cid = ConversationRepo(s).create("svc").id
    provider = FakeProvider(script=["Par", "tial", "HANG"])
    yield ChatService(settings, provider, sf), sf, cid, provider
    engine.dispose()


def saved(sf, cid):
    with sf() as s:
        return [(m.role, m.content) for m in ConversationRepo(s).messages(cid)]


async def test_cancel_stops_generation_and_keeps_partial(service):
    svc, sf, cid, _ = service
    gen = await svc.prepare(cid, "go")
    events = []

    async def consume():
        async for e in svc.run(gen):
            events.append(e)

    task = asyncio.create_task(consume())
    while not any(e["type"] == "token" and e["content"] == "tial" for e in events):
        await asyncio.sleep(0.01)
    assert svc.cancel(cid) is True
    await asyncio.wait_for(task, 2)
    assert events[-1]["type"] == "done" and events[-1]["stopped"] == "cancelled"
    assert saved(sf, cid) == [("user", "go"), ("assistant", "Partial")]
    assert svc._current is None


async def test_only_one_generation_at_a_time(service):
    svc, sf, cid, _ = service
    gen = await svc.prepare(cid, "one")
    agen = svc.run(gen)
    await agen.__anext__()  # start event; generation now holds the slot
    with pytest.raises(BusyError):
        await svc.prepare(cid, "two")
    await agen.aclose()
    assert svc._current is None
    await svc.prepare(cid, "three")  # free again


async def test_client_disconnect_saves_partial_and_frees_slot(service):
    svc, sf, cid, _ = service
    gen = await svc.prepare(cid, "go")
    got = []

    async def consume():
        async for e in svc.run(gen):
            got.append(e)

    task = asyncio.create_task(consume())
    while sum(e["type"] == "token" for e in got) < 2:
        await asyncio.sleep(0.01)
    task.cancel()  # what Starlette does when the HTTP client goes away
    with pytest.raises(asyncio.CancelledError):
        await task
    assert svc._current is None
    assert saved(sf, cid)[-1] == ("assistant", "Partial")


async def test_shutdown_cancels_running_generation(service):
    svc, sf, cid, _ = service
    gen = await svc.prepare(cid, "go")
    task = asyncio.create_task(_drain(svc.run(gen)))
    await asyncio.sleep(0.1)
    await svc.shutdown()
    await asyncio.wait_for(task, 2)
    assert svc._current is None


async def _drain(agen):
    return [e async for e in agen]


# ---- context building -----------------------------------------------------


def test_context_keeps_newest_and_reports_dropped():
    history = [("user", "a" * 600), ("assistant", "b" * 600), ("user", "c" * 600), ("assistant", "d" * 600), ("user", "e")]
    msgs, dropped = build_context(history, "sys", num_ctx=1000, max_tokens=300)
    assert msgs[0] == {"role": "system", "content": "sys"}
    assert msgs[-1]["content"] == "e" and dropped > 0
    assert msgs[1]["role"] == "user"  # never starts on an orphaned assistant reply


def test_context_keeps_everything_when_it_fits():
    msgs, dropped = build_context([("user", "hi"), ("assistant", "yo"), ("user", "ok")], "sys", 4096, 1024)
    assert dropped == 0 and len(msgs) == 4


def test_context_rejects_oversized_latest_message_and_tiny_window():
    with pytest.raises(ContextTooLargeError):
        build_context([("user", "x" * 50_000)], "sys", 4096, 1024)
    with pytest.raises(ContextTooLargeError):
        build_context([("user", "hi")], "sys", 512, 480)


# ---- config / local-only policy ---------------------------------------------


@pytest.mark.parametrize("url", ["https://api.openai.com", "http://192.168.1.5:11434", "http://example.com", "ftp://127.0.0.1"])
def test_remote_ollama_urls_rejected(tmp_path, url):
    with pytest.raises(ValidationError, match="ollama_url"):
        Settings(data_dir=tmp_path, _env_file=None, ollama_url=url)


@pytest.mark.parametrize("value", ["forever", "5", "-2", "5 m"])
def test_bad_keep_alive_rejected(tmp_path, value):
    with pytest.raises(ValidationError):
        Settings(data_dir=tmp_path, _env_file=None, keep_alive=value)


def test_good_keep_alive_and_trailing_slash(tmp_path):
    s = Settings(data_dir=tmp_path, _env_file=None, keep_alive="30s", ollama_url="http://localhost:11434/")
    assert s.keep_alive == "30s" and s.ollama_url == "http://localhost:11434"


# ---- OllamaProvider against a mocked HTTP layer ---------------------------------


def ndjson(*objs) -> bytes:
    return ("\n".join(json.dumps(o) for o in objs) + "\n").encode()


def provider_for(handler, tmp_path):
    return OllamaProvider(settings_for(tmp_path), transport=httpx.MockTransport(handler))


OPTS = GenerationOptions(num_ctx=4096, temperature=0.5, max_tokens=99, think=False, keep_alive="5m")
MSGS = [{"role": "user", "content": "hi"}]


async def collect(provider):
    return [c async for c in provider.stream_chat("m", MSGS, OPTS)]


async def test_ollama_parses_stream_and_sends_expected_payload(tmp_path):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        seen["path"] = request.url.path
        return httpx.Response(
            200,
            content=ndjson(
                {"message": {"role": "assistant", "content": "Hel"}, "done": False},
                {"message": {"role": "assistant", "content": "lo", "thinking": "t"}, "done": False},
                {"message": {"content": ""}, "done": True, "done_reason": "stop", "eval_count": 5, "eval_duration": 10**9},
            ),
        )

    chunks = await collect(provider_for(handler, tmp_path))
    assert [c.content for c in chunks] == ["Hel", "lo", ""] and chunks[1].thinking == "t"
    assert chunks[-1].done and chunks[-1].stats["eval_count"] == 5
    b = seen["body"]
    assert seen["path"] == "/api/chat" and b["stream"] is True and b["think"] is False and b["keep_alive"] == "5m"
    assert b["options"] == {"num_ctx": 4096, "temperature": 0.5, "num_predict": 99}


async def test_ollama_model_not_found(tmp_path):
    handler = lambda r: httpx.Response(404, json={"error": "model 'm' not found"})
    with pytest.raises(ModelNotFoundError, match="not found"):
        await collect(provider_for(handler, tmp_path))


async def test_ollama_connect_and_timeout_errors(tmp_path):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ProviderUnavailable, match="ollama serve"):
        await collect(provider_for(refuse, tmp_path))
    with pytest.raises(ProviderTimeout):
        await collect(provider_for(slow, tmp_path))
    with pytest.raises(ProviderUnavailable):
        await provider_for(refuse, tmp_path).list_models()


async def test_ollama_error_line_and_truncated_stream(tmp_path):
    err = lambda r: httpx.Response(200, content=ndjson({"message": {"content": "a"}, "done": False}, {"error": "out of memory"}))
    with pytest.raises(ProviderError, match="out of memory"):
        await collect(provider_for(err, tmp_path))
    cut = lambda r: httpx.Response(200, content=ndjson({"message": {"content": "a"}, "done": False}))
    with pytest.raises(ProviderError, match="before the reply finished"):
        await collect(provider_for(cut, tmp_path))
    junk = lambda r: httpx.Response(200, content=b"not json\n")
    with pytest.raises(ProviderError, match="unreadable"):
        await collect(provider_for(junk, tmp_path))
    server_err = lambda r: httpx.Response(500, json={"error": "kaboom"})
    with pytest.raises(ProviderError, match="500.*kaboom"):
        await collect(provider_for(server_err, tmp_path))


async def test_ollama_retries_without_think_when_unsupported(tmp_path):
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "think" in body:
            return httpx.Response(400, json={"error": "\"m\" does not support thinking"})
        return httpx.Response(200, content=ndjson({"message": {"content": "ok"}, "done": True}))

    chunks = await collect(provider_for(handler, tmp_path))
    assert chunks[0].content == "ok" and "think" in bodies[0] and "think" not in bodies[1]


async def test_ollama_load_sends_empty_generate_with_keep_alive(tmp_path):
    seen = {}

    def handler(request):
        seen["path"], seen["body"] = request.url.path, json.loads(request.content)
        return httpx.Response(200, json={"done": True})

    await provider_for(handler, tmp_path).load("qwen3.5:4b", "5m")
    assert seen == {"path": "/api/generate", "body": {"model": "qwen3.5:4b", "keep_alive": "5m"}}
    with pytest.raises(ModelNotFoundError):
        await provider_for(lambda r: httpx.Response(404, json={"error": "x"}), tmp_path).load("nope", "5m")


async def test_ollama_list_and_unload(tmp_path):
    seen = []

    def handler(request):
        seen.append((request.url.path, request.content))
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3.5:4b", "size": 3_100_000_000}]})
        return httpx.Response(200, json={})

    p = provider_for(handler, tmp_path)
    assert (await p.list_models())[0].name == "qwen3.5:4b"
    await p.unload("qwen3.5:4b")
    path, content = seen[-1]
    assert path == "/api/generate" and json.loads(content) == {"model": "qwen3.5:4b", "keep_alive": 0}


# ---- upstream connection is always released (regression: GPU kept generating after cancel) ----


async def test_cancel_lets_upstream_cleanup_finish_before_slot_is_released(service):
    svc, sf, cid, provider = service
    gen = await svc.prepare(cid, "go")
    events = []

    async def consume():
        async for e in svc.run(gen):
            events.append(e)

    task = asyncio.create_task(consume())
    while not any(e["type"] == "token" for e in events):
        await asyncio.sleep(0.01)
    assert provider.open_streams == 1
    svc.cancel(cid)
    await asyncio.wait_for(task, 2)
    assert provider.open_streams == 0  # fully closed by the time the client hears "cancelled"
    assert svc._current is None


async def test_timeout_and_disconnect_also_release_upstream(service):
    svc, sf, cid, provider = service
    svc.settings.generation_timeout_s = 0.3
    gen = await svc.prepare(cid, "t1")
    events = [e async for e in svc.run(gen)]
    assert events[-1]["code"] == "timeout" and provider.open_streams == 0

    svc.settings.generation_timeout_s = 30
    gen = await svc.prepare(cid, "t2")
    task = asyncio.create_task(_drain(svc.run(gen)))
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert provider.open_streams == 0 and svc._current is None


# ---- list_models' timeout: a chat turn must tolerate Ollama being briefly busy -----------


async def test_list_models_default_uses_a_generous_timeout_not_the_short_liveness_one(tmp_path):
    """chat.py's prepare() calls list_models() with no args before every real turn. If this used
    the short ollama_timeout_s (meant for "is Ollama even reachable"), a request that's merely
    slow to answer because Ollama is mid-inference gets misreported as "Ollama stopped
    responding" -- exactly the bug a 6 GB GPU under load hits on every single turn.
    """
    captured = {}

    def handler(request):
        captured["timeout"] = request.extensions.get("timeout")
        return httpx.Response(200, json={"models": []})

    provider = provider_for(handler, tmp_path)
    await provider.list_models()
    assert captured["timeout"]["read"] >= 30.0


async def test_list_models_quick_keeps_the_short_liveness_timeout(tmp_path):
    """Health checks (doctor, startup probes) want a fast "is it even there" answer, so quick=True
    keeps using settings.ollama_timeout_s.
    """
    captured = {}

    def handler(request):
        captured["timeout"] = request.extensions.get("timeout")
        return httpx.Response(200, json={"models": []})

    provider = provider_for(handler, tmp_path)
    await provider.list_models(quick=True)
    assert captured["timeout"]["read"] == provider._short
