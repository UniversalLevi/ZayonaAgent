"""Ollama connectivity check. Never raises; always returns a structured status."""

import logging
from dataclasses import dataclass, field

import httpx

log = logging.getLogger("zayona.ollama")


@dataclass
class OllamaStatus:
    available: bool
    models: list[str] = field(default_factory=list)
    error: str | None = None


async def check_ollama(base_url: str, timeout_s: float) -> OllamaStatus:
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.get(f"{base_url}/api/tags")
            resp.raise_for_status()
            data = resp.json()
    except httpx.ConnectError:
        msg = f"Cannot connect to Ollama at {base_url}. Start the Ollama app or run 'ollama serve'."
    except httpx.TimeoutException:
        msg = f"Ollama at {base_url} did not respond within {timeout_s}s. Is it running? Start the Ollama app or run 'ollama serve'."
    except httpx.HTTPStatusError as e:
        msg = f"Ollama returned HTTP {e.response.status_code}."
    except ValueError:
        msg = "Ollama returned a response that was not valid JSON."
    else:
        return OllamaStatus(True, [m["name"] for m in data.get("models", [])])
    log.warning(msg)
    return OllamaStatus(False, error=msg)
