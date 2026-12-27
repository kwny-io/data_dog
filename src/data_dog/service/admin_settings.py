"""Single-site admin settings. Only the startup hook changes investigation defaults."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .. import settings

_LOG = logging.getLogger(__name__)


class SettingsFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    version: int = Field(ge=0, le=2**53 - 1)
    refresh_seconds: int = Field(ge=5, le=120)
    model: str = Field(max_length=80, pattern=r"^(?:[a-zA-Z0-9][a-zA-Z0-9_.:-]*)?$")
    investigate_timeout_s: int = Field(ge=10, le=100)
    investigate_max_steps: int = Field(ge=1, le=16)

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        if value.lower().startswith(("sk-", "sk_", "token-", "ghp_", "eyj")) or ".." in value:
            raise ValueError("请填写模型标识")
        return value

    def values(self):
        return self.model_dump(exclude={"version"})


DEFAULTS = SettingsFile(
    version=0, refresh_seconds=15, model="", investigate_timeout_s=90, investigate_max_steps=8
)
_ENV = {
    "model": ("DD_LLM_MODEL", "DATA_DOG_MODEL"),
    "investigate_timeout_s": ("DD_INVESTIGATE_TIMEOUT_S",),
    "investigate_max_steps": ("DD_INVESTIGATE_MAX_STEPS",),
}
# Distinguish values we supplied at startup from externally pinned settings.
_applied: dict[str, str] = {}


class Conflict(Exception):
    pass


def directory() -> Path | None:
    raw = os.getenv("DD_ADMIN_DIR", "").strip()
    if not raw or not os.getenv("DD_ADMIN_TENANT", "").strip():
        return None
    path = Path(raw)
    return path if path.is_absolute() else None


def _read(root: Path) -> SettingsFile | None:
    path = root / "settings.json"
    if path.is_symlink():
        raise ValueError("配置文件不能是符号链接")
    try:
        with path.open("rb") as handle:
            data = handle.read(4097)
    except FileNotFoundError:
        return None
    if len(data) > 4096:
        raise ValueError("配置文件过大")
    return SettingsFile.model_validate_json(data)


def _pinned(name: str) -> bool:
    for key in _ENV[name]:
        value = os.getenv(key, "").strip()
        if value and value != _applied.get(key):
            return True
    return False


def apply_saved_settings() -> None:
    """Call at API startup, after deployment environment variables are loaded."""
    root = directory()
    if root is None:
        return
    try:
        saved = _read(root)
    except (OSError, ValueError):
        _LOG.warning("管理设置不可用，沿用部署配置和内置默认值")
        return
    if saved is None:
        return
    for name, keys in _ENV.items():
        key = keys[0]
        if key in _applied and os.getenv(key) == _applied[key]:
            os.environ.pop(key)
        _applied.pop(key, None)
        value = getattr(saved, name)
        if value != "" and not _pinned(name):
            os.environ[key] = _applied[key] = str(value)


def get_refresh_seconds() -> int:
    root = directory()
    if root is not None:
        try:
            return (_read(root) or DEFAULTS).refresh_seconds
        except (OSError, ValueError):
            pass
    return DEFAULTS.refresh_seconds


def describe(saved: SettingsFile) -> dict:
    overridden = [name for name in _ENV if _pinned(name)]
    timeout = settings.investigate_timeout_s()
    effective = {
        "refresh_seconds": saved.refresh_seconds,
        # Never expose external model text, which can be an arbitrary deployment value.
        "model": None if "model" in overridden else settings.llm_model(),
        "investigate_timeout_s": timeout if 0 < timeout < float("inf") else None,
        "investigate_max_steps": settings.investigate_max_steps(),
    }
    return {
        "ok": True,
        "version": saved.version,
        "values": saved.values(),
        "defaults": DEFAULTS.values(),
        "effective": effective,
        "overridden": overridden,
        "pending_restart": [
            name
            for name in _ENV
            if name not in overridden and effective[name] != getattr(saved, name)
        ],
        "service": {
            "api": "online",
            "offline": settings.investigate_offline(),
            "asynchronous": settings.investigate_async(),
        },
    }


def read_settings(root: Path) -> dict:
    return describe(_read(root) or DEFAULTS)


@contextmanager
def _write_lock(root: Path):
    # Lock a stable sidecar, not the inode replaced by os.replace. Closing the
    # handle releases the lock on both platforms, including on worker exit.
    with (root / ".settings.lock").open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def save_settings(root: Path, draft: SettingsFile) -> tuple[dict, list[str]]:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _write_lock(root):
        current = _read(root) or DEFAULTS
        if current.version != draft.version:
            raise Conflict
        changed = [
            name for name, value in draft.values().items() if getattr(current, name) != value
        ]
        if not changed:
            return describe(current), []
        updated = SettingsFile.model_validate({**draft.values(), "version": current.version + 1})
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=root, prefix=".settings-", delete=False) as out:
                tmp = Path(out.name)
                out.write(updated.model_dump_json().encode("utf-8"))
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, root / "settings.json")
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return describe(updated), changed
