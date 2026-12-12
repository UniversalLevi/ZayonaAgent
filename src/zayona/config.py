"""Centralized, validated configuration. Override with ZAYONA_* env vars or a .env file."""

from functools import lru_cache
import re
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, PrivateAttr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _project_root() -> Path | None:
    """The source checkout (editable install), so data/.env are found from any working directory."""
    root = Path(__file__).resolve().parents[2]
    return root if (root / "pyproject.toml").is_file() else None


_ROOT = _project_root()
DEFAULT_DATA_DIR = (_ROOT / "data") if _ROOT else (Path.home() / ".zayona")
ENV_FILE = str(_ROOT / ".env") if _ROOT else ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ZAYONA_", env_file=ENV_FILE, extra="ignore")

    # model_config["env_file"] is a CLASS attribute, shared by every instance -- it never reflects
    # a per-instance `_env_file=None` override (used by tests to isolate from the real project's
    # .env). This records what THIS instance actually resolved to, so code that needs the real
    # answer (e.g. backuprestore.py deciding whether to bundle a .env) reads the instance, not the
    # class default.
    _env_file_used: str | None = PrivateAttr(default=None)

    def __init__(self, **data):
        env_file = data.get("_env_file", self.model_config.get("env_file"))
        super().__init__(**data)
        self._env_file_used = str(env_file) if env_file else None

    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1024, le=65535)

    ollama_url: str = "http://127.0.0.1:11434"
    ollama_timeout_s: float = Field(default=3.0, gt=0, le=60)

    default_model: str = "qwen3.5:4b"
    num_ctx: int = Field(default=4096, ge=512, le=32768)

    data_dir: Path = DEFAULT_DATA_DIR
    log_level: str = "INFO"

    # Generation
    generation_timeout_s: float = Field(default=300, gt=0, le=3600)
    generation_idle_timeout_s: float = Field(default=120, gt=0, le=600)
    max_tokens: int = Field(default=1024, ge=16, le=8192)
    temperature: float = Field(default=0.7, ge=0, le=2)
    think: bool = False
    keep_alive: str = "5m"
    agent_max_steps: int = Field(default=8, ge=1, le=25)
    agent_tool_timeout_s: float = Field(default=30.0, gt=0, le=600)
    agent_output_limit: int = Field(default=4000, ge=200, le=50000)
    approval_timeout_s: float = Field(default=120.0, gt=0, le=3600)
    agent_num_ctx: int = Field(default=8192, ge=2048, le=32768)  # tool schemas + results need more room than plain chat
    command_timeout_s: float = Field(default=120.0, gt=0, le=1800)  # upper limit for run_command / run_tests
    browser_enabled: bool = True  # registers the browser tools when Playwright is installed
    browser_headless: bool = False  # visible window by default so you can watch (and stop) the agent
    browser_allow_local: bool = False  # allow localhost/private addresses (off: protects Zayona itself and your network)
    browser_idle_s: float = Field(default=300.0, gt=0)  # the browser closes itself after this much inactivity
    workspace_dir: Path | None = None  # the only folder file tools may touch (default: <data_dir>/workspace)
    embedding_model: str = "nomic-embed-text"  # used for semantic memory search; "" disables it
    embedding_timeout_s: float = Field(default=10.0, gt=0, le=60)
    system_prompt: str = "You are Zayona, a helpful local AI assistant. Be concise and accurate."

    # Open WebUI (the dashboard's replacement chat frontend)
    webui_port: int = Field(default=8766, ge=1024, le=65535)
    webui_data_dir: Path | None = None  # default: <data_dir>/webui
    # Full path to open-webui's executable in its OWN virtual environment (e.g.
    # C:\...\zayona-webui-venv\Scripts\open-webui.exe). Set this if it isn't on PATH, or to be
    # explicit about which install `zayona webui start` launches -- see `zayona webui install-help`.
    open_webui_exe: Path | None = None

    @field_validator("host")
    @classmethod
    def host_must_be_local(cls, v: str) -> str:
        if v not in LOCAL_HOSTS:
            raise ValueError(f"host must be one of {sorted(LOCAL_HOSTS)}; got {v!r}")
        return v

    @field_validator("ollama_url")
    @classmethod
    def ollama_must_be_local(cls, v: str) -> str:
        parsed = urlparse(v)
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in LOCAL_HOSTS:
            raise ValueError(
                "ollama_url must point at this machine (127.0.0.1/localhost); "
                "remote or cloud inference is not allowed"
            )
        return v.rstrip("/")

    @field_validator("keep_alive")
    @classmethod
    def valid_keep_alive(cls, v: str) -> str:
        if not re.fullmatch(r"-1|0|\d+[smh]", v):
            raise ValueError("keep_alive must look like 5m, 30s, 1h, 0 (unload now) or -1 (forever)")
        return v

    @field_validator("log_level")
    @classmethod
    def valid_level(cls, v: str) -> str:
        v = v.upper()
        if v not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValueError("log_level must be DEBUG, INFO, WARNING or ERROR")
        return v

    @property
    def workspace(self) -> Path:
        return self.workspace_dir or self.data_dir / "workspace"

    @property
    def screenshot_dir(self) -> Path:
        return self.data_dir / "screenshots"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "zayona.db"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def webui_dir(self) -> Path:
        return self.webui_data_dir or self.data_dir / "webui"


@lru_cache
def get_settings() -> Settings:
    return Settings()
