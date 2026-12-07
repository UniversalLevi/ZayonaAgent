"""Project management: which folder the agent's file and developer tools work in.

Projects are chosen by the user (CLI or dashboard), never by the model. The built-in 'default' project is
<data_dir>/workspace. The list is kept in the settings table.
"""

import json
import re
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .repository import SettingsRepo

DEFAULT = "default"
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")


class ProjectError(Exception):
    """A user-facing problem with a project request (mapped to HTTP 400/404)."""


class ProjectManager:
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session]):
        self.settings, self._sf = settings, session_factory

    def _load(self) -> tuple[dict[str, str], str]:
        with self._sf() as s:
            repo = SettingsRepo(s)
            try:
                projects = json.loads(repo.get("projects", "{}") or "{}")
            except ValueError:
                projects = {}
            return projects, repo.get("active_project", DEFAULT) or DEFAULT

    def _save(self, projects: dict[str, str] | None = None, active: str | None = None) -> None:
        with self._sf() as s:
            repo = SettingsRepo(s)
            if projects is not None:
                repo.set("projects", json.dumps(projects))
            if active is not None:
                repo.set("active_project", active)

    def all(self) -> dict[str, Path]:
        projects, _ = self._load()
        return {DEFAULT: self.settings.workspace, **{k: Path(v) for k, v in projects.items() if k != DEFAULT}}

    def listing(self) -> dict:
        active, _root = self.active()
        return {
            "active": active,
            "projects": [{"name": n, "path": str(p), "active": n == active, "exists": p.is_dir() or n == DEFAULT} for n, p in self.all().items()],
        }

    def active(self) -> tuple[str, Path]:
        _, name = self._load()
        projects = self.all()
        root = projects.get(name)
        if root is None or not (root.is_dir() or name == DEFAULT):
            return DEFAULT, projects[DEFAULT]  # selected folder vanished: fall back safely
        return name, root

    def add(self, path: str, name: str | None = None) -> str:
        root = Path(path).expanduser()
        if not root.is_dir():
            raise ProjectError(f"'{path}' is not an existing folder.")
        root = root.resolve()
        if root == Path(root.anchor) or root == Path.home().resolve():
            raise ProjectError("Choose a specific project folder, not a drive root or your whole home folder.")
        name = (name or re.sub(r"[^A-Za-z0-9_.-]", "-", root.name))[:40]
        if not NAME_RE.match(name):
            raise ProjectError("Project names use letters, digits, dots, dashes and underscores (max 40).")
        projects = self.all()
        if name in projects:
            raise ProjectError(f"A project named '{name}' already exists. Pick another name with --name.")
        stored = {k: str(v) for k, v in projects.items() if k != DEFAULT}
        stored[name] = str(root)
        self._save(projects=stored)
        return name

    def use(self, name: str) -> None:
        if name not in self.all():
            raise ProjectError(f"No project named '{name}'.")
        self._save(active=name)

    def remove(self, name: str) -> None:
        if name == DEFAULT:
            raise ProjectError("The default project cannot be removed.")
        projects = self.all()
        if name not in projects:
            raise ProjectError(f"No project named '{name}'.")
        stored = {k: str(v) for k, v in projects.items() if k not in (DEFAULT, name)}
        self._save(projects=stored, active=DEFAULT if self._load()[1] == name else None)  # the folder itself is never touched
