"""HTTP client the CLI uses to talk to the backend. The CLI contains no AI or database logic."""

import json
from collections.abc import Iterator

import httpx

from .config import Settings


class CliError(Exception):
    """A user-facing error: printed as one clean line, never a traceback."""


def base_url(settings: Settings) -> str:
    host = f"[{settings.host}]" if ":" in settings.host else settings.host
    return f"http://{host}:{settings.port}"


def _detail(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, list):  # FastAPI validation errors
        first = detail[0] if detail else {}
        where = ".".join(str(p) for p in first.get("loc", [])[1:])
        return f"Invalid input{' (' + where + ')' if where else ''}: {first.get('msg', 'rejected')}"
    return str(detail) if detail else f"Backend returned HTTP {resp.status_code}"


NOT_RUNNING = "The Zayona backend is not running. Start it with: zayona start"


class ApiClient:
    def __init__(self, settings: Settings):
        self._http = httpx.Client(base_url=base_url(settings), timeout=httpx.Timeout(10.0))

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, **kw):
        try:
            resp = self._http.request(method, path, **kw)
        except httpx.ConnectError:
            raise CliError(NOT_RUNNING) from None
        except httpx.TimeoutException:
            raise CliError("The backend did not respond in time.") from None
        except httpx.HTTPError as e:
            raise CliError(f"Request to the backend failed: {e}") from None
        if resp.status_code >= 400:
            raise CliError(_detail(resp))
        return None if resp.status_code == 204 else resp.json()

    def is_up(self) -> bool:
        try:
            return self._http.get("/ping", timeout=3.0).status_code == 200
        except httpx.HTTPError:
            return False

    def health(self) -> dict:
        return self._request("GET", "/health", timeout=15.0)

    def models(self) -> dict:
        return self._request("GET", "/models")

    def unload(self, model: str | None = None) -> dict:
        return self._request("POST", "/models/unload", json={"model": model}, timeout=15.0)

    def load(self, model: str | None = None) -> dict:
        return self._request("POST", "/models/load", json={"model": model}, timeout=150.0)

    def conversations(self, limit: int = 200) -> list[dict]:
        return self._request("GET", "/conversations", params={"limit": limit})

    def conversation(self, conversation_id: str) -> dict:
        return self._request("GET", f"/conversations/{conversation_id}")

    def create_conversation(self, title: str | None = None, model: str | None = None) -> dict:
        body = {k: v for k, v in {"title": title, "model": model}.items() if v}
        return self._request("POST", "/conversations", json=body)

    def update_conversation(self, conversation_id: str, title: str | None = None, model: str | None = None) -> dict:
        body = {k: v for k, v in {"title": title, "model": model}.items() if v}
        return self._request("PATCH", f"/conversations/{conversation_id}", json=body)

    def delete_conversation(self, conversation_id: str) -> None:
        self._request("DELETE", f"/conversations/{conversation_id}")

    def cancel(self, conversation_id: str) -> dict:
        return self._request("POST", f"/conversations/{conversation_id}/cancel")

    def tools(self) -> list[dict]:
        return self._request("GET", "/tools")

    def decide(self, approval_id: str, approve: bool) -> dict:
        return self._request("POST", f"/approvals/{approval_id}", json={"approve": approve})

    def runs(self, conversation_id: str) -> list[dict]:
        return self._request("GET", f"/conversations/{conversation_id}/runs")

    def run(self, run_id: str) -> dict:
        return self._request("GET", f"/runs/{run_id}")

    def projects(self) -> dict:
        return self._request("GET", "/projects")

    def add_project(self, path: str, name: str | None, use: bool) -> dict:
        return self._request("POST", "/projects", json={"path": path, "name": name, "use": use})

    def use_project(self, name: str) -> dict:
        return self._request("POST", f"/projects/{name}/use")

    def remove_project(self, name: str) -> dict:
        return self._request("DELETE", f"/projects/{name}")

    def shutdown(self, token: str) -> None:
        self._request("POST", "/admin/shutdown", headers={"X-Zayona-Token": token})

    def chat_stream(self, conversation_id: str, body: dict, agent: bool = False) -> Iterator[dict]:
        """Yield SSE events. Closing this generator drops the connection, which cancels the reply."""
        timeout = httpx.Timeout(10.0, read=150.0)
        try:
            with self._http.stream(
                "POST", f"/conversations/{conversation_id}/{'agent' if agent else 'chat'}", json=body, timeout=timeout
            ) as resp:
                if resp.status_code != 200:
                    resp.read()
                    raise CliError(_detail(resp))
                for line in resp.iter_lines():
                    if line.startswith("data: "):
                        yield json.loads(line[6:])
        except httpx.ConnectError:
            raise CliError(NOT_RUNNING) from None
        except httpx.TimeoutException:
            raise CliError("The backend stopped sending data.") from None
        except httpx.HTTPError as e:
            raise CliError(f"Connection to the backend was lost: {e}") from None
