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

    # ---- memory ---------------------------------------------------------------------------

    def memory_list(self, tag: str = "") -> list[dict]:
        return self._request("GET", "/memory", params={"tag": tag} if tag else None)

    def memory_search(self, query: str) -> list[dict]:
        return self._request("GET", "/memory", params={"q": query})

    def memory_get(self, key: str) -> dict:
        return self._request("GET", f"/memory/{key}")

    def memory_set(self, key: str, value: str, tags: list[str] | None = None) -> dict:
        return self._request("POST", "/memory", json={"key": key, "value": value, "tags": tags or []})

    def memory_delete(self, key: str) -> None:
        self._request("DELETE", f"/memory/{key}")

    # ---- skills (Phase 10) ---------------------------------------------------------------

    def skills(self) -> list[dict]:
        return self._request("GET", "/skills")

    def skill(self, skill_id: str) -> dict:
        return self._request("GET", f"/skills/{skill_id}")

    def create_skill(self, name: str, prompt: str, description: str = "",
                      system_prompt: str | None = None, tools: list[str] | None = None) -> dict:
        return self._request("POST", "/skills", json={
            "name": name, "prompt": prompt, "description": description,
            "system_prompt": system_prompt, "tools": tools or [],
        })

    def update_skill(self, skill_id: str, **fields) -> dict:
        return self._request("PATCH", f"/skills/{skill_id}", json=fields)

    def delete_skill(self, skill_id: str) -> None:
        self._request("DELETE", f"/skills/{skill_id}")

    # ---- scheduled tasks (Phase 10) --------------------------------------------------------

    def tasks(self) -> list[dict]:
        return self._request("GET", "/tasks")

    def task(self, task_id: str) -> dict:
        return self._request("GET", f"/tasks/{task_id}")

    def create_task(self, **fields) -> dict:
        return self._request("POST", "/tasks", json=fields)

    def update_task(self, task_id: str, **fields) -> dict:
        return self._request("PATCH", f"/tasks/{task_id}", json=fields)

    def delete_task(self, task_id: str) -> None:
        self._request("DELETE", f"/tasks/{task_id}")

    # ---- notifications (Phase 10) ----------------------------------------------------------

    def notifications(self, unread_only: bool = False, limit: int = 50) -> list[dict]:
        return self._request("GET", "/notifications", params={"unread_only": unread_only, "limit": limit})

    def mark_notification_read(self, notification_id: int) -> None:
        self._request("POST", f"/notifications/{notification_id}/read")

    def mark_all_notifications_read(self) -> None:
        self._request("POST", "/notifications/read-all")

    # ---- MCP servers (Phase 11) ------------------------------------------------------------

    def mcp_servers(self) -> list[dict]:
        return self._request("GET", "/mcp/servers")

    def mcp_server(self, server_id: str) -> dict:
        return self._request("GET", f"/mcp/servers/{server_id}")

    def mcp_server_tools(self, server_id: str) -> list[dict]:
        return self._request("GET", f"/mcp/servers/{server_id}/tools")

    def create_mcp_server(self, name: str, command: str, args: list[str] | None = None,
                           env: dict[str, str] | None = None, enabled: bool = True) -> dict:
        return self._request("POST", "/mcp/servers", json={
            "name": name, "command": command, "args": args or [], "env": env or {}, "enabled": enabled,
        }, timeout=20.0)

    def update_mcp_server(self, server_id: str, **fields) -> dict:
        return self._request("PATCH", f"/mcp/servers/{server_id}", json=fields, timeout=20.0)

    def reconnect_mcp_server(self, server_id: str) -> dict:
        return self._request("POST", f"/mcp/servers/{server_id}/reconnect", timeout=20.0)

    def delete_mcp_server(self, server_id: str) -> None:
        self._request("DELETE", f"/mcp/servers/{server_id}")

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
