#!/usr/bin/env python3
"""Recoverable subagent task-state hygiene (Python standard library only)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

VERSION = "0.1.0"
SCHEMA_VERSION = 2
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
TASK_STATUSES = {"pending", "running", "blocked", "done", "failed", "canceled", "abandoned"}
STEP_STATUSES = {"pending", "running", "blocked", "done", "failed", "skipped", "canceled"}
ARTIFACT_KINDS = {"evidence", "deliverable", "log", "report", "temporary", "other"}
TERMINAL_TASK_STATUSES = {"done", "failed", "canceled", "abandoned"}
TRANSITIONS = {
    "pending": {"running", "canceled", "abandoned"},
    "running": {"blocked", "done", "failed", "canceled", "abandoned"},
    "blocked": {"running", "failed", "canceled", "abandoned"},
    "failed": set(),
    "done": set(),
    "canceled": set(),
    "abandoned": set(),
}
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
REQUIRED_STATE_KEYS = {
    "schema_version", "task_id", "title", "status", "created_at", "updated_at",
    "heartbeat_at", "workspace", "steps", "artifacts", "summary", "blocker",
    "error", "extensions",
}
REQUIRED_STEP_KEYS = {
    "id", "name", "status", "note", "started_at", "completed_at", "extensions",
}
REQUIRED_ARTIFACT_KEYS = {
    "path", "kind", "description", "registered_at", "size_bytes", "sha256", "extensions",
}


class TaskFlowError(RuntimeError):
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


def canonical_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TaskFlowError(f"cannot read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise TaskFlowError(f"JSON root must be an object: {path}")
    return value


def fsync_dir(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        # Directory fsync is unavailable on some Windows filesystems.
        pass


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(canonical_bytes(value))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
        fsync_dir(path.parent)
    finally:
        temporary_path.unlink(missing_ok=True)


class TaskLock(AbstractContextManager["TaskLock"]):
    """Exclusive mkdir lock. It has no lease and is never stolen based on age."""

    def __init__(self, task_dir: Path, timeout: float = 2.0):
        self.path = task_dir / ".state.lock"
        self.timeout = timeout

    def __enter__(self) -> "TaskLock":
        deadline = time.monotonic() + self.timeout
        while True:
            if is_link_or_reparse(self.path):
                raise TaskFlowError(f"unsafe state lock link or reparse point: {self.path}")
            try:
                self.path.mkdir(parents=False)
                break
            except FileExistsError:
                if is_link_or_reparse(self.path):
                    raise TaskFlowError(f"unsafe state lock link or reparse point: {self.path}")
                if time.monotonic() >= deadline:
                    raise TaskFlowError(f"state lock is held; reconcile explicitly: {self.path}")
                time.sleep(0.05)
        owner = {"pid": os.getpid(), "created_at": now_iso(), "nonce": uuid.uuid4().hex}
        try:
            atomic_json(self.path / "owner.json", owner)
        except Exception:
            (self.path / "owner.json").unlink(missing_ok=True)
            try:
                self.path.rmdir()
            except OSError:
                pass
            raise
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        (self.path / "owner.json").unlink(missing_ok=True)
        try:
            self.path.rmdir()
        except OSError:
            pass
        fsync_dir(self.path.parent)


def require_id(value: str, label: str = "id") -> str:
    if not ID_RE.fullmatch(value):
        raise TaskFlowError(f"invalid {label}: {value!r}")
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


def resolve_task_root(explicit: str | None, workspace: str | None = None) -> tuple[Path, str]:
    """Resolve by explicit flag, GOALFLOW_HOME/tasks, git root, then user home."""
    if explicit:
        return Path(explicit).expanduser().resolve(), "explicit"
    goalflow_home = os.environ.get("GOALFLOW_HOME")
    if goalflow_home:
        return (Path(goalflow_home).expanduser() / "tasks").resolve(), "GOALFLOW_HOME"
    start = Path(workspace or os.getcwd()).expanduser().resolve()
    git_root = find_git_root(start)
    if git_root is not None:
        return git_root / ".pi-tasks", "git-root"
    return Path.home().resolve() / ".pi-tasks", "user-home"


def is_link_or_reparse(path: Path) -> bool:
    """Detect symlinks and Windows reparse points without following them."""
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise TaskFlowError(f"cannot inspect filesystem entry {path}: {exc}") from exc
    if path.is_symlink():
        return True
    return bool(getattr(metadata, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def ensure_task_directory(root: Path, candidate: Path, *, allow_missing: bool = True) -> Path:
    """Enforce that a direct task directory is a normal directory below root."""
    canonical_root = root.resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise TaskFlowError(f"task directory is not below task root: {candidate}") from exc
    if candidate.parent != root:
        raise TaskFlowError(f"task directory must be a direct child of task root: {candidate}")
    if is_link_or_reparse(candidate):
        raise TaskFlowError(f"unsafe task directory link or reparse point: {candidate}")
    try:
        exists = candidate.exists()
        resolved = candidate.resolve()
    except OSError as exc:
        raise TaskFlowError(f"cannot resolve task directory {candidate}: {exc}") from exc
    try:
        resolved.relative_to(canonical_root)
    except ValueError as exc:
        raise TaskFlowError(f"task directory escapes task root: {candidate}") from exc
    if exists and not candidate.is_dir():
        raise TaskFlowError(f"task path is not a directory: {candidate}")
    if not exists and not allow_missing:
        raise TaskFlowError(f"task directory is missing: {candidate}")
    return candidate


def task_dir(root: Path, task_id: str, *, allow_missing: bool = True) -> Path:
    root = root.resolve()
    return ensure_task_directory(root, root / require_id(task_id, "task_id"), allow_missing=allow_missing)


def safe_state_path(task_directory: Path, *, required: bool = True) -> Path:
    path = task_directory / "state.json"
    if is_link_or_reparse(path):
        raise TaskFlowError(f"unsafe state.json link or reparse point: {path}")
    if path.exists() and not path.is_file():
        raise TaskFlowError(f"state.json is not a regular file: {path}")
    if required and not path.is_file():
        raise TaskFlowError(f"task state is missing: {path}")
    return path


def normalized_artifact_path(raw: str) -> tuple[str, PurePosixPath]:
    if "\\" in raw:
        raise TaskFlowError(f"artifact path must use forward slashes: {raw!r}")
    candidate = PurePosixPath(raw)
    if candidate.is_absolute() or not candidate.parts or any(part in {"", ".", ".."} for part in candidate.parts):
        raise TaskFlowError(f"artifact path must be normalized task-relative: {raw!r}")
    normalized = candidate.as_posix()
    if raw != normalized:
        raise TaskFlowError(f"artifact path must already be normalized: {raw!r}")
    if not normalized.startswith("artifacts/") or normalized == "artifacts/":
        raise TaskFlowError("artifact path must be below artifacts/")
    return normalized, candidate


def safe_artifact_path(task_directory: Path, raw: str) -> tuple[str, Path]:
    normalized, candidate = normalized_artifact_path(raw)
    target = task_directory.joinpath(*candidate.parts)
    current = task_directory
    for part in candidate.parts:
        current /= part
        if is_link_or_reparse(current):
            raise TaskFlowError(f"artifact path contains a link or reparse point: {raw!r}")
    try:
        target.resolve().relative_to(task_directory.resolve())
    except (OSError, ValueError) as exc:
        raise TaskFlowError(f"artifact path escapes task directory: {raw!r}") from exc
    return normalized, target


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def state_issues(state: dict[str, Any], directory: Path | None = None) -> list[str]:
    issues: list[str] = []
    missing = REQUIRED_STATE_KEYS - state.keys()
    extra = state.keys() - REQUIRED_STATE_KEYS
    if missing:
        issues.append(f"missing fields: {sorted(missing)}")
    if extra:
        issues.append(f"unknown fields: {sorted(extra)}")
    if state.get("schema_version") != SCHEMA_VERSION:
        issues.append(f"schema_version must be {SCHEMA_VERSION}")
    if not isinstance(state.get("task_id"), str) or not ID_RE.fullmatch(state.get("task_id", "")):
        issues.append("invalid task_id")
    if not isinstance(state.get("title"), str) or not state.get("title", "").strip():
        issues.append("title must be a non-empty string")
    if state.get("status") not in TASK_STATUSES:
        issues.append("invalid task status")
    for field in ("created_at", "updated_at", "heartbeat_at"):
        if parse_time(state.get(field)) is None:
            issues.append(f"invalid {field}")
    workspace = state.get("workspace")
    if not isinstance(workspace, dict) or set(workspace) != {"root", "task_root", "resolution"}:
        issues.append("workspace must contain exactly root, task_root, resolution")
    elif not all(isinstance(workspace.get(key), str) and workspace[key] for key in workspace):
        issues.append("workspace values must be non-empty strings")
    elif workspace["resolution"] not in {"explicit", "GOALFLOW_HOME", "git-root", "user-home", "migration"}:
        issues.append("workspace.resolution is invalid")
    steps = state.get("steps")
    if not isinstance(steps, list):
        issues.append("steps must be an array")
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
            if not isinstance(step.get("name"), str) or not step.get("name", "").strip():
                issues.append(f"{prefix}.name must be a non-empty string")
            if not isinstance(step.get("note"), str):
                issues.append(f"{prefix}.note must be a string")
            for field in ("started_at", "completed_at"):
                if step.get(field) is not None and parse_time(step.get(field)) is None:
                    issues.append(f"{prefix}.{field} is invalid")
            if not isinstance(step.get("extensions"), dict):
                issues.append(f"{prefix}.extensions must be an object")
    artifacts = state.get("artifacts")
    if not isinstance(artifacts, list):
        issues.append("artifacts must be an array")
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
                except TaskFlowError as exc:
                    issues.append(str(exc))
            if artifact.get("kind") not in ARTIFACT_KINDS:
                issues.append(f"{prefix}.kind is invalid")
            if not isinstance(artifact.get("description"), str):
                issues.append(f"{prefix}.description must be a string")
            if parse_time(artifact.get("registered_at")) is None:
                issues.append(f"{prefix}.registered_at is invalid")
            size = artifact.get("size_bytes")
            if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0):
                issues.append(f"{prefix}.size_bytes must be a non-negative integer or null")
            if artifact.get("sha256") is not None and not re.fullmatch(r"[0-9a-f]{64}", str(artifact.get("sha256"))):
                issues.append(f"{prefix}.sha256 is invalid")
            if not isinstance(artifact.get("extensions"), dict):
                issues.append(f"{prefix}.extensions must be an object")
    if not isinstance(state.get("summary"), str):
        issues.append("summary must be a string")
    elif state.get("status") == "done" and not state["summary"].strip():
        issues.append("done task requires a non-empty summary")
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
    if state.get("status") == "failed" and error is None:
        issues.append("failed task requires error")
    elif state.get("status") != "failed" and error is not None:
        issues.append("only failed task may contain error")
    if not isinstance(state.get("extensions"), dict):
        issues.append("extensions must be an object")
    return issues


def make_step(step_id: str, name: str) -> dict[str, Any]:
    if not isinstance(name, str) or not name.strip():
        raise TaskFlowError("step name must be non-empty")
    return {
        "id": require_id(step_id, "step id"), "name": name, "status": "pending", "note": "",
        "started_at": None, "completed_at": None, "extensions": {},
    }


def new_state(task_id: str, title: str, root: Path, source: str, workspace: Path, steps: list[str]) -> dict[str, Any]:
    timestamp = now_iso()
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
        raise TaskFlowError(f"cannot list task root {root}: {exc}") from exc
    for path in entries:
        if path.name.startswith("."):
            continue
        try:
            if is_link_or_reparse(path):
                unsafe.append((path, "link or reparse point"))
            elif path.is_dir():
                safe.append(ensure_task_directory(root, path, allow_missing=False))
        except TaskFlowError as exc:
            unsafe.append((path, str(exc)))
    return safe, unsafe


def all_task_dirs(root: Path) -> list[Path]:
    safe, unsafe = scan_task_dirs(root)
    if unsafe:
        details = "; ".join(f"{path.name}: {reason}" for path, reason in unsafe)
        raise TaskFlowError(f"unsafe task directory entries: {details}")
    return safe


def load_valid(task_directory: Path) -> dict[str, Any]:
    state = read_json(safe_state_path(task_directory))
    issues = state_issues(state, task_directory)
    if issues:
        raise TaskFlowError("state schema errors: " + "; ".join(issues))
    return state


def write_mutation(task_directory: Path, mutate: Any, operation: str) -> dict[str, Any]:
    safe_state_path(task_directory)
    with TaskLock(task_directory):
        state_path = safe_state_path(task_directory)
        state = load_valid(task_directory)
        if state["status"] in TERMINAL_TASK_STATUSES:
            raise TaskFlowError(f"cannot {operation} terminal task in status {state['status']}")
        mutate(state)
        state["updated_at"] = now_iso()
        issues = state_issues(state, task_directory)
        if issues:
            raise TaskFlowError("refusing invalid mutation: " + "; ".join(issues))
        atomic_json(state_path, state)
        return state


def command_init(args: argparse.Namespace, root: Path, source: str) -> dict[str, Any]:
    if not args.title.strip():
        raise TaskFlowError("title must be non-empty")
    directory = task_dir(root, args.task_id)
    if directory.exists() and any(directory.iterdir()):
        raise TaskFlowError(f"task directory is not empty: {directory}")
    directory.mkdir(parents=True, exist_ok=True)
    ensure_task_directory(root, directory, allow_missing=False)
    workspace = Path(args.workspace or os.getcwd()).expanduser().resolve()
    state = new_state(args.task_id, args.title, root, source, workspace, args.step or [])
    issues = state_issues(state, directory)
    if issues:
        raise TaskFlowError("refusing invalid initial state: " + "; ".join(issues))
    with TaskLock(directory):
        state_path = safe_state_path(directory, required=False)
        if state_path.exists():
            raise TaskFlowError(f"task already exists: {args.task_id}")
        artifacts_directory = directory / "artifacts"
        if is_link_or_reparse(artifacts_directory):
            raise TaskFlowError(f"unsafe artifacts link or reparse point: {artifacts_directory}")
        artifacts_directory.mkdir(exist_ok=True)
        atomic_json(state_path, state)
    return {"status": "initialized", "task_id": args.task_id, "state": str(directory / "state.json")}


def command_heartbeat(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    directory = task_dir(root, args.task_id)
    timestamp = now_iso()
    state = write_mutation(directory, lambda value: value.update({"heartbeat_at": timestamp}), "heartbeat")
    return {"task_id": args.task_id, "status": state["status"], "heartbeat_at": state["heartbeat_at"]}


def command_update(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    directory = task_dir(root, args.task_id)
    old_status: str | None = None

    def mutate(state: dict[str, Any]) -> None:
        nonlocal old_status
        old = state["status"]
        old_status = old
        new = args.status
        if new != old and new not in TRANSITIONS[old]:
            raise TaskFlowError(f"illegal task transition: {old} -> {new}")
        if new == "blocked":
            if not args.reason or not args.reason.strip() or not args.next_action or not args.next_action.strip():
                raise TaskFlowError("blocked status requires --reason and --next-action")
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
            raise TaskFlowError("done status requires a non-empty --summary or existing summary")
        state["status"] = new
        state["heartbeat_at"] = now_iso()

    state = write_mutation(directory, mutate, "update")
    return {"task_id": args.task_id, "old_status": old_status, "status": state["status"]}


def command_step(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    directory = task_dir(root, args.task_id)

    def mutate(state: dict[str, Any]) -> None:
        matches = [step for step in state["steps"] if step["id"] == args.step_id]
        if not matches:
            raise TaskFlowError(f"unknown step: {args.step_id}")
        step = matches[0]
        step["status"] = args.status
        if args.note is not None:
            step["note"] = args.note
        timestamp = now_iso()
        if args.status == "running" and step["started_at"] is None:
            step["started_at"] = timestamp
        if args.status in {"done", "failed", "skipped", "canceled"}:
            step["completed_at"] = timestamp
        elif args.status in {"pending", "running", "blocked"}:
            step["completed_at"] = None
        state["heartbeat_at"] = timestamp

    state = write_mutation(directory, mutate, "update a step on")
    step = next(item for item in state["steps"] if item["id"] == args.step_id)
    return {"task_id": args.task_id, "step_id": args.step_id, "status": step["status"]}


def command_artifact(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    directory = task_dir(root, args.task_id)
    normalized, path = safe_artifact_path(directory, args.path)

    def mutate(state: dict[str, Any]) -> None:
        safe_artifact_path(directory, args.path)
        if not path.is_file() or is_link_or_reparse(path):
            raise TaskFlowError(f"artifact must be an existing regular non-link file: {normalized}")
        if any(item["path"] == normalized for item in state["artifacts"]):
            raise TaskFlowError(f"artifact already registered: {normalized}")
        state["artifacts"].append({
            "path": normalized,
            "kind": args.kind,
            "description": args.description,
            "registered_at": now_iso(),
            "size_bytes": path.stat().st_size,
            "sha256": file_digest(path),
            "extensions": {},
        })
        state["heartbeat_at"] = now_iso()

    write_mutation(directory, mutate, "register an artifact on")
    return {"task_id": args.task_id, "path": normalized, "status": "registered"}


def task_status_record(directory: Path, stale_after: int) -> dict[str, Any]:
    state = read_json(safe_state_path(directory))
    issues = state_issues(state, directory)
    heartbeat = parse_time(state.get("heartbeat_at"))
    stale = bool(state.get("status") == "running" and heartbeat and (datetime.now(UTC) - heartbeat).total_seconds() > stale_after)
    return {
        "directory": directory.name, "task_id": state.get("task_id"), "title": state.get("title"),
        "status": state.get("status"), "heartbeat_at": state.get("heartbeat_at"), "stale": stale,
        "schema_valid": not issues, "schema_issues": issues,
    }


def command_status(args: argparse.Namespace, root: Path) -> dict[str, Any]:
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
            records.append(task_status_record(directory, args.stale_after))
        except TaskFlowError as exc:
            records.append({"directory": directory.name, "status": "invalid_state", "schema_valid": False, "error": str(exc)})
    return {"task_root": str(root), "tasks": records}


def scan_artifact_files(directory: Path) -> tuple[list[Path], list[tuple[Path, str]]]:
    artifacts = directory / "artifacts"
    if is_link_or_reparse(artifacts):
        return [], [(artifacts, "artifacts entry is not a normal directory")]
    if not artifacts.exists():
        return [], []
    if not artifacts.is_dir():
        return [], [(artifacts, "artifacts entry is not a normal directory")]
    files: list[Path] = []
    unsafe: list[tuple[Path, str]] = []
    pending = [artifacts]
    while pending:
        parent = pending.pop()
        try:
            entries = list(parent.iterdir())
        except OSError as exc:
            unsafe.append((parent, f"cannot list artifact directory: {exc}"))
            continue
        for path in entries:
            try:
                if is_link_or_reparse(path):
                    unsafe.append((path, "artifact link or reparse point"))
                elif path.is_dir():
                    pending.append(path)
                elif path.is_file():
                    files.append(path)
            except OSError as exc:
                unsafe.append((path, f"cannot inspect artifact entry: {exc}"))
    return sorted(files), unsafe


def doctor(root: Path, stale_after: int) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    identities: dict[str, list[str]] = {}
    checked = 0
    directories, unsafe_directories = scan_task_dirs(root)
    for path, reason in unsafe_directories:
        findings.append({"code": "unsafe_task_directory", "task_dir": path.name, "detail": reason})
    for directory in directories:
        try:
            state_path = safe_state_path(directory, required=False)
        except TaskFlowError as exc:
            findings.append({"code": "unsafe_state_path", "task_dir": directory.name, "detail": str(exc)})
            continue
        if not state_path.is_file():
            findings.append({"code": "missing_state", "task_dir": directory.name, "detail": "task directory has no state.json"})
            continue
        checked += 1
        try:
            state = read_json(state_path)
        except TaskFlowError as exc:
            findings.append({"code": "invalid_json", "task_dir": directory.name, "detail": str(exc)})
            continue
        identity = state.get("task_id")
        if isinstance(identity, str):
            identities.setdefault(identity, []).append(directory.name)
            if identity != directory.name:
                findings.append({"code": "task_id_directory_mismatch", "task_dir": directory.name, "detail": identity})
        for issue in state_issues(state, directory):
            findings.append({"code": "schema", "task_dir": directory.name, "detail": issue})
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
                except TaskFlowError:
                    continue
                registered.add(normalized)
                if not artifact_path.is_file():
                    findings.append({"code": "missing_artifact", "task_dir": directory.name, "detail": normalized})
                elif item.get("size_bytes") != artifact_path.stat().st_size or item.get("sha256") != file_digest(artifact_path):
                    findings.append({"code": "artifact_drift", "task_dir": directory.name, "detail": normalized})
        artifact_files, unsafe_artifacts = scan_artifact_files(directory)
        for path, reason in unsafe_artifacts:
            findings.append({
                "code": "unsafe_artifact_path", "task_dir": directory.name,
                "detail": f"{path.relative_to(directory).as_posix()}: {reason}",
            })
        for path in artifact_files:
            relative = path.relative_to(directory).as_posix()
            if relative not in registered:
                findings.append({"code": "orphan_artifact", "task_dir": directory.name, "detail": relative})
    for identity, directories in sorted(identities.items()):
        if len(directories) > 1:
            findings.append({"code": "duplicate_task_id", "task_id": identity, "detail": directories})
    return {"task_root": str(root), "tasks_checked": checked, "ok": not findings, "findings": findings}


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
    task_id = old.get("task_id", directory.name)
    if not isinstance(task_id, str) or not ID_RE.fullmatch(task_id):
        task_id = directory.name
        changes.append("repaired task_id from directory")
    status_map = {"completed": "done", "cancelled": "canceled", "active": "running"}
    status = status_map.get(old.get("status"), old.get("status", "running"))
    if status not in TASK_STATUSES:
        status = "blocked"
        changes.append("mapped unknown status to blocked")
    created = legacy_time(old.get("created_at"), fallback)
    updated = legacy_time(old.get("updated_at"), created)
    heartbeat = legacy_time(old.get("heartbeat_at"), updated)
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
        steps.append({
            "id": step_id, "name": name, "status": step_status, "note": str(item.get("note", "")),
            "started_at": item.get("started_at") if parse_time(item.get("started_at")) else None,
            "completed_at": item.get("completed_at") if parse_time(item.get("completed_at")) else None,
            "extensions": extensions,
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
        except TaskFlowError:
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
            "registered_at": legacy_time(item.get("registered_at"), updated),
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
    known = REQUIRED_STATE_KEYS | {"blocked_reason", "next_action"}
    extensions = dict(old.get("extensions", {})) if isinstance(old.get("extensions"), dict) else {}
    extensions.update({key: value for key, value in old.items() if key not in known})
    if status != "failed" and raw_error not in (None, "", {}):
        extensions.setdefault("legacy_error", raw_error)
    summary = str(old.get("summary", ""))
    if status == "done" and not summary.strip():
        summary = "Legacy state reported completion; migration did not independently revalidate it."
        changes.append("added qualified summary for completed legacy task")
    title = str(old.get("title") or task_id)
    if not title.strip():
        title = task_id
    migrated = {
        "schema_version": SCHEMA_VERSION, "task_id": task_id, "title": title,
        "status": status, "created_at": created, "updated_at": updated, "heartbeat_at": heartbeat,
        "workspace": workspace, "steps": steps, "artifacts": artifacts,
        "summary": summary, "blocker": blocker, "error": error, "extensions": extensions,
    }
    if old.get("schema_version") != SCHEMA_VERSION:
        changes.append(f"set schema_version to {SCHEMA_VERSION}")
    if old != migrated and not changes:
        changes.append("normalized schema fields")
    return migrated, changes


def durable_backup(source: Path, destination: Path) -> None:
    """Copy a backup and make its contents durable before state replacement."""
    try:
        with source.open("rb") as source_handle, destination.open("xb") as backup_handle:
            shutil.copyfileobj(source_handle, backup_handle)
            backup_handle.flush()
            os.fsync(backup_handle.fileno())
        shutil.copystat(source, destination)
        fsync_dir(destination.parent)
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def command_migrate(args: argparse.Namespace, root: Path, source: str) -> dict[str, Any]:
    directories = [task_dir(root, item) for item in args.task_id] if args.task_id else all_task_dirs(root)
    results = []
    backup_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    for directory in directories:
        state_path = safe_state_path(directory, required=False)
        if not state_path.is_file():
            results.append({"task_dir": directory.name, "status": "skipped", "reason": "missing state.json"})
            continue
        old = read_json(state_path)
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
        with TaskLock(directory):
            state_path = safe_state_path(directory)
            current = read_json(state_path)
            if current != old:
                raise TaskFlowError(f"state changed during migration: {directory.name}")
            backup = directory / f"state.json.bak-{backup_stamp}"
            if backup.exists():
                backup = directory / f"state.json.bak-{backup_stamp}-{uuid.uuid4().hex[:8]}"
            durable_backup(state_path, backup)
            atomic_json(state_path, migrated)
        results.append({"task_dir": directory.name, "status": "migrated", "changes": changes, "backup": backup.name})
    return {
        "mode": "apply" if args.apply else "dry-run", "task_root": str(root),
        "task_root_source": source, "results": results,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="GoalFlow subagent task-state hygiene", allow_abbrev=False)
    parser.add_argument("--task-root", help="explicit task root (highest priority)")
    parser.add_argument("--workspace", help="workspace used for git-root discovery and init metadata")
    parser.add_argument("--version", action="version", version=f"TaskFlow {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("root", help="show resolved task root")
    init = sub.add_parser("init"); init.add_argument("task_id"); init.add_argument("--title", required=True); init.add_argument("--step", action="append")
    heartbeat = sub.add_parser("heartbeat"); heartbeat.add_argument("task_id")
    update = sub.add_parser("update"); update.add_argument("task_id"); update.add_argument("--status", choices=sorted(TASK_STATUSES), required=True); update.add_argument("--summary"); update.add_argument("--reason"); update.add_argument("--next-action"); update.add_argument("--error-code")
    step = sub.add_parser("step"); step.add_argument("task_id"); step.add_argument("step_id"); step.add_argument("--status", choices=sorted(STEP_STATUSES), required=True); step.add_argument("--note")
    artifact = sub.add_parser("artifact"); artifact.add_argument("task_id"); artifact.add_argument("path"); artifact.add_argument("--kind", choices=sorted(ARTIFACT_KINDS), default="evidence"); artifact.add_argument("--description", default="")
    status = sub.add_parser("status"); status.add_argument("task_id", nargs="?"); status.add_argument("--stale-after", type=int, default=3600)
    doctor_parser = sub.add_parser("doctor"); doctor_parser.add_argument("--stale-after", type=int, default=3600)
    migrate = sub.add_parser("migrate"); migrate.add_argument("task_id", nargs="*"); migrate.add_argument("--apply", action="store_true", help="write after creating a backup; default is dry-run")
    return parser


def dispatch(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if args.command == "migrate" and args.apply and (args.task_root is None or not args.task_root.strip()):
        raise TaskFlowError("migrate --apply requires an explicit --task-root")
    root, source = resolve_task_root(args.task_root, args.workspace)
    if args.command == "root":
        return {"task_root": str(root), "source": source}, 0
    if args.command == "init":
        return command_init(args, root, source), 0
    if args.command == "heartbeat":
        return command_heartbeat(args, root), 0
    if args.command == "update":
        return command_update(args, root), 0
    if args.command == "step":
        return command_step(args, root), 0
    if args.command == "artifact":
        return command_artifact(args, root), 0
    if args.command == "status":
        return command_status(args, root), 0
    if args.command == "doctor":
        report = doctor(root, args.stale_after)
        return report, 0 if report["ok"] else 1
    if args.command == "migrate":
        return command_migrate(args, root, source), 0
    raise TaskFlowError("unsupported command")


def main(argv: list[str] | None = None) -> int:
    try:
        result, code = dispatch(build_parser().parse_args(argv))
        sys.stdout.buffer.write(canonical_bytes(result))
        return code
    except TaskFlowError as exc:
        sys.stderr.write(f"taskflow: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
