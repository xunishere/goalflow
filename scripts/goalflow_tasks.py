#!/usr/bin/env python3
"""GoalFlow native recoverable task records (Python standard library only)."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import AbstractContextManager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Optional

UTC = timezone.utc

SCHEMA_VERSION = 2
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
TASK_STATUSES = {"pending", "running", "blocked", "done", "failed", "canceled", "abandoned"}
STEP_STATUSES = {"pending", "running", "blocked", "done", "failed", "skipped", "canceled"}
ARTIFACT_KINDS = {"evidence", "deliverable", "log", "report", "temporary", "other"}
TERMINAL_TASK_STATUSES = {"done", "failed", "canceled", "abandoned"}
DONE_STEP_STATUSES = {"done", "skipped", "canceled"}
TRANSITIONS = {
    "pending": {"running", "canceled", "abandoned"},
    "running": {"blocked", "done", "failed", "canceled", "abandoned"},
    "blocked": {"running", "failed", "canceled", "abandoned"},
    "failed": set(),
    "done": set(),
    "canceled": set(),
    "abandoned": set(),
}
STEP_TRANSITIONS = {
    "pending": {"running", "skipped", "canceled"},
    "running": {"blocked", "done", "failed", "canceled"},
    "blocked": {"running", "failed", "canceled"},
    "done": set(), "failed": set(), "skipped": set(), "canceled": set(),
}
MAX_STATE_JSON_BYTES = 256 * 1024
MAX_TEXT_LENGTH = 16 * 1024
MAX_PATH_LENGTH = 4096
MAX_STEPS = 256
MAX_ARTIFACTS = 512
MAX_TASK_DIRECTORIES = 1000
MAX_EXTENSION_PROPERTIES = 64
MAX_EXTENSION_DEPTH = 16
MAX_EXTENSION_NODES = 2048
MAX_ARTIFACT_FILE_BYTES = 64 * 1024 * 1024
MAX_DOCTOR_ARTIFACT_ENTRIES = 5000
MAX_DOCTOR_ARTIFACT_DIRECTORIES = 1000
MAX_DOCTOR_HASH_BYTES = 256 * 1024 * 1024
MAX_FINDINGS = 5000
MAX_NEW_TASK_TITLE_BYTES = 512
MAX_NEW_TASK_STEP_NAME_BYTES = 512
MAX_NEW_TASK_SUMMARY_BYTES = 1200
MAX_NEW_TASK_NOTE_BYTES = 600
MAX_NEW_TASK_CONTROL_TEXT_BYTES = 600
MAX_NEW_TASK_ARTIFACT_DESCRIPTION_BYTES = 512
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
LEGACY_AUTHORITY_PATHS = ("plan/orchestration/state.json",)
RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
REQUIRED_STATE_KEYS = {
    "schema_version", "task_id", "title", "status", "created_at", "updated_at",
    "heartbeat_at", "workspace", "steps", "artifacts", "summary", "blocker",
    "error", "extensions",
}
OPTIONAL_STATE_KEYS = {"goalflow"}
WORKSPACE_RESOLUTIONS = {
    "explicit", "GOALFLOW_TASK_ROOT", "GOALFLOW_HOME", "git-root", "user-home", "migration",
    "pi", "codex", "pi-existing", "codex-existing", "codex-fallback-pi",
}
GOALFLOW_BINDING_KEYS = {
    "project_root", "project_root_identity", "runtime_id", "goal_id", "stage_id", "run_id",
}
BindingValidator = Callable[[Dict[str, Any]], Optional[str]]
_ACTIVE_LOCKS: dict[Path, str] = {}
_SIGNAL_HANDLERS_INSTALLED = False
REQUIRED_STEP_KEYS = {
    "id", "name", "status", "note", "started_at", "completed_at", "extensions",
}
REQUIRED_ARTIFACT_KEYS = {
    "path", "kind", "description", "registered_at", "size_bytes", "sha256", "extensions",
}


class GoalFlowTaskError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or RFC3339_RE.fullmatch(value) is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else None
    except ValueError:
        return None


def normalize_unicode(value: str) -> str:
    """Combine valid escaped surrogate pairs and reject lone UTF-16 surrogate code points."""
    normalized: list[str] = []
    index = 0
    while index < len(value):
        codepoint = ord(value[index])
        if 0xD800 <= codepoint <= 0xDBFF:
            if index + 1 >= len(value):
                raise GoalFlowTaskError("JSON string contains an unpaired Unicode surrogate")
            low = ord(value[index + 1])
            if not 0xDC00 <= low <= 0xDFFF:
                raise GoalFlowTaskError("JSON string contains an unpaired Unicode surrogate")
            normalized.append(chr(0x10000 + ((codepoint - 0xD800) << 10) + (low - 0xDC00)))
            index += 2
            continue
        if 0xDC00 <= codepoint <= 0xDFFF:
            raise GoalFlowTaskError("JSON string contains an unpaired Unicode surrogate")
        normalized.append(value[index])
        index += 1
    return "".join(normalized)


def strict_json_value(value: Any, active: set[int] | None = None) -> Any:
    """Return a standard-JSON value, normalizing paired escapes and rejecting unsafe values."""
    if isinstance(value, str):
        return normalize_unicode(value)
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise GoalFlowTaskError("JSON contains a non-finite number")
        return value
    if active is None:
        active = set()
    if isinstance(value, dict):
        identity = id(value)
        if identity in active:
            raise GoalFlowTaskError("JSON contains a circular reference")
        active.add(identity)
        try:
            normalized: dict[str, Any] = {}
            for key, child in value.items():
                if not isinstance(key, str):
                    raise GoalFlowTaskError("JSON object property names must be strings")
                normalized_key = normalize_unicode(key)
                if normalized_key in normalized:
                    raise GoalFlowTaskError("JSON property names collide after Unicode normalization")
                normalized[normalized_key] = strict_json_value(child, active)
            return normalized
        finally:
            active.remove(identity)
    if isinstance(value, list):
        identity = id(value)
        if identity in active:
            raise GoalFlowTaskError("JSON contains a circular reference")
        active.add(identity)
        try:
            return [strict_json_value(child, active) for child in value]
        finally:
            active.remove(identity)
    raise GoalFlowTaskError(f"JSON contains unsupported value type {type(value).__name__}")


def utf8_length(value: str) -> int:
    return len(normalize_unicode(value).encode("utf-8"))


def canonical_bytes(value: Any) -> bytes:
    try:
        normalized = strict_json_value(value)
        return (json.dumps(
            normalized, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"),
        ) + "\n").encode("utf-8")
    except GoalFlowTaskError:
        raise
    except (RecursionError, MemoryError, TypeError, ValueError, UnicodeError, OverflowError) as exc:
        raise GoalFlowTaskError(f"cannot encode bounded standard JSON: {exc}") from exc


def read_bounded_bytes(path: Path, *, max_bytes: int = MAX_STATE_JSON_BYTES) -> bytes:
    try:
        size = path.stat().st_size
        if size > max_bytes:
            raise GoalFlowTaskError(f"JSON exceeds {max_bytes} bytes: {path}")
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
    except GoalFlowTaskError:
        raise
    except OSError as exc:
        raise GoalFlowTaskError(f"cannot read JSON {path}: {exc}") from exc
    if len(data) > max_bytes:
        raise GoalFlowTaskError(f"JSON exceeds {max_bytes} bytes: {path}")
    return data


def parse_json_object(data: bytes, path: Path) -> dict[str, Any]:
    def reject_constant(token: str) -> Any:
        raise ValueError(f"non-standard JSON constant {token!r}")

    try:
        value = json.loads(data.decode("utf-8"), parse_constant=reject_constant)
        value = strict_json_value(value)
    except GoalFlowTaskError as exc:
        raise GoalFlowTaskError(f"cannot read JSON {path}: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, MemoryError, ValueError, OverflowError) as exc:
        raise GoalFlowTaskError(f"cannot read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise GoalFlowTaskError(f"JSON root must be an object: {path}")
    return value


def read_json(path: Path) -> dict[str, Any]:
    return parse_json_object(read_bounded_bytes(path), path)


def _secure_directory_flags() -> int:
    if os.open not in getattr(os, "supports_dir_fd", set()):
        raise GoalFlowTaskError("platform lacks secure dir_fd path traversal for task-store I/O")
    required = getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    if not required:
        raise GoalFlowTaskError("platform lacks no-follow directory descriptors for task-store I/O")
    return os.O_RDONLY | getattr(os, "O_BINARY", 0) | required


def _secure_file_flags() -> int:
    if not getattr(os, "O_NOFOLLOW", 0):
        raise GoalFlowTaskError("platform lacks no-follow file descriptors for task-store I/O")
    return os.O_RDONLY | getattr(os, "O_BINARY", 0) | os.O_NOFOLLOW


def _close_descriptor(descriptor: int | None) -> None:
    if descriptor is not None:
        try:
            os.close(descriptor)
        except OSError:
            pass


def open_secure_directory(path: Path) -> int:
    """Pin an absolute directory after no-follow validation of every ancestor."""
    absolute = path
    if not absolute.is_absolute():
        raise GoalFlowTaskError(f"task directory is not absolute: {path}")
    if any(part in {"", ".", ".."} for part in absolute.parts[1:]):
        raise GoalFlowTaskError(f"task directory contains unsafe path components: {path}")
    # macOS publishes /var as a fixed compatibility alias for /private/var.
    # Translate that known host alias without resolving any caller-provided task
    # component; all resulting components are still opened with O_NOFOLLOW.
    if sys.platform == "darwin" and absolute.parts[:2] == (absolute.anchor, "var"):
        absolute = Path("/private").joinpath(*absolute.parts[1:])
    descriptor: int | None = None
    try:
        descriptor = os.open(absolute.anchor, _secure_directory_flags())
        for part in absolute.parts[1:]:
            next_descriptor = os.open(part, _secure_directory_flags(), dir_fd=descriptor)
            _close_descriptor(descriptor)
            descriptor = next_descriptor
        observed = os.fstat(descriptor)
        if not stat.S_ISDIR(observed.st_mode) or bool(getattr(observed, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
            raise GoalFlowTaskError(f"unsafe task-store directory: {path}")
        return descriptor
    except GoalFlowTaskError:
        _close_descriptor(descriptor)
        raise
    except OSError as exc:
        _close_descriptor(descriptor)
        raise GoalFlowTaskError(f"cannot securely open task-store directory {path}: {exc}") from exc


class SecureTaskDirectory(AbstractContextManager):
    """A task-directory descriptor retained across lock, state, artifact, and backup I/O."""

    def __init__(self, path: Path):
        self.path = path
        self.descriptor: int | None = None

    def __enter__(self) -> "SecureTaskDirectory":
        self.descriptor = open_secure_directory(self.path)
        return self

    @property
    def fd(self) -> int:
        if self.descriptor is None:
            raise GoalFlowTaskError("secure task directory is not open")
        return self.descriptor

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        _close_descriptor(self.descriptor)
        self.descriptor = None


def _secure_read_file(directory_fd: int, name: str, *, max_bytes: int, label: str) -> bytes:
    descriptor: int | None = None
    try:
        descriptor = os.open(name, _secure_file_flags(), dir_fd=directory_fd)
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or bool(getattr(before, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
            raise GoalFlowTaskError(f"{label} is not a regular non-reparse file")
        if before.st_size > max_bytes:
            raise GoalFlowTaskError(f"{label} exceeds {max_bytes} bytes")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(1024 * 1024, max_bytes + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise GoalFlowTaskError(f"{label} exceeds {max_bytes} bytes")
            chunks.append(chunk)
        after = os.fstat(descriptor)
        if total != before.st_size or any(getattr(before, field) != getattr(after, field) for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns")):
            raise GoalFlowTaskError(f"{label} changed while being read")
        return b"".join(chunks)
    except GoalFlowTaskError:
        raise
    except OSError as exc:
        raise GoalFlowTaskError(f"cannot securely read {label}: {exc}") from exc
    finally:
        _close_descriptor(descriptor)


def read_task_state(directory_fd: int, path: Path) -> dict[str, Any]:
    return parse_json_object(_secure_read_file(directory_fd, "state.json", max_bytes=MAX_STATE_JSON_BYTES, label="state.json"), path)


def _windows_directory_fsync_unsupported(exc: OSError) -> bool:
    return os.name == "nt" and (getattr(exc, "winerror", None) in {1, 50} or exc.errno in {errno.EINVAL, errno.ENOTSUP})


def fsync_dir(path: Path | None = None, *, directory_fd: int | None = None) -> None:
    """Durably sync a directory; only documented Windows unsupported errors are tolerated."""
    owned = False
    if directory_fd is None:
        if path is None:
            raise GoalFlowTaskError("directory fsync requires a path or descriptor")
        try:
            directory_fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_DIRECTORY", 0))
            owned = True
        except OSError as exc:
            raise GoalFlowTaskError(f"cannot open directory for fsync {path}: {exc}") from exc
    try:
        os.fsync(directory_fd)
    except OSError as exc:
        if not _windows_directory_fsync_unsupported(exc):
            raise GoalFlowTaskError(f"cannot fsync directory {path or '<descriptor>'}: {exc}") from exc
    finally:
        if owned:
            _close_descriptor(directory_fd)


def atomic_json(path: Path, value: dict[str, Any], *, directory_fd: int | None = None) -> None:
    data = canonical_bytes(value)
    if len(data) > MAX_STATE_JSON_BYTES:
        raise GoalFlowTaskError(f"refusing JSON write above {MAX_STATE_JSON_BYTES} bytes: {path}")
    owned_directory = False
    if directory_fd is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        directory_fd = open_secure_directory(path.parent)
        owned_directory = True
    temporary = f".{path.name}.{uuid.uuid4().hex}.tmp"
    descriptor: int | None = None
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600, dir_fd=directory_fd)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = None
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path.name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        fsync_dir(path.parent, directory_fd=directory_fd)
    except OSError as exc:
        raise GoalFlowTaskError(f"cannot atomically write JSON {path}: {exc}") from exc
    finally:
        _close_descriptor(descriptor)
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        except OSError:
            pass
        if owned_directory:
            _close_descriptor(directory_fd)


def lock_owner_issues(owner: Any) -> list[str]:
    if not isinstance(owner, dict) or set(owner) != {"pid", "created_at", "nonce"}:
        return ["owner fields must be exactly pid, created_at, nonce"]
    issues = []
    if not isinstance(owner.get("pid"), int) or isinstance(owner.get("pid"), bool) or owner["pid"] <= 0:
        issues.append("owner pid must be a positive integer")
    if parse_time(owner.get("created_at")) is None:
        issues.append("owner created_at is invalid")
    if not isinstance(owner.get("nonce"), str) or re.fullmatch(r"[0-9a-f]{32}", owner["nonce"]) is None:
        issues.append("owner nonce is invalid")
    return issues


def release_owned_lock(path: Path, nonce: str) -> bool:
    """Remove a lock only when its bounded owner record still matches this process and nonce."""
    lock_fd: int | None = None
    try:
        with SecureTaskDirectory(path.parent) as secured:
            lock_fd = os.open(path.name, _secure_directory_flags(), dir_fd=secured.fd)
            owner_path = path / "owner.json"
            owner = parse_json_object(_secure_read_file(lock_fd, "owner.json", max_bytes=4096, label="lock owner"), owner_path)
            if owner.get("pid") != os.getpid() or owner.get("nonce") != nonce or lock_owner_issues(owner):
                return False
            if os.listdir(lock_fd) != ["owner.json"]:
                return False
            os.unlink("owner.json", dir_fd=lock_fd)
            fsync_dir(path, directory_fd=lock_fd)
            _close_descriptor(lock_fd)
            lock_fd = None
            os.rmdir(path.name, dir_fd=secured.fd)
            fsync_dir(path.parent, directory_fd=secured.fd)
            return True
    except (GoalFlowTaskError, OSError):
        return False
    finally:
        _close_descriptor(lock_fd)


def cleanup_active_locks() -> None:
    for path, nonce in list(_ACTIVE_LOCKS.items()):
        release_owned_lock(path, nonce)
        _ACTIVE_LOCKS.pop(path, None)


def install_signal_handlers() -> None:
    """Install process-local cleanup for catchable termination signals; crashes remain diagnosable locks."""
    global _SIGNAL_HANDLERS_INSTALLED
    if _SIGNAL_HANDLERS_INSTALLED:
        return
    for signum in (signal.SIGINT, getattr(signal, "SIGTERM", None)):
        if signum is None:
            continue
        def handler(received: int, _frame: Any) -> None:
            cleanup_active_locks()
            raise SystemExit(128 + received)
        signal.signal(signum, handler)
    _SIGNAL_HANDLERS_INSTALLED = True


class TaskLock(AbstractContextManager):
    """Exclusive mkdir lock. It has no lease and is never stolen based on age."""

    def __init__(self, task_dir: Path, timeout: float = 2.0, *, directory_fd: int | None = None):
        self.path = task_dir / ".state.lock"
        self.timeout = timeout
        self.nonce: str | None = None
        self.directory_fd = directory_fd
        self._owned_directory_fd: int | None = None
        self.lock_fd: int | None = None

    def __enter__(self) -> "TaskLock":
        if self.directory_fd is None:
            self._owned_directory_fd = open_secure_directory(self.path.parent)
            self.directory_fd = self._owned_directory_fd
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                os.mkdir(".state.lock", dir_fd=self.directory_fd)
                break
            except FileExistsError:
                try:
                    held = os.open(".state.lock", _secure_directory_flags(), dir_fd=self.directory_fd)
                except OSError as exc:
                    raise GoalFlowTaskError(f"unsafe state lock link or reparse point: {self.path}: {exc}") from exc
                _close_descriptor(held)
                if time.monotonic() >= deadline:
                    raise GoalFlowTaskError(f"state lock is held; reconcile explicitly: {self.path}")
                time.sleep(0.05)
        self.nonce = uuid.uuid4().hex
        owner = {"pid": os.getpid(), "created_at": now_iso(), "nonce": self.nonce}
        try:
            self.lock_fd = os.open(".state.lock", _secure_directory_flags(), dir_fd=self.directory_fd)
            atomic_json(self.path / "owner.json", owner, directory_fd=self.lock_fd)
            _ACTIVE_LOCKS[self.path] = self.nonce
        except Exception:
            lock_fd = self.lock_fd
            try:
                if lock_fd is not None:
                    os.unlink("owner.json", dir_fd=lock_fd)
            except OSError:
                pass
            _close_descriptor(lock_fd)
            self.lock_fd = None
            try:
                os.rmdir(".state.lock", dir_fd=self.directory_fd)
            except OSError:
                pass
            _close_descriptor(self._owned_directory_fd)
            self._owned_directory_fd = None
            raise
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        if self.nonce is not None:
            try:
                owner = parse_json_object(_secure_read_file(self.lock_fd, "owner.json", max_bytes=4096, label="lock owner"), self.path / "owner.json") if self.lock_fd is not None else None
                if owner and owner.get("pid") == os.getpid() and owner.get("nonce") == self.nonce and not lock_owner_issues(owner):
                    os.unlink("owner.json", dir_fd=self.lock_fd)
                    fsync_dir(self.path, directory_fd=self.lock_fd)
                    _close_descriptor(self.lock_fd)
                    self.lock_fd = None
                    os.rmdir(".state.lock", dir_fd=self.directory_fd)
                    fsync_dir(self.path.parent, directory_fd=self.directory_fd)
            except (GoalFlowTaskError, OSError):
                pass
            _ACTIVE_LOCKS.pop(self.path, None)
        _close_descriptor(self.lock_fd)
        self.lock_fd = None
        _close_descriptor(self._owned_directory_fd)
        self._owned_directory_fd = None


def require_id(value: str, label: str = "id") -> str:
    if not ID_RE.fullmatch(value):
        raise GoalFlowTaskError(f"invalid {label}: {value!r}")
    return value


def find_git_root(start: Path) -> Path | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
            check=False, capture_output=True, text=True, timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return Path(result.stdout.strip()).resolve()


def recognized_legacy_authorities(project: Path) -> list[str]:
    """Recognize exact legacy checkpoints while rejecting links/reparse points in their path."""
    root = project.resolve(strict=True)
    recognized: list[str] = []
    for relative in LEGACY_AUTHORITY_PATHS:
        cursor = root
        missing = False
        parts = PurePosixPath(relative).parts
        for index, part in enumerate(parts):
            cursor = cursor / part
            try:
                metadata = cursor.lstat()
            except FileNotFoundError:
                missing = True
                break
            except OSError as exc:
                raise GoalFlowTaskError(f"cannot inspect legacy authority path {cursor}: {exc}") from exc
            if stat.S_ISLNK(metadata.st_mode) or bool(getattr(metadata, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
                raise GoalFlowTaskError(f"legacy authority path is a symlink/junction/reparse point: {cursor}")
            if index < len(parts) - 1 and not stat.S_ISDIR(metadata.st_mode):
                raise GoalFlowTaskError(f"legacy authority ancestor is not a directory: {cursor}")
            if index == len(parts) - 1 and not stat.S_ISREG(metadata.st_mode):
                raise GoalFlowTaskError(f"legacy authority is not a regular file: {cursor}")
        if not missing:
            recognized.append(relative)
    return recognized


def secure_regular_file_sha256(root: Path, relative: str) -> str:
    """Hash a recognized regular file through no-follow handles where the platform supports them."""
    root_real = root.resolve(strict=True)
    parts = PurePosixPath(relative).parts
    directory_descriptors: list[int] = []
    descriptor: int | None = None
    try:
        directory_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        file_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        if os.open not in getattr(os, "supports_dir_fd", set()):
            raise GoalFlowTaskError("platform lacks secure dir_fd path traversal for legacy authority verification")
        current = os.open(root_real, directory_flags)
        directory_descriptors.append(current)
        for part in parts[:-1]:
            current = os.open(part, directory_flags, dir_fd=current)
            observed = os.fstat(current)
            if not stat.S_ISDIR(observed.st_mode) or bool(getattr(observed, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
                raise GoalFlowTaskError(f"legacy authority ancestor is unsafe: {relative}")
            directory_descriptors.append(current)
        descriptor = os.open(parts[-1], file_flags, dir_fd=current)
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or bool(getattr(before, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
            raise GoalFlowTaskError(f"legacy authority is not a regular non-reparse file: {relative}")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            digest.update(chunk)
        after = os.fstat(descriptor)
        if total != before.st_size or any(
            getattr(before, name, None) != getattr(after, name, None)
            for name in ("st_dev", "st_ino", "st_size", "st_mtime_ns")
        ):
            raise GoalFlowTaskError(f"legacy authority changed while being observed: {relative}")
        return digest.hexdigest()
    except GoalFlowTaskError:
        raise
    except OSError as exc:
        raise GoalFlowTaskError(f"cannot securely hash legacy authority {relative}: {exc}") from exc
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        for directory_descriptor in reversed(directory_descriptors):
            try:
                os.close(directory_descriptor)
            except OSError:
                pass


def valid_codex_runtime(project: Path) -> tuple[bool, str]:
    """Recognize only a verified GoalFlow runtime; a stray directory has no storage authority."""
    runtime = project / ".codex-runtime"
    state_path = runtime / "state.json"
    try:
        if is_link_or_reparse(runtime) or not runtime.is_dir():
            return False, "runtime directory is missing or unsafe"
        if is_link_or_reparse(state_path) or not state_path.is_file():
            return False, "runtime state.json is missing or unsafe"
        state = read_json(state_path)
        expected_identity = "sha256:" + hashlib.sha256(str(project.resolve(strict=True)).encode("utf-8")).hexdigest()
        required = {"schema_version", "record_type", "runtime_id", "project_root", "revision", "selected_goal_id", "goals", "writer_slot", "migration"}
        project_root = state.get("project_root")
        goals = state.get("goals")
        migration = state.get("migration")
        if (
            set(state) != required
            or state.get("schema_version") != 1
            or state.get("record_type") != "goalflow_runtime_index"
            or not isinstance(state.get("runtime_id"), str)
            or ID_RE.fullmatch(state["runtime_id"]) is None
            or not isinstance(project_root, dict)
            or set(project_root) != {"canonical_rel", "identity_hash"}
            or project_root.get("canonical_rel") != "."
            or project_root.get("identity_hash") != expected_identity
            or not isinstance(state.get("revision"), int)
            or isinstance(state.get("revision"), bool)
            or state["revision"] < 0
            or not isinstance(goals, dict)
            or len(goals) > MAX_TASK_DIRECTORIES
            or not isinstance(migration, dict)
            or set(migration) != {"status", "authority_binding", "mutation_count_since_cutover"}
            or migration.get("status") not in {"none", "active", "incident"}
            or not isinstance(migration.get("mutation_count_since_cutover"), int)
            or isinstance(migration.get("mutation_count_since_cutover"), bool)
            or migration["mutation_count_since_cutover"] < 0
        ):
            return False, "runtime state identity/schema verification failed"
        binding = migration.get("authority_binding")
        if migration["status"] == "none" and binding is not None:
            return False, "runtime migration binding verification failed"
        if migration["status"] in {"active", "incident"}:
            if not isinstance(binding, dict) or set(binding) != {"migration_id", "plan_sha256", "paths"}:
                return False, "runtime migration binding verification failed"
            if not isinstance(binding.get("migration_id"), str) or ID_RE.fullmatch(binding["migration_id"]) is None or re.fullmatch(r"[0-9a-f]{64}", str(binding.get("plan_sha256"))) is None:
                return False, "runtime migration identity verification failed"
            paths = binding.get("paths")
            if not isinstance(paths, list) or len(paths) > 100:
                return False, "runtime migration path budget failed"
            for item in paths:
                if not isinstance(item, dict) or set(item) != {"path", "sha256"} or not isinstance(item.get("path"), str) or utf8_length(item["path"]) > MAX_PATH_LENGTH or re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256"))) is None:
                    return False, "runtime migration path verification failed"
            normalized_bindings: list[tuple[str, str]] = []
            for relative, expected in ((item["path"], item["sha256"]) for item in paths):
                try:
                    normalized = PurePosixPath(relative)
                    if normalized.is_absolute() or not normalized.parts or any(part in {"", ".", ".."} for part in normalized.parts) or normalized.as_posix() != relative:
                        return False, "runtime migration binding contains unsafe paths"
                except GoalFlowTaskError:
                    return False, "runtime migration binding is missing or unsafe"
                normalized_bindings.append((relative, expected))
            bound_paths = [relative for relative, _ in normalized_bindings]
            if len(set(bound_paths)) != len(bound_paths):
                return False, "runtime migration binding contains duplicate paths"
            if len({relative.casefold() for relative, _ in normalized_bindings}) != len(normalized_bindings):
                return False, "runtime migration binding contains case-fold alias paths"
            for relative, expected in normalized_bindings:
                try:
                    if secure_regular_file_sha256(project, relative) != expected:
                        return False, "runtime migration binding is missing or drifted"
                except GoalFlowTaskError:
                    return False, "runtime migration binding is missing or unsafe"
        legacy = recognized_legacy_authorities(project)
        if legacy:
            if migration["status"] not in {"active", "incident"} or not isinstance(binding, dict):
                return False, "dual control planes detected"
            bound = {
                item["path"]: item["sha256"]
                for item in binding["paths"]
                if isinstance(item, dict) and isinstance(item.get("path"), str)
            }
            for relative in legacy:
                expected = bound.get(relative)
                if expected is None or secure_regular_file_sha256(project, relative) != expected:
                    return False, "legacy authority binding is missing or drifted"
        selected = state.get("selected_goal_id")
        if selected is not None and (not isinstance(selected, str) or ID_RE.fullmatch(selected) is None or selected not in goals):
            return False, "runtime selected Goal verification failed"
        slot = state.get("writer_slot")
        if slot is not None:
            if not isinstance(slot, dict) or set(slot) != {"goal_id", "stage_id", "run_id", "targets", "targets_sha256"}:
                return False, "runtime writer slot verification failed"
            if any(not isinstance(slot.get(key), str) or ID_RE.fullmatch(slot[key]) is None for key in ("goal_id", "stage_id", "run_id")):
                return False, "runtime writer slot identity verification failed"
            targets = slot.get("targets")
            if not isinstance(targets, list) or len(targets) > 100 or any(not isinstance(item, str) or utf8_length(item) > MAX_PATH_LENGTH for item in targets):
                return False, "runtime writer slot target verification failed"
            if slot.get("targets_sha256") != hashlib.sha256(canonical_bytes(sorted(targets))).hexdigest():
                return False, "runtime writer slot digest verification failed"
        for goal_id, entry in goals.items():
            if (
                not isinstance(goal_id, str) or ID_RE.fullmatch(goal_id) is None
                or not isinstance(entry, dict)
                or set(entry) != {"state_ref", "sha256", "status", "revision"}
                or re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256"))) is None
                or entry.get("state_ref") != f"objects/sha256/{entry.get('sha256')}.json"
                or entry.get("status") not in {"draft", "active", "blocked", "completed", "cancelled", "archived"}
                or not isinstance(entry.get("revision"), int) or isinstance(entry.get("revision"), bool) or entry["revision"] < 0
            ):
                return False, "runtime Goal index verification failed"
        return True, "verified"
    except (GoalFlowTaskError, OSError, RecursionError, TypeError, ValueError) as exc:
        return False, f"runtime verification failed: {exc}"


def resolve_task_root(explicit: str | None, workspace: str | None = None, host: str = "auto") -> tuple[Path, str]:
    """Resolve one GoalFlow task store without creating or trusting an uninitialized runtime."""
    if explicit:
        return Path(explicit).expanduser().resolve(), "explicit"
    configured = os.environ.get("GOALFLOW_TASK_ROOT")
    if configured:
        return Path(configured).expanduser().resolve(), "GOALFLOW_TASK_ROOT"
    goalflow_home = os.environ.get("GOALFLOW_HOME")
    if goalflow_home:
        return (Path(goalflow_home).expanduser() / "tasks").resolve(), "GOALFLOW_HOME"
    start = Path(workspace or os.getcwd()).expanduser().resolve()
    git_root = find_git_root(start)
    project = git_root or start
    pi_root = project / ".pi-tasks"
    codex_root = project / ".codex-runtime" / "tasks"
    codex_valid, _ = valid_codex_runtime(project)
    if host == "pi":
        return pi_root, "pi"
    if host == "codex":
        if codex_valid:
            return codex_root, "codex"
        return pi_root, "codex-fallback-pi"
    if host != "auto":
        raise GoalFlowTaskError(f"unsupported host: {host}")
    running_in_pi = os.environ.get("PI_CODING_AGENT", "").lower() in {"1", "true", "yes"}
    if running_in_pi and pi_root.is_dir():
        return pi_root, "pi-existing"
    if not running_in_pi and codex_valid and codex_root.is_dir():
        return codex_root, "codex-existing"
    if codex_valid and codex_root.is_dir():
        return codex_root, "codex-existing"
    if pi_root.is_dir():
        return pi_root, "pi-existing"
    if running_in_pi:
        return (pi_root, "pi") if git_root is not None else (Path.home().resolve() / ".pi-tasks", "user-home")
    if codex_valid:
        return codex_root, "codex"
    if git_root is not None:
        return pi_root, "git-root"
    return Path.home().resolve() / ".pi-tasks", "user-home"


def is_link_or_reparse(path: Path) -> bool:
    """Detect symlinks and Windows reparse points without following them."""
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise GoalFlowTaskError(f"cannot inspect filesystem entry {path}: {exc}") from exc
    if path.is_symlink():
        return True
    return bool(getattr(metadata, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def ensure_task_directory(root: Path, candidate: Path, *, allow_missing: bool = True) -> Path:
    """Enforce that a direct task directory is a normal directory below root."""
    canonical_root = root.resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise GoalFlowTaskError(f"task directory is not below task root: {candidate}") from exc
    if candidate.parent != root:
        raise GoalFlowTaskError(f"task directory must be a direct child of task root: {candidate}")
    if is_link_or_reparse(candidate):
        raise GoalFlowTaskError(f"unsafe task directory link or reparse point: {candidate}")
    try:
        exists = candidate.exists()
        resolved = candidate.resolve()
    except OSError as exc:
        raise GoalFlowTaskError(f"cannot resolve task directory {candidate}: {exc}") from exc
    try:
        resolved.relative_to(canonical_root)
    except ValueError as exc:
        raise GoalFlowTaskError(f"task directory escapes task root: {candidate}") from exc
    if exists and not candidate.is_dir():
        raise GoalFlowTaskError(f"task path is not a directory: {candidate}")
    if not exists and not allow_missing:
        raise GoalFlowTaskError(f"task directory is missing: {candidate}")
    return candidate


def task_dir(root: Path, task_id: str, *, allow_missing: bool = True) -> Path:
    root = root.resolve()
    return ensure_task_directory(root, root / require_id(task_id, "task_id"), allow_missing=allow_missing)


def safe_state_path(task_directory: Path, *, required: bool = True) -> Path:
    path = task_directory / "state.json"
    if is_link_or_reparse(path):
        raise GoalFlowTaskError(f"unsafe state.json link or reparse point: {path}")
    if path.exists() and not path.is_file():
        raise GoalFlowTaskError(f"state.json is not a regular file: {path}")
    if required and not path.is_file():
        raise GoalFlowTaskError(f"task state is missing: {path}")
    return path


def normalized_artifact_path(raw: str) -> tuple[str, PurePosixPath]:
    if not isinstance(raw, str):
        raise GoalFlowTaskError(f"artifact path must be a string of at most {MAX_PATH_LENGTH} UTF-8 bytes")
    raw = normalize_unicode(raw)
    if utf8_length(raw) > MAX_PATH_LENGTH:
        raise GoalFlowTaskError(f"artifact path must be a string of at most {MAX_PATH_LENGTH} UTF-8 bytes")
    if "\\" in raw:
        raise GoalFlowTaskError(f"artifact path must use forward slashes: {raw!r}")
    candidate = PurePosixPath(raw)
    if candidate.is_absolute() or not candidate.parts or any(part in {"", ".", ".."} for part in candidate.parts):
        raise GoalFlowTaskError(f"artifact path must be normalized task-relative: {raw!r}")
    normalized = candidate.as_posix()
    if raw != normalized:
        raise GoalFlowTaskError(f"artifact path must already be normalized: {raw!r}")
    if not normalized.startswith("artifacts/") or normalized == "artifacts/":
        raise GoalFlowTaskError("artifact path must be below artifacts/")
    return normalized, candidate


def safe_artifact_path(task_directory: Path, raw: str) -> tuple[str, Path]:
    normalized, candidate = normalized_artifact_path(raw)
    target = task_directory.joinpath(*candidate.parts)
    current = task_directory
    for part in candidate.parts:
        current /= part
        if is_link_or_reparse(current):
            raise GoalFlowTaskError(f"artifact path contains a link or reparse point: {raw!r}")
    try:
        target.resolve().relative_to(task_directory.resolve())
    except (OSError, ValueError) as exc:
        raise GoalFlowTaskError(f"artifact path escapes task directory: {raw!r}") from exc
    return normalized, target


def file_digest(path: Path, *, max_bytes: int = MAX_ARTIFACT_FILE_BYTES) -> str:
    digest = hashlib.sha256()
    total = 0
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(min(1024 * 1024, max_bytes + 1 - total)):
                total += len(chunk)
                if total > max_bytes:
                    raise GoalFlowTaskError(f"artifact exceeds {max_bytes} bytes: {path}")
                digest.update(chunk)
    except GoalFlowTaskError:
        raise
    except OSError as exc:
        raise GoalFlowTaskError(f"cannot hash artifact {path}: {exc}") from exc
    return digest.hexdigest()


def text_issue(value: Any, label: str, *, nonempty: bool = False, maximum: int = MAX_TEXT_LENGTH) -> str | None:
    if not isinstance(value, str):
        return f"{label} must be a string"
    if nonempty and not value.strip():
        return f"{label} must be a non-empty string"
    try:
        length = utf8_length(value)
    except GoalFlowTaskError as exc:
        return f"{label} is not valid Unicode: {exc}"
    if length > maximum:
        return f"{label} exceeds {maximum} UTF-8 bytes"
    return None


def require_new_context_line(value: Any, label: str, *, maximum: int, nonempty: bool = False) -> str:
    """Validate new parent-facing task text without invalidating older schema-v2 records."""
    issue = text_issue(value, label, nonempty=nonempty, maximum=maximum)
    if issue:
        raise GoalFlowTaskError(issue)
    if "\n" in value or "\r" in value:
        raise GoalFlowTaskError(f"{label} must be single-line; store detailed text as a task artifact")
    return value


def extension_issues(value: Any, label: str) -> list[str]:
    issues: list[str] = []
    nodes = 0
    pending: list[tuple[Any, int]] = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        nodes += 1
        if nodes > MAX_EXTENSION_NODES:
            return [f"{label} exceeds {MAX_EXTENSION_NODES} JSON nodes"]
        if depth > MAX_EXTENSION_DEPTH:
            return [f"{label} exceeds nesting depth {MAX_EXTENSION_DEPTH}"]
        if isinstance(item, dict):
            if len(item) > MAX_EXTENSION_PROPERTIES:
                issues.append(f"{label} object exceeds {MAX_EXTENSION_PROPERTIES} properties")
            for key, child in item.items():
                try:
                    invalid_key = not isinstance(key, str) or utf8_length(key) > 256
                except GoalFlowTaskError:
                    invalid_key = True
                if invalid_key:
                    issues.append(f"{label} has an invalid, non-Unicode, or overlong property name")
                pending.append((child, depth + 1))
        elif isinstance(item, list):
            if len(item) > MAX_EXTENSION_PROPERTIES:
                issues.append(f"{label} array exceeds {MAX_EXTENSION_PROPERTIES} items")
            pending.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            try:
                if utf8_length(item) > MAX_TEXT_LENGTH:
                    issues.append(f"{label} string exceeds {MAX_TEXT_LENGTH} UTF-8 bytes")
            except GoalFlowTaskError:
                issues.append(f"{label} contains an unpaired Unicode surrogate")
        elif isinstance(item, float) and not math.isfinite(item):
            issues.append(f"{label} contains a non-finite number")
        elif item is not None and not isinstance(item, (bool, int, float)):
            issues.append(f"{label} contains a non-JSON value")
    return issues


def state_issues(state: dict[str, Any], directory: Path | None = None) -> list[str]:
    try:
        strict_json_value(state)
    except (GoalFlowTaskError, RecursionError, MemoryError) as exc:
        return [f"state is not bounded standard JSON: {exc}"]
    issues: list[str] = []
    missing = REQUIRED_STATE_KEYS - state.keys()
    extra = state.keys() - (REQUIRED_STATE_KEYS | OPTIONAL_STATE_KEYS)
    if missing:
        issues.append(f"missing fields: {sorted(missing)}")
    if extra:
        issues.append(f"unknown fields: {sorted(extra)}")
    if state.get("schema_version") != SCHEMA_VERSION:
        issues.append(f"schema_version must be {SCHEMA_VERSION}")
    if not isinstance(state.get("task_id"), str) or not ID_RE.fullmatch(state.get("task_id", "")):
        issues.append("invalid task_id")
    elif directory is not None and state["task_id"] != directory.name:
        issues.append(f"task_id must equal directory name {directory.name!r}")
    if issue := text_issue(state.get("title"), "title", nonempty=True, maximum=1024):
        issues.append(issue)
    if state.get("status") not in TASK_STATUSES:
        issues.append("invalid task status")
    times = {field: parse_time(state.get(field)) for field in ("created_at", "updated_at", "heartbeat_at")}
    for field, parsed in times.items():
        if parsed is None:
            issues.append(f"invalid {field}")
    if all(times.values()):
        if not times["created_at"] <= times["heartbeat_at"] <= times["updated_at"]:
            issues.append("timestamps must satisfy created_at <= heartbeat_at <= updated_at")
    workspace = state.get("workspace")
    if not isinstance(workspace, dict) or set(workspace) != {"root", "task_root", "resolution"}:
        issues.append("workspace must contain exactly root, task_root, resolution")
    elif not all(isinstance(workspace.get(key), str) and workspace[key] for key in workspace):
        issues.append("workspace values must be non-empty strings")
    elif any(utf8_length(workspace[key]) > MAX_PATH_LENGTH for key in ("root", "task_root")):
        issues.append(f"workspace paths exceed {MAX_PATH_LENGTH} UTF-8 bytes")
    elif workspace["resolution"] not in WORKSPACE_RESOLUTIONS:
        issues.append("workspace.resolution is invalid")
    binding = state.get("goalflow")
    if binding is not None:
        if not isinstance(binding, dict) or set(binding) != GOALFLOW_BINDING_KEYS:
            issues.append("goalflow binding fields do not match schema")
        else:
            for field in ("project_root", "runtime_id", "goal_id"):
                if not isinstance(binding.get(field), str) or not binding[field].strip():
                    issues.append(f"goalflow.{field} must be a non-empty string")
            if isinstance(binding.get("project_root"), str) and utf8_length(binding["project_root"]) > MAX_PATH_LENGTH:
                issues.append(f"goalflow.project_root exceeds {MAX_PATH_LENGTH} UTF-8 bytes")
            if not isinstance(binding.get("project_root_identity"), str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", binding["project_root_identity"]):
                issues.append("goalflow.project_root_identity is invalid")
            for field in ("runtime_id", "goal_id", "stage_id", "run_id"):
                value = binding.get(field)
                if value is not None and (not isinstance(value, str) or not ID_RE.fullmatch(value)):
                    issues.append(f"goalflow.{field} is invalid")
            if binding.get("run_id") is not None and binding.get("stage_id") is None:
                issues.append("goalflow.run_id requires stage_id")
    steps = state.get("steps")
    if not isinstance(steps, list):
        issues.append("steps must be an array")
    elif len(steps) > MAX_STEPS:
        issues.append(f"steps exceeds {MAX_STEPS} items")
    else:
        seen_steps: set[str] = set()
        for index, step in enumerate(steps):
            prefix = f"steps[{index}]"
            if not isinstance(step, dict):
                issues.append(f"{prefix} must be an object")
                continue
            if set(step) != REQUIRED_STEP_KEYS:
                issues.append(f"{prefix} fields do not match schema")
            step_id = step.get("id")
            if not isinstance(step_id, str) or not ID_RE.fullmatch(step_id):
                issues.append(f"{prefix}.id is invalid")
            elif step_id in seen_steps:
                issues.append(f"duplicate step id: {step_id}")
            else:
                seen_steps.add(step_id)
            if step.get("status") not in STEP_STATUSES:
                issues.append(f"{prefix}.status is invalid")
            if issue := text_issue(step.get("name"), f"{prefix}.name", nonempty=True, maximum=1024):
                issues.append(issue)
            if issue := text_issue(step.get("note"), f"{prefix}.note"):
                issues.append(issue)
            started = parse_time(step.get("started_at")) if step.get("started_at") is not None else None
            completed = parse_time(step.get("completed_at")) if step.get("completed_at") is not None else None
            if step.get("started_at") is not None and started is None:
                issues.append(f"{prefix}.started_at is invalid")
            if step.get("completed_at") is not None and completed is None:
                issues.append(f"{prefix}.completed_at is invalid")
            status = step.get("status")
            if status == "pending" and (started is not None or completed is not None):
                issues.append(f"{prefix} pending step must have null timestamps")
            if status in {"running", "blocked"} and (started is None or completed is not None):
                issues.append(f"{prefix} active step requires started_at and null completed_at")
            if status in {"done", "failed"} and (started is None or completed is None):
                issues.append(f"{prefix} done/failed step requires both timestamps")
            if status in {"skipped", "canceled"} and completed is None:
                issues.append(f"{prefix} skipped/canceled step requires completed_at")
            if started and completed and started > completed:
                issues.append(f"{prefix} timestamps must satisfy started_at <= completed_at")
            if times.get("created_at") and started and started < times["created_at"]:
                issues.append(f"{prefix}.started_at precedes task creation")
            if times.get("updated_at") and completed and completed > times["updated_at"]:
                issues.append(f"{prefix}.completed_at exceeds task updated_at")
            if not isinstance(step.get("extensions"), dict):
                issues.append(f"{prefix}.extensions must be an object")
            else:
                issues.extend(extension_issues(step["extensions"], f"{prefix}.extensions"))
    artifacts = state.get("artifacts")
    if not isinstance(artifacts, list):
        issues.append("artifacts must be an array")
    elif len(artifacts) > MAX_ARTIFACTS:
        issues.append(f"artifacts exceeds {MAX_ARTIFACTS} items")
    else:
        seen_artifacts: set[str] = set()
        for index, artifact in enumerate(artifacts):
            prefix = f"artifacts[{index}]"
            if not isinstance(artifact, dict):
                issues.append(f"{prefix} must be an object")
                continue
            if set(artifact) != REQUIRED_ARTIFACT_KEYS:
                issues.append(f"{prefix} fields do not match schema")
            raw_path = artifact.get("path")
            if not isinstance(raw_path, str):
                issues.append(f"{prefix}.path must be a string")
            else:
                if raw_path in seen_artifacts:
                    issues.append(f"duplicate artifact path: {raw_path}")
                seen_artifacts.add(raw_path)
                try:
                    if directory is None:
                        normalized_artifact_path(raw_path)
                    else:
                        safe_artifact_path(directory, raw_path)
                except GoalFlowTaskError as exc:
                    issues.append(str(exc))
            if artifact.get("kind") not in ARTIFACT_KINDS:
                issues.append(f"{prefix}.kind is invalid")
            if issue := text_issue(artifact.get("description"), f"{prefix}.description", maximum=4096):
                issues.append(issue)
            registered = parse_time(artifact.get("registered_at"))
            if registered is None:
                issues.append(f"{prefix}.registered_at is invalid")
            elif times.get("created_at") and times.get("updated_at") and not times["created_at"] <= registered <= times["updated_at"]:
                issues.append(f"{prefix}.registered_at must be within task lifetime")
            size = artifact.get("size_bytes")
            if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0):
                issues.append(f"{prefix}.size_bytes must be a non-negative integer or null")
            if artifact.get("sha256") is not None and not re.fullmatch(r"[0-9a-f]{64}", str(artifact.get("sha256"))):
                issues.append(f"{prefix}.sha256 is invalid")
            if not isinstance(artifact.get("extensions"), dict):
                issues.append(f"{prefix}.extensions must be an object")
            else:
                issues.extend(extension_issues(artifact["extensions"], f"{prefix}.extensions"))
    if issue := text_issue(state.get("summary"), "summary"):
        issues.append(issue)
    elif state.get("status") == "done" and not state["summary"].strip():
        issues.append("done task requires a non-empty summary")
    if state.get("status") == "done" and isinstance(steps, list):
        incomplete = [step.get("id", "?") for step in steps if not isinstance(step, dict) or step.get("status") not in DONE_STEP_STATUSES]
        if incomplete:
            issues.append(f"done task requires every step in {sorted(DONE_STEP_STATUSES)}: {incomplete[:10]}")
    blocker = state.get("blocker")
    if blocker is not None and (
        not isinstance(blocker, dict)
        or set(blocker) != {"reason", "next_action", "since"}
        or not isinstance(blocker.get("reason"), str)
        or not blocker.get("reason", "").strip()
        or not isinstance(blocker.get("next_action"), str)
        or not blocker.get("next_action", "").strip()
        or parse_time(blocker.get("since")) is None
    ):
        issues.append("blocker must be null or contain non-empty reason/next_action and valid since")
    if isinstance(blocker, dict):
        for field in ("reason", "next_action"):
            if issue := text_issue(blocker.get(field), f"blocker.{field}", nonempty=True, maximum=4096):
                issues.append(issue)
        since = parse_time(blocker.get("since"))
        if since and times.get("created_at") and times.get("updated_at") and not times["created_at"] <= since <= times["updated_at"]:
            issues.append("blocker.since must be within task lifetime")
    if state.get("status") == "blocked" and blocker is None:
        issues.append("blocked task requires blocker")
    elif state.get("status") != "blocked" and blocker is not None:
        issues.append("only blocked task may contain blocker")
    error = state.get("error")
    if error is not None and (
        not isinstance(error, dict)
        or set(error) != {"code", "message", "at"}
        or not isinstance(error.get("code"), str)
        or not error.get("code", "").strip()
        or not isinstance(error.get("message"), str)
        or not error.get("message", "").strip()
        or parse_time(error.get("at")) is None
    ):
        issues.append("error must be null or contain non-empty code/message and valid at")
    if isinstance(error, dict):
        for field in ("code", "message"):
            if issue := text_issue(error.get(field), f"error.{field}", nonempty=True, maximum=4096):
                issues.append(issue)
        error_at = parse_time(error.get("at"))
        if error_at and times.get("created_at") and times.get("updated_at") and not times["created_at"] <= error_at <= times["updated_at"]:
            issues.append("error.at must be within task lifetime")
    if state.get("status") == "failed" and error is None:
        issues.append("failed task requires error")
    elif state.get("status") != "failed" and error is not None:
        issues.append("only failed task may contain error")
    if not isinstance(state.get("extensions"), dict):
        issues.append("extensions must be an object")
    else:
        issues.extend(extension_issues(state["extensions"], "extensions"))
    return issues[:MAX_FINDINGS]


def make_step(step_id: str, name: str) -> dict[str, Any]:
    require_new_context_line(name, "step name", maximum=MAX_NEW_TASK_STEP_NAME_BYTES, nonempty=True)
    return {
        "id": require_id(step_id, "step id"), "name": name, "status": "pending", "note": "",
        "started_at": None, "completed_at": None, "extensions": {},
    }


def new_state(
    task_id: str, title: str, root: Path, source: str, workspace: Path,
    steps: list[str], goalflow_binding: dict[str, Any] | None = None,
) -> dict[str, Any]:
    timestamp = now_iso()
    if len(steps) > MAX_STEPS:
        raise GoalFlowTaskError(f"steps exceeds {MAX_STEPS} items")
    used: set[str] = set()
    records = []
    for index, name in enumerate(steps, 1):
        base = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-.") or f"step-{index}"
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}-{suffix}"
            suffix += 1
        used.add(candidate)
        records.append(make_step(candidate, name))
    return {
        "schema_version": SCHEMA_VERSION,
        "task_id": require_id(task_id, "task_id"),
        "title": title,
        "status": "running",
        "created_at": timestamp,
        "updated_at": timestamp,
        "heartbeat_at": timestamp,
        "workspace": {"root": str(workspace.resolve()), "task_root": str(root.resolve()), "resolution": source},
        "goalflow": goalflow_binding,
        "steps": records,
        "artifacts": [],
        "summary": "",
        "blocker": None,
        "error": None,
        "extensions": {},
    }


def scan_task_dirs(root: Path) -> tuple[list[Path], list[tuple[Path, str]]]:
    """List task directories without traversing directory links or reparse points."""
    root = root.resolve()
    if not root.exists():
        return [], []
    safe: list[Path] = []
    unsafe: list[tuple[Path, str]] = []
    try:
        entries = sorted(root.iterdir())
    except OSError as exc:
        raise GoalFlowTaskError(f"cannot list task root {root}: {exc}") from exc
    visible_count = sum(not path.name.startswith(".") for path in entries)
    if visible_count > MAX_TASK_DIRECTORIES:
        raise GoalFlowTaskError(f"task directory budget exceeded: {visible_count} > {MAX_TASK_DIRECTORIES}")
    for path in entries:
        if path.name.startswith("."):
            continue
        try:
            if is_link_or_reparse(path):
                unsafe.append((path, "link or reparse point"))
            elif path.is_dir():
                safe.append(ensure_task_directory(root, path, allow_missing=False))
        except GoalFlowTaskError as exc:
            unsafe.append((path, str(exc)))
    return safe, unsafe


def all_task_dirs(root: Path) -> list[Path]:
    safe, unsafe = scan_task_dirs(root)
    if unsafe:
        details = "; ".join(f"{path.name}: {reason}" for path, reason in unsafe)
        raise GoalFlowTaskError(f"unsafe task directory entries: {details}")
    return safe


def load_valid(task_directory: Path, *, directory_fd: int | None = None) -> dict[str, Any]:
    state = read_task_state(directory_fd, task_directory / "state.json") if directory_fd is not None else read_json(safe_state_path(task_directory))
    issues = state_issues(state, task_directory)
    if issues:
        raise GoalFlowTaskError("state schema errors: " + "; ".join(issues))
    return state


def write_mutation(task_directory: Path, mutate: Any, operation: str) -> dict[str, Any]:
    with SecureTaskDirectory(task_directory) as secured:
        _secure_read_file(secured.fd, "state.json", max_bytes=MAX_STATE_JSON_BYTES, label="state.json")
        with TaskLock(task_directory, directory_fd=secured.fd):
            state = load_valid(task_directory, directory_fd=secured.fd)
            if state["status"] in TERMINAL_TASK_STATUSES:
                raise GoalFlowTaskError(f"cannot {operation} terminal task in status {state['status']}")
            mutate(state)
            state["updated_at"] = now_iso()
            issues = state_issues(state, task_directory)
            if issues:
                raise GoalFlowTaskError("refusing invalid mutation: " + "; ".join(issues))
            atomic_json(task_directory / "state.json", state, directory_fd=secured.fd)
            return state


def command_init(args: argparse.Namespace, root: Path, source: str) -> dict[str, Any]:
    require_new_context_line(args.title, "title", maximum=MAX_NEW_TASK_TITLE_BYTES, nonempty=True)
    directory = task_dir(root, args.task_id)
    if directory.exists() and any(directory.iterdir()):
        raise GoalFlowTaskError(f"task directory is not empty: {directory}")
    directory.mkdir(parents=True, exist_ok=True)
    ensure_task_directory(root, directory, allow_missing=False)
    workspace = Path(args.workspace or os.getcwd()).expanduser().resolve()
    state = new_state(
        args.task_id, args.title, root, source, workspace, args.step or [],
        getattr(args, "goalflow_binding", None),
    )
    issues = state_issues(state, directory)
    if issues:
        raise GoalFlowTaskError("refusing invalid initial state: " + "; ".join(issues))
    with SecureTaskDirectory(directory) as secured:
        with TaskLock(directory, directory_fd=secured.fd):
            try:
                existing = os.open("state.json", _secure_file_flags(), dir_fd=secured.fd)
            except FileNotFoundError:
                existing = None
            if existing is not None:
                _close_descriptor(existing)
                raise GoalFlowTaskError(f"task already exists: {args.task_id}")
            try:
                os.mkdir("artifacts", dir_fd=secured.fd)
            except FileExistsError:
                artifacts_fd = os.open("artifacts", _secure_directory_flags(), dir_fd=secured.fd)
                _close_descriptor(artifacts_fd)
            atomic_json(directory / "state.json", state, directory_fd=secured.fd)
    return {"status": "initialized", "task_id": args.task_id, "state": str(directory / "state.json")}


def command_heartbeat(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    directory = task_dir(root, args.task_id)
    timestamp = now_iso()
    state = write_mutation(directory, lambda value: value.update({"heartbeat_at": timestamp}), "heartbeat")
    return {"task_id": args.task_id, "status": state["status"], "heartbeat_at": state["heartbeat_at"]}


def command_update(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    directory = task_dir(root, args.task_id)
    old_status: str | None = None
    if args.summary is not None:
        require_new_context_line(args.summary, "summary", maximum=MAX_NEW_TASK_SUMMARY_BYTES)
    if args.reason is not None:
        require_new_context_line(args.reason, "reason", maximum=MAX_NEW_TASK_CONTROL_TEXT_BYTES, nonempty=True)
    if args.next_action is not None:
        require_new_context_line(args.next_action, "next action", maximum=MAX_NEW_TASK_CONTROL_TEXT_BYTES, nonempty=True)
    if args.error_code is not None:
        require_new_context_line(args.error_code, "error code", maximum=128, nonempty=True)

    def mutate(state: dict[str, Any]) -> None:
        nonlocal old_status
        old = state["status"]
        old_status = old
        new = args.status
        if new != old and new not in TRANSITIONS[old]:
            raise GoalFlowTaskError(f"illegal task transition: {old} -> {new}")
        if new == "blocked":
            if not args.reason or not args.reason.strip() or not args.next_action or not args.next_action.strip():
                raise GoalFlowTaskError("blocked status requires --reason and --next-action")
            state["blocker"] = {"reason": args.reason, "next_action": args.next_action, "since": now_iso()}
        else:
            state["blocker"] = None
        if new == "failed":
            code = args.error_code if args.error_code and args.error_code.strip() else "task_failed"
            message = args.reason if args.reason and args.reason.strip() else "task failed"
            state["error"] = {"code": code, "message": message, "at": now_iso()}
        else:
            state["error"] = None
        if args.summary is not None:
            state["summary"] = args.summary
        if new == "done" and not state["summary"].strip():
            raise GoalFlowTaskError("done status requires a non-empty --summary or existing summary")
        if new == "done":
            incomplete = [step["id"] for step in state["steps"] if step["status"] not in DONE_STEP_STATUSES]
            if incomplete:
                raise GoalFlowTaskError(f"done status requires closed steps {sorted(DONE_STEP_STATUSES)}; incomplete: {incomplete}")
        state["status"] = new
        state["heartbeat_at"] = now_iso()

    state = write_mutation(directory, mutate, "update")
    return {"task_id": args.task_id, "old_status": old_status, "status": state["status"]}


def command_step(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    directory = task_dir(root, args.task_id)
    if args.note is not None:
        require_new_context_line(args.note, "step note", maximum=MAX_NEW_TASK_NOTE_BYTES)

    def mutate(state: dict[str, Any]) -> None:
        matches = [step for step in state["steps"] if step["id"] == args.step_id]
        if not matches:
            raise GoalFlowTaskError(f"unknown step: {args.step_id}")
        step = matches[0]
        old = step["status"]
        new = args.status
        if new != old and new not in STEP_TRANSITIONS[old]:
            raise GoalFlowTaskError(f"illegal step transition: {old} -> {new}")
        if new == old and old in {"done", "failed", "skipped", "canceled"}:
            raise GoalFlowTaskError(f"cannot rewrite terminal step in status {old}")
        step["status"] = new
        if args.note is not None:
            step["note"] = args.note
        timestamp = now_iso()
        if new in {"running", "blocked", "done", "failed"} and step["started_at"] is None:
            step["started_at"] = timestamp
        if new in {"done", "failed", "skipped", "canceled"}:
            step["completed_at"] = timestamp
        else:
            step["completed_at"] = None
        state["heartbeat_at"] = timestamp

    state = write_mutation(directory, mutate, "update a step on")
    step = next(item for item in state["steps"] if item["id"] == args.step_id)
    return {"task_id": args.task_id, "step_id": args.step_id, "status": step["status"]}


def command_artifact(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    directory = task_dir(root, args.task_id)
    normalized, candidate = normalized_artifact_path(args.path)
    require_new_context_line(args.description, "artifact description", maximum=MAX_NEW_TASK_ARTIFACT_DESCRIPTION_BYTES)

    def mutate(state: dict[str, Any]) -> None:
        if any(item["path"] == normalized for item in state["artifacts"]):
            raise GoalFlowTaskError(f"artifact already registered: {normalized}")
        if len(state["artifacts"]) >= MAX_ARTIFACTS:
            raise GoalFlowTaskError(f"artifact count limit reached: {MAX_ARTIFACTS}")
        with SecureTaskDirectory(directory) as secured:
            artifact_fd = secured.fd
            opened: list[int] = []
            try:
                for part in candidate.parts[:-1]:
                    artifact_fd = os.open(part, _secure_directory_flags(), dir_fd=artifact_fd)
                    opened.append(artifact_fd)
                data = _secure_read_file(artifact_fd, candidate.parts[-1], max_bytes=MAX_ARTIFACT_FILE_BYTES, label=f"artifact {normalized}")
            finally:
                for descriptor in reversed(opened):
                    _close_descriptor(descriptor)
        size, digest = len(data), hashlib.sha256(data).hexdigest()
        state["artifacts"].append({
            "path": normalized,
            "kind": args.kind,
            "description": args.description,
            "registered_at": now_iso(),
            "size_bytes": size,
            "sha256": digest,
            "extensions": {},
        })
        state["heartbeat_at"] = now_iso()

    write_mutation(directory, mutate, "register an artifact on")
    return {"task_id": args.task_id, "path": normalized, "status": "registered"}


def task_status_record(
    directory: Path, stale_after: int, binding_validator: BindingValidator | None = None,
) -> dict[str, Any]:
    state = read_json(safe_state_path(directory))
    issues = state_issues(state, directory)
    heartbeat = parse_time(state.get("heartbeat_at"))
    stale = bool(state.get("status") == "running" and heartbeat and (datetime.now(UTC) - heartbeat).total_seconds() > stale_after)
    binding_error = binding_validator(state["goalflow"]) if binding_validator and state.get("goalflow") else None
    return {
        "directory": directory.name, "task_id": state.get("task_id"), "title": state.get("title"),
        "status": state.get("status"), "heartbeat_at": state.get("heartbeat_at"), "stale": stale,
        "goalflow": state.get("goalflow"), "binding_valid": binding_error is None,
        "binding_error": binding_error, "schema_valid": not issues, "schema_issues": issues,
    }


def command_status(
    args: argparse.Namespace, root: Path, binding_validator: BindingValidator | None = None,
) -> dict[str, Any]:
    unsafe: list[tuple[Path, str]] = []
    if args.task_id:
        directories = [task_dir(root, args.task_id)]
    else:
        directories, unsafe = scan_task_dirs(root)
    records = [
        {"directory": path.name, "status": "unsafe_task_directory", "schema_valid": False, "error": reason}
        for path, reason in unsafe
    ]
    for directory in directories:
        try:
            state_path = safe_state_path(directory, required=False)
            if not state_path.is_file():
                records.append({"directory": directory.name, "status": "missing_state", "schema_valid": False})
                continue
            records.append(task_status_record(directory, args.stale_after, binding_validator))
        except GoalFlowTaskError as exc:
            records.append({"directory": directory.name, "status": "invalid_state", "schema_valid": False, "error": str(exc)})
    return {"task_root": str(root), "tasks": records}


def scan_artifact_files(directory: Path) -> tuple[list[Path], list[tuple[Path, str]]]:
    artifacts = directory / "artifacts"
    if is_link_or_reparse(artifacts):
        return [], [(artifacts, "artifacts entry is not a normal directory")]
    try:
        if not artifacts.exists():
            return [], []
        if not artifacts.is_dir():
            return [], [(artifacts, "artifacts entry is not a normal directory")]
    except OSError as exc:
        return [], [(artifacts, f"cannot inspect artifacts directory: {exc}")]
    files: list[Path] = []
    unsafe: list[tuple[Path, str]] = []
    pending = [artifacts]
    entries_seen = 0
    directories_seen = 0
    while pending:
        parent = pending.pop()
        directories_seen += 1
        if directories_seen > MAX_DOCTOR_ARTIFACT_DIRECTORIES:
            unsafe.append((parent, f"artifact directory budget exceeded: {MAX_DOCTOR_ARTIFACT_DIRECTORIES}"))
            break
        try:
            entries = list(parent.iterdir())
        except OSError as exc:
            unsafe.append((parent, f"cannot list artifact directory: {exc}"))
            continue
        entries_seen += len(entries)
        if entries_seen > MAX_DOCTOR_ARTIFACT_ENTRIES:
            unsafe.append((parent, f"artifact entry budget exceeded: {MAX_DOCTOR_ARTIFACT_ENTRIES}"))
            break
        for path in entries:
            try:
                if is_link_or_reparse(path):
                    unsafe.append((path, "artifact link or reparse point"))
                elif path.is_dir():
                    pending.append(path)
                elif path.is_file():
                    files.append(path)
                else:
                    unsafe.append((path, "artifact entry is not a regular file or directory"))
            except (GoalFlowTaskError, OSError) as exc:
                unsafe.append((path, f"cannot inspect artifact entry: {exc}"))
    return sorted(files), unsafe


def inspect_state_lock(directory: Path) -> dict[str, Any] | None:
    lock = directory / ".state.lock"
    try:
        if is_link_or_reparse(lock):
            return {"code": "unsafe_state_lock", "task_dir": directory.name, "detail": "lock is a link or reparse point"}
        if not lock.exists():
            return None
        if not lock.is_dir():
            return {"code": "malformed_state_lock", "task_dir": directory.name, "detail": "lock is not a directory"}
        owner_path = lock / "owner.json"
        if is_link_or_reparse(owner_path) or not owner_path.is_file():
            return {"code": "malformed_state_lock", "task_dir": directory.name, "detail": "owner.json is missing, unsafe, or not a regular file"}
        owner = parse_json_object(read_bounded_bytes(owner_path, max_bytes=4096), owner_path)
        issues = lock_owner_issues(owner)
        if issues:
            return {"code": "malformed_state_lock", "task_dir": directory.name, "detail": "; ".join(issues), "owner": owner}
        extras = sorted(path.name for path in lock.iterdir() if path.name != "owner.json")
        if extras:
            return {"code": "malformed_state_lock", "task_dir": directory.name, "detail": f"unexpected lock entries: {extras[:10]}", "owner": owner}
        return {"code": "state_lock_held", "task_dir": directory.name, "detail": "lock is held; reconcile explicitly", "owner": owner}
    except (GoalFlowTaskError, OSError, RecursionError) as exc:
        return {"code": "malformed_state_lock", "task_dir": directory.name, "detail": str(exc)}


def doctor(
    root: Path, stale_after: int, binding_validator: BindingValidator | None = None,
) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    identities: dict[str, list[str]] = {}
    checked = 0
    hashed_bytes = 0
    try:
        directories, unsafe_directories = scan_task_dirs(root)
    except (GoalFlowTaskError, OSError, RecursionError) as exc:
        return {"task_root": str(root), "tasks_checked": 0, "ok": False, "findings": [{"code": "resource_or_io", "task_dir": None, "detail": str(exc)}]}
    for path, reason in unsafe_directories:
        findings.append({"code": "unsafe_task_directory", "task_dir": path.name, "detail": reason})
    for directory in directories:
        lock_finding = inspect_state_lock(directory)
        if lock_finding:
            findings.append(lock_finding)
        try:
            state_path = safe_state_path(directory, required=False)
        except (GoalFlowTaskError, OSError, RecursionError) as exc:
            findings.append({"code": "unsafe_state_path", "task_dir": directory.name, "detail": str(exc)})
            continue
        if not state_path.is_file():
            findings.append({"code": "missing_state", "task_dir": directory.name, "detail": "task directory has no state.json"})
            continue
        checked += 1
        try:
            state = read_json(state_path)
        except (GoalFlowTaskError, OSError, RecursionError) as exc:
            findings.append({"code": "invalid_json", "task_dir": directory.name, "detail": str(exc)})
            continue
        identity = state.get("task_id")
        if isinstance(identity, str):
            identities.setdefault(identity, []).append(directory.name)
            if identity != directory.name:
                findings.append({"code": "task_id_directory_mismatch", "task_dir": directory.name, "detail": identity})
        for issue in state_issues(state, directory):
            findings.append({"code": "schema", "task_dir": directory.name, "detail": issue})
        if binding_validator and state.get("goalflow"):
            try:
                binding_error = binding_validator(state["goalflow"])
            except Exception as exc:
                binding_error = str(exc)
            if binding_error:
                findings.append({"code": "goalflow_binding", "task_dir": directory.name, "detail": binding_error})
        heartbeat = parse_time(state.get("heartbeat_at"))
        if state.get("status") == "running" and heartbeat is not None:
            age = int((datetime.now(UTC) - heartbeat).total_seconds())
            if age > stale_after:
                findings.append({"code": "stale_running", "task_dir": directory.name, "detail": f"heartbeat age {age}s exceeds {stale_after}s"})
        registered: set[str] = set()
        if isinstance(state.get("artifacts"), list):
            for item in state["artifacts"]:
                if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                    continue
                try:
                    normalized, artifact_path = safe_artifact_path(directory, item["path"])
                except GoalFlowTaskError:
                    continue
                registered.add(normalized)
                try:
                    if not artifact_path.is_file():
                        findings.append({"code": "missing_artifact", "task_dir": directory.name, "detail": normalized})
                        continue
                    size = artifact_path.stat().st_size
                    if size > MAX_ARTIFACT_FILE_BYTES or hashed_bytes + size > MAX_DOCTOR_HASH_BYTES:
                        findings.append({"code": "resource_budget", "task_dir": directory.name, "detail": f"artifact hash budget exceeded: {normalized}"})
                        continue
                    hashed_bytes += size
                    if item.get("size_bytes") != size or item.get("sha256") != file_digest(artifact_path):
                        findings.append({"code": "artifact_drift", "task_dir": directory.name, "detail": normalized})
                except (GoalFlowTaskError, OSError) as exc:
                    findings.append({"code": "artifact_io", "task_dir": directory.name, "detail": f"{normalized}: {exc}"})
        artifact_files, unsafe_artifacts = scan_artifact_files(directory)
        for path, reason in unsafe_artifacts:
            try:
                relative_detail = path.relative_to(directory).as_posix()
            except ValueError:
                relative_detail = str(path)
            code = "resource_budget" if "budget exceeded" in reason else "unsafe_artifact_path"
            findings.append({"code": code, "task_dir": directory.name, "detail": f"{relative_detail}: {reason}"})
        for path in artifact_files:
            relative = path.relative_to(directory).as_posix()
            if relative not in registered:
                findings.append({"code": "orphan_artifact", "task_dir": directory.name, "detail": relative})
        if len(findings) >= MAX_FINDINGS:
            findings.append({"code": "resource_budget", "task_dir": directory.name, "detail": f"finding budget exceeded: {MAX_FINDINGS}"})
            break
    for identity, identity_directories in sorted(identities.items()):
        if len(identity_directories) > 1:
            findings.append({"code": "duplicate_task_id", "task_id": identity, "detail": identity_directories})
    return {"task_root": str(root), "tasks_checked": checked, "ok": not findings, "findings": findings[:MAX_FINDINGS + 1]}


def slug_step(value: str, index: int, used: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-.") or f"step-{index}"
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def legacy_time(value: Any, fallback: str) -> str:
    return value if parse_time(value) else fallback


def migrate_state(old: dict[str, Any], directory: Path, root: Path) -> tuple[dict[str, Any], list[str]]:
    changes: list[str] = []
    fallback = datetime.fromtimestamp((directory / "state.json").stat().st_mtime, UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    source_task_id = old.get("task_id")
    task_id = directory.name
    if source_task_id != task_id:
        changes.append("repaired task_id to match directory and preserved source identity")
    status_map = {"completed": "done", "cancelled": "canceled", "active": "running"}
    status = status_map.get(old.get("status"), old.get("status", "running"))
    if status not in TASK_STATUSES:
        status = "blocked"
        changes.append("mapped unknown status to blocked")
    created = legacy_time(old.get("created_at"), fallback)
    updated = legacy_time(old.get("updated_at"), created)
    if parse_time(updated) < parse_time(created):
        updated = created
        changes.append("repaired updated_at ordering")
    heartbeat = legacy_time(old.get("heartbeat_at"), updated)
    if not parse_time(created) <= parse_time(heartbeat) <= parse_time(updated):
        heartbeat = updated
        changes.append("repaired heartbeat_at ordering")
    old_workspace = old.get("workspace")
    if isinstance(old_workspace, dict):
        workspace_root = old_workspace.get("root") or old_workspace.get("cwd") or str(directory.parent)
    elif isinstance(old_workspace, str):
        workspace_root = old_workspace
    else:
        workspace_root = str(directory.parent)
    workspace = {"root": str(workspace_root), "task_root": str(root.resolve()), "resolution": "migration"}

    source_steps = old.get("steps", [])
    if isinstance(source_steps, dict):
        source_steps = [dict(value, name=key) if isinstance(value, dict) else {"name": key, "status": value} for key, value in source_steps.items()]
        changes.append("converted steps object to array")
    if not isinstance(source_steps, list):
        source_steps = []
        changes.append("replaced invalid steps")
    steps: list[dict[str, Any]] = []
    used: set[str] = set()
    for index, item in enumerate(source_steps, 1):
        if isinstance(item, str):
            item = {"name": item, "status": "pending"}
        if not isinstance(item, dict):
            item = {"name": f"Step {index}", "status": "pending", "legacy_value": repr(item)}
        name = str(item.get("name") or item.get("id") or f"Step {index}")
        if not name.strip():
            name = f"Step {index}"
        supplied_id = item.get("id")
        if isinstance(supplied_id, str) and ID_RE.fullmatch(supplied_id) and supplied_id not in used:
            step_id = supplied_id
            used.add(step_id)
        else:
            step_id = slug_step(name, index, used)
        step_status = status_map.get(item.get("status"), item.get("status", "pending"))
        if step_status not in STEP_STATUSES:
            step_status = "blocked"
        step_known = {"id", "name", "status", "note", "started_at", "completed_at", "extensions"}
        extensions = dict(item.get("extensions", {})) if isinstance(item.get("extensions"), dict) else {}
        extensions.update({key: value for key, value in item.items() if key not in step_known})
        started_at = item.get("started_at") if parse_time(item.get("started_at")) else None
        completed_at = item.get("completed_at") if parse_time(item.get("completed_at")) else None
        if step_status in {"running", "blocked", "done", "failed"} and started_at is None:
            started_at = created
        if step_status in {"done", "failed", "skipped", "canceled"} and completed_at is None:
            completed_at = updated
        if started_at is not None and not parse_time(created) <= parse_time(started_at) <= parse_time(updated):
            started_at = created
        if completed_at is not None and not parse_time(created) <= parse_time(completed_at) <= parse_time(updated):
            completed_at = updated
        if started_at is not None and completed_at is not None and parse_time(started_at) > parse_time(completed_at):
            started_at = created
        if step_status in {"pending"}:
            started_at = completed_at = None
        elif step_status in {"running", "blocked"}:
            completed_at = None
        steps.append({
            "id": step_id, "name": name, "status": step_status, "note": str(item.get("note", "")),
            "started_at": started_at, "completed_at": completed_at, "extensions": extensions,
        })

    source_artifacts = old.get("artifacts", [])
    if not isinstance(source_artifacts, list):
        source_artifacts = []
        changes.append("replaced invalid artifacts")
    artifacts: list[dict[str, Any]] = []
    prefix = f".pi-tasks/{task_id}/"
    for item in source_artifacts:
        if isinstance(item, str):
            item = {"path": item}
            changes.append("converted artifact string to object")
        if not isinstance(item, dict):
            continue
        raw = str(item.get("path", "")).replace("\\", "/")
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
        if not raw.startswith("artifacts/") and "/artifacts/" in raw:
            raw = "artifacts/" + raw.split("/artifacts/", 1)[1]
        size: int | None = None
        digest: str | None = None
        try:
            normalized, path = safe_artifact_path(directory, raw)
            raw = normalized
            if path.is_file() and not path.is_symlink():
                size, digest = path.stat().st_size, file_digest(path)
        except GoalFlowTaskError:
            pass
        artifact_known = {"path", "kind", "description", "registered_at", "size_bytes", "sha256", "extensions"}
        extensions = dict(item.get("extensions", {})) if isinstance(item.get("extensions"), dict) else {}
        extensions.update({key: value for key, value in item.items() if key not in artifact_known})
        kind = item.get("kind", "evidence")
        legacy_size = item.get("size_bytes")
        if isinstance(legacy_size, bool) or not isinstance(legacy_size, int) or legacy_size < 0:
            legacy_size = None
        legacy_digest = item.get("sha256")
        if not isinstance(legacy_digest, str) or re.fullmatch(r"[0-9a-f]{64}", legacy_digest) is None:
            legacy_digest = None
        artifacts.append({
            "path": raw, "kind": kind if kind in ARTIFACT_KINDS else "other",
            "description": str(item.get("description", "migrated legacy artifact")),
            "registered_at": item.get("registered_at") if parse_time(item.get("registered_at")) and parse_time(created) <= parse_time(item.get("registered_at")) <= parse_time(updated) else updated,
            "size_bytes": size if size is not None else legacy_size,
            "sha256": digest if digest is not None else legacy_digest,
            "extensions": extensions,
        })

    raw_error = old.get("error")
    if status == "failed" and isinstance(raw_error, str) and raw_error.strip():
        error = {"code": "legacy_error", "message": raw_error, "at": updated}
    elif status == "failed" and isinstance(raw_error, dict) and raw_error:
        code = str(raw_error.get("code", "legacy_error"))
        message = str(raw_error.get("message", raw_error))
        error = {
            "code": code if code.strip() else "legacy_error",
            "message": message if message.strip() else "legacy task failed",
            "at": legacy_time(raw_error.get("at"), updated),
        }
    elif status == "failed":
        error = {"code": "legacy_failure", "message": "legacy state reported failure", "at": updated}
    else:
        error = None
    blocker = None
    if status == "blocked":
        raw_blocker = old.get("blocker")
        reason = raw_blocker.get("reason") if isinstance(raw_blocker, dict) else old.get("blocked_reason")
        next_action = raw_blocker.get("next_action") if isinstance(raw_blocker, dict) else old.get("next_action")
        reason_text = str(reason) if reason is not None and str(reason).strip() else "migration requires review"
        action_text = str(next_action) if next_action is not None and str(next_action).strip() else "inspect migrated state"
        blocker = {"reason": reason_text, "next_action": action_text, "since": updated}
    known = REQUIRED_STATE_KEYS | OPTIONAL_STATE_KEYS | {"blocked_reason", "next_action"}
    extensions = dict(old.get("extensions", {})) if isinstance(old.get("extensions"), dict) else {}
    extensions.update({key: value for key, value in old.items() if key not in known})
    if source_task_id != task_id:
        migration_source = extensions.get("migration_source")
        if not isinstance(migration_source, dict):
            migration_source = {"legacy_value": migration_source}
            extensions["migration_source"] = migration_source
        migration_source["task_id"] = source_task_id
    if status != "failed" and raw_error not in (None, "", {}):
        extensions.setdefault("legacy_error", raw_error)
    summary = str(old.get("summary", ""))
    if status == "done" and not summary.strip():
        summary = "Legacy state reported completion; migration did not independently revalidate it."
        changes.append("added qualified summary for completed legacy task")
    if status == "done":
        for step in steps:
            if step["status"] not in DONE_STEP_STATUSES:
                step["extensions"].setdefault("migration_source_status", step["status"])
                step["status"] = "skipped"
                step["started_at"] = None
                step["completed_at"] = updated
        changes.append("closed legacy steps for done-task contract")
    title = str(old.get("title") or task_id)
    if not title.strip():
        title = task_id
    migrated = {
        "schema_version": SCHEMA_VERSION, "task_id": task_id, "title": title,
        "status": status, "created_at": created, "updated_at": updated, "heartbeat_at": heartbeat,
        "workspace": workspace, "goalflow": old.get("goalflow") if isinstance(old.get("goalflow"), dict) else None,
        "steps": steps, "artifacts": artifacts, "summary": summary,
        "blocker": blocker, "error": error, "extensions": extensions,
    }
    if old.get("schema_version") != SCHEMA_VERSION:
        changes.append(f"set schema_version to {SCHEMA_VERSION}")
    if old != migrated and not changes:
        changes.append("normalized schema fields")
    return migrated, changes


def durable_backup(source: Path, destination: Path, *, directory_fd: int | None = None) -> None:
    """Copy a backup and make its contents durable before state replacement."""
    owned_directory = False
    if directory_fd is None:
        if source.parent != destination.parent:
            raise GoalFlowTaskError("backup source and destination must share a directory")
        directory_fd = open_secure_directory(source.parent)
        owned_directory = True
    source_fd: int | None = None
    destination_fd: int | None = None
    try:
        source_fd = os.open(source.name, _secure_file_flags(), dir_fd=directory_fd)
        observed = os.fstat(source_fd)
        if not stat.S_ISREG(observed.st_mode) or bool(getattr(observed, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
            raise GoalFlowTaskError("backup source is not a regular non-reparse file")
        destination_fd = os.open(destination.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), observed.st_mode & 0o777, dir_fd=directory_fd)
        while True:
            chunk = os.read(source_fd, 1024 * 1024)
            if not chunk:
                break
            os.write(destination_fd, chunk)
        after = os.fstat(source_fd)
        if any(getattr(observed, field) != getattr(after, field) for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns")):
            raise GoalFlowTaskError("backup source changed while being copied")
        os.fsync(destination_fd)
        fsync_dir(destination.parent, directory_fd=directory_fd)
    except Exception:
        try:
            os.unlink(destination.name, dir_fd=directory_fd)
        except OSError:
            pass
        raise
    finally:
        _close_descriptor(source_fd)
        _close_descriptor(destination_fd)
        if owned_directory:
            _close_descriptor(directory_fd)


def command_migrate(args: argparse.Namespace, root: Path, source: str) -> dict[str, Any]:
    directories = [task_dir(root, item) for item in args.task_id] if args.task_id else all_task_dirs(root)
    results = []
    backup_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    for directory in directories:
        state_path = safe_state_path(directory, required=False)
        try:
            with SecureTaskDirectory(directory) as secured:
                old_bytes = _secure_read_file(secured.fd, "state.json", max_bytes=MAX_STATE_JSON_BYTES, label="state.json")
        except GoalFlowTaskError as exc:
            if "cannot securely read state.json" in str(exc):
                results.append({"task_dir": directory.name, "status": "skipped", "reason": "missing state.json"})
                continue
            raise
        old = parse_json_object(old_bytes, state_path)
        if not state_issues(old, directory):
            results.append({"task_dir": directory.name, "status": "unchanged", "changes": []})
            continue
        migrated, changes = migrate_state(old, directory, root)
        issues = state_issues(migrated, directory)
        if issues:
            results.append({"task_dir": directory.name, "status": "invalid_preview", "changes": changes, "issues": issues})
            continue
        if old == migrated:
            results.append({"task_dir": directory.name, "status": "unchanged", "changes": []})
            continue
        if not args.apply:
            results.append({"task_dir": directory.name, "status": "dry_run", "changes": changes})
            continue
        with SecureTaskDirectory(directory) as secured:
            with TaskLock(directory, directory_fd=secured.fd):
                current_bytes = _secure_read_file(secured.fd, "state.json", max_bytes=MAX_STATE_JSON_BYTES, label="state.json")
                if current_bytes != old_bytes:
                    raise GoalFlowTaskError(f"state bytes changed during migration: {directory.name}")
                backup = directory / f"state.json.bak-{backup_stamp}"
                try:
                    exists = os.open(backup.name, _secure_file_flags(), dir_fd=secured.fd)
                except FileNotFoundError:
                    exists = None
                if exists is not None:
                    _close_descriptor(exists)
                    backup = directory / f"state.json.bak-{backup_stamp}-{uuid.uuid4().hex[:8]}"
                durable_backup(directory / "state.json", backup, directory_fd=secured.fd)
                atomic_json(directory / "state.json", migrated, directory_fd=secured.fd)
        results.append({"task_dir": directory.name, "status": "migrated", "changes": changes, "backup": backup.name})
    return {
        "mode": "apply" if args.apply else "dry-run", "task_root": str(root),
        "task_root_source": source, "results": results,
    }


def add_task_parser(subparsers: Any) -> argparse.ArgumentParser:
    """Register the public `goalflow task` command tree on the main GoalFlow parser."""
    parser = subparsers.add_parser(
        "task", help="manage native recoverable task execution records",
        description="GoalFlow task records; task completion never implies Goal/Stage/Run acceptance",
    )
    parser.add_argument("--task-root", help="explicit task root (highest priority)")
    parser.add_argument("--workspace", help="workspace used for root discovery and task metadata")
    parser.add_argument("--host", choices=["auto", "pi", "codex"], default="auto", help="host root strategy")
    sub = parser.add_subparsers(dest="task_action", required=True)
    sub.add_parser("root", help="show the resolved GoalFlow task root")
    init = sub.add_parser("init", help="initialize one task state.json")
    init.add_argument("task_id"); init.add_argument("--title", required=True); init.add_argument("--step", action="append")
    init.add_argument("--goal-id"); init.add_argument("--stage-id"); init.add_argument("--run-id")
    heartbeat = sub.add_parser("heartbeat"); heartbeat.add_argument("task_id")
    update = sub.add_parser("update"); update.add_argument("task_id"); update.add_argument("--status", choices=sorted(TASK_STATUSES), required=True); update.add_argument("--summary"); update.add_argument("--reason"); update.add_argument("--next-action"); update.add_argument("--error-code")
    step = sub.add_parser("step"); step.add_argument("task_id"); step.add_argument("step_id"); step.add_argument("--status", choices=sorted(STEP_STATUSES), required=True); step.add_argument("--note")
    artifact = sub.add_parser("artifact"); artifact.add_argument("task_id"); artifact.add_argument("path"); artifact.add_argument("--kind", choices=sorted(ARTIFACT_KINDS), default="evidence"); artifact.add_argument("--description", default="")
    status = sub.add_parser("status"); status.add_argument("task_id", nargs="?"); status.add_argument("--stale-after", type=int, default=3600)
    doctor_parser = sub.add_parser("doctor"); doctor_parser.add_argument("--stale-after", type=int, default=3600)
    migrate = sub.add_parser("migrate", help="preview or apply legacy task-state normalization")
    migrate.add_argument("task_id", nargs="*"); migrate.add_argument("--apply", action="store_true", help="write after a durable backup; default is dry-run")
    return parser


def dispatch_task(
    args: argparse.Namespace, binding_validator: BindingValidator | None = None,
) -> tuple[dict[str, Any], int]:
    action = args.task_action
    if action == "migrate" and args.apply and (args.task_root is None or not args.task_root.strip()):
        raise GoalFlowTaskError("task migrate --apply requires an explicit --task-root")
    try:
        root, source = resolve_task_root(args.task_root, args.workspace, args.host)
    except (OSError, RecursionError, MemoryError) as exc:
        raise GoalFlowTaskError(f"task root resolution failed closed: {exc}") from exc
    if action == "root":
        return {"task_root": str(root), "source": source, "host": args.host}, 0
    if action == "init":
        return command_init(args, root, source), 0
    if action == "heartbeat":
        return command_heartbeat(args, root), 0
    if action == "update":
        return command_update(args, root), 0
    if action == "step":
        return command_step(args, root), 0
    if action == "artifact":
        return command_artifact(args, root), 0
    if action == "status":
        return command_status(args, root, binding_validator), 0
    if action == "doctor":
        report = doctor(root, args.stale_after, binding_validator)
        return report, 0 if report["ok"] else 1
    if action == "migrate":
        return command_migrate(args, root, source), 0
    raise GoalFlowTaskError("unsupported task command")
