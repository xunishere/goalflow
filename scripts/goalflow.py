#!/usr/bin/env python3
"""GoalFlow v1 deterministic Goal/Stage/Run runtime CLI (standard library only)."""

from __future__ import annotations

import argparse
import contextlib
import datetime as datetime_module
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import goalflow_tasks

VERSION = "0.4.0"
SCHEMA_VERSION = 1
ASSURANCE_GOAL_FORMAT_VERSION = 2
COMPATIBILITY_FORMAT_LABEL = "legacy-v1"
MAX_JSON_BYTES = 262_144
MAX_ROUTE_RESULT_BYTES = 4_096
MAX_ROUTE_CANDIDATES = 24
# Routing accepts exact integer arithmetic, but must not permit hostile direct-API
# bignums to make comparison and multiplication resource-unbounded.
MAX_ROUTE_INTEGER_BITS = 4_096
MAX_RESULT_BYTES = 16_384
MAX_RECOVERY_BYTES = 8_192
MAX_OUTPUT_PAGE_BYTES = 32_768
MAX_VIEW_ENTRIES = 256
MAX_SINGLE_SCOPED_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_SNAPSHOT_BYTES = 64 * 1024 * 1024
MAX_VALIDATION_EVIDENCE_BYTES = 32 * 1024 * 1024
MAX_VALIDATION_OUTPUT_BYTES = 1024 * 1024
MAX_VALIDATION_ARGS = 64
MAX_VALIDATION_ARG_BYTES = 4096
MAX_VALIDATION_SECONDS = 60
MAX_SAFE_PATH_LENGTH = 4096
MAX_TEXT_FIELD_LENGTH = 4096
MAX_RUN_TELEMETRY_BYTES = 4096
MAX_RECOVERY_OBJECTIVE_BYTES = 512
DEFAULT_RESULT_PROFILE = "control"
RESULT_PROJECTION_LIMITS = {
    "control": {
        "max_bytes": 2_048, "summary_chars": 640, "detail_chars": 320,
        "next_step_chars": 200, "text_chars": 1_200, "findings": 3,
        "artifacts": 5, "blockers": 2, "checks": 8,
    },
    "decision": {
        "max_bytes": 8_192, "summary_chars": 1_200, "detail_chars": 600,
        "next_step_chars": 500, "text_chars": 6_000, "findings": 12,
        "artifacts": 12, "blockers": 5, "checks": 30,
    },
    "evidence": {
        "max_bytes": MAX_RESULT_BYTES, "summary_chars": 1_200, "detail_chars": 600,
        "next_step_chars": 500, "text_chars": 12_000, "findings": 24,
        "artifacts": 20, "blockers": 8, "checks": 60,
    },
}
FORBIDDEN_PARENT_RESULT_MARKERS = (
    "data:", "blob:", "base64,", "```", "~~~", "<img", "<image", "<picture", "<svg", "![",
)
LONG_ENCODED_RESULT_TOKEN_RE = re.compile(
    r"(?:[A-Za-z0-9+/_-]{256,}|[A-Za-z0-9+/_-]{255,}=|[A-Za-z0-9+/_-]{254,}==)"
)
ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
WINDOWS_DEVICE_BASENAMES = ("CON", "PRN", "AUX", "NUL")


def ascii_case_insensitive_pattern(value: str) -> str:
    return "".join(f"[{character.lower()}{character.upper()}]" if character.isascii() and character.isalpha() else re.escape(character) for character in value)


WINDOWS_DEVICE_BASENAME_PATTERN = "(?:" + "|".join(
    [*(ascii_case_insensitive_pattern(name) for name in WINDOWS_DEVICE_BASENAMES), r"[Cc][Oo][Mm][0-9]+", r"[Ll][Pp][Tt][0-9]+"]
) + ")"
SAFE_PATH_PATTERN = (
    r"^(?!/)(?!.*\\)(?!.*//)(?!.*(?:^|/)(?:\.{1,2})(?:/|$))(?!.*:)"
    r"(?!.*[\u0000-\u001f])(?!.*[. ](?:/|$))"
    rf"(?!.*(?:^|/){WINDOWS_DEVICE_BASENAME_PATTERN}(?:\.[^/]*)?(?:/|$))(?!.*\/$).+$"
)
ID_RE = re.compile(ID_PATTERN)
ROUTE_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$"
)
SAFE_PATH_RE = re.compile(SAFE_PATH_PATTERN)
SECRET_PATH_PARTS = frozenset({".env", ".apikey", "credential", "credentials", "secret", "secrets", "token", "tokens"})
PRIVATE_KEY_BASENAMES = frozenset({"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "privatekey", "private-key", "private_key"})
PRIVATE_KEY_SUFFIXES = (".key", ".pem", ".p12", ".pfx")
GOAL_STATUSES = {"draft", "active", "blocked", "completed", "cancelled", "archived"}
STAGE_KINDS = {"review", "planning", "implementation", "validation", "completed"}
STAGE_STATUSES = {"pending", "active", "awaiting_validation", "succeeded", "blocked", "failed", "cancelled"}
RUN_STATUSES = {"prepared", "running", "awaiting_validation", "succeeded", "partial", "blocked", "failed", "cancelled", "stale"}
RESULT_STATUSES = {"succeeded", "needs_review", "partial", "blocked", "failed"}
VERDICTS = {"accept", "revise", "reject", "blocked"}
AGENT_PROFILES = {"Explorer", "Planner", "Executor", "Reviewer", "Validator"}
ASSESSMENT_VERDICTS = {"accept", "revise", "reject", "blocked"}
ASSESSMENT_KINDS = {"full", "targeted"}
FINDING_SEVERITIES = {"blocker", "major", "minor", "info"}
FINDING_STATUSES = {"open", "resolved", "accepted_risk"}
IDENTITY_ASSERTIONS = {"self_attested_unverified"}
VALIDATION_METHODS = {"tool_executed", "self_attested"}
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
INPUT_REFERENCE_RECORD_TYPE = "goalflow_input_reference"
INPUT_BINDING_RECORD_TYPE = "goalflow_input_binding"
RUN_TELEMETRY_RECORD_TYPE = "goalflow_run_telemetry"
TELEMETRY_ENVELOPE_KEY = "goalflow_run_telemetry"
TELEMETRY_DECLARED_CONTEXT_KEY = "declared_context_exception"
TELEMETRY_PROVENANCE = {"measured", "declared", "unavailable"}
TELEMETRY_FORBIDDEN_KEYS = {
    "secret", "secrets", "prompt", "prompts", "reasoning", "transcript",
    "stdout", "stderr", "raw_log", "raw_logs", "full_diff", "full_diffs",
}
FORBIDDEN_VALIDATION_EXECUTABLES = {"sh", "bash", "dash", "zsh", "fish", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe"}
LEGACY_AUTHORITY_PATHS = ("plan/orchestration/state.json",)

MIGRATION_WRITE_CLASSES = (
    "checkpoint", "control_mutex", "repository_writer_lock", "routing",
    "referenced_run", "bounded_output",
)
MIGRATION_BARRIERS = (
    "before_h1", "after_h1_before_h2", "during_h2",
    "after_h2_before_tombstone", "after_tombstone_before_runtime", "after_runtime",
)
TRANSACTION_BARRIERS = (
    "before_mutex", "after_mutex", "after_candidate", "before_root_replace",
    "after_replace_before_fsync", "after_fsync",
)
EXECUTOR_BARRIERS = (
    "before_start", "first_write", "between_writes", "before_checkpoint",
    "before_release", "before_acceptance",
)


class GoalFlowError(RuntimeError):
    """A bounded fail-closed error safe to show to the caller."""


def canonical_bytes(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def bounded_view(value: dict[str, Any], *, label: str, maximum: int = MAX_RECOVERY_BYTES) -> dict[str, Any]:
    if len(canonical_bytes(value)) > maximum:
        raise GoalFlowError(f"{label} exceeds {maximum} bytes")
    return value


def bounded_text(value: Any, maximum_bytes: int) -> str:
    text = str(value)
    data = text.encode("utf-8")
    if len(data) <= maximum_bytes:
        return text
    return data[: maximum_bytes - 3].decode("utf-8", errors="ignore") + "..."


def _route_diagnostic_fragment(value: Any, maximum_bytes: int) -> str:
    """Return bounded printable ASCII for one untrusted route diagnostic fragment."""
    escaped = json.dumps(str(value), ensure_ascii=True)[1:-1]
    if len(escaped) <= maximum_bytes:
        return escaped
    return escaped[: maximum_bytes - 3] + "..."


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_reparse_stat(value: os.stat_result) -> bool:
    return bool(getattr(value, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def same_file_observation(before: os.stat_result, after: os.stat_result) -> bool:
    return all(getattr(before, name, None) == getattr(after, name, None) for name in ("st_dev", "st_ino", "st_size", "st_mtime_ns"))


def secure_path_components(root: Path, target: Path, *, allow_missing: bool = False, expect_directory: bool | None = None) -> Path:
    """Reject links/reparse points in every existing component and enforce a lexical/resolved root boundary."""
    root_real = root.resolve(strict=True)
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise GoalFlowError(f"runtime path is outside the project root: {target}") from exc
    cursor = root
    parts = relative.parts
    for index, part in enumerate(parts):
        cursor = cursor / part
        try:
            observed = os.lstat(cursor)
        except FileNotFoundError:
            if allow_missing:
                return target
            raise GoalFlowError(f"required runtime path is missing: {cursor}")
        except OSError as exc:
            raise GoalFlowError(f"unable to inspect runtime path {cursor}: {exc}") from exc
        if stat.S_ISLNK(observed.st_mode) or is_reparse_stat(observed):
            raise GoalFlowError(f"runtime symlink/junction/reparse path is forbidden: {cursor}")
        try:
            resolved = cursor.resolve(strict=True)
        except OSError as exc:
            raise GoalFlowError(f"unable to resolve runtime path {cursor}: {exc}") from exc
        if not path_is_relative_to(resolved, root_real):
            raise GoalFlowError(f"resolved runtime path escapes project root: {cursor}")
    if expect_directory is True and not stat.S_ISDIR(os.lstat(target).st_mode):
        raise GoalFlowError(f"runtime path must be a directory: {target}")
    if expect_directory is False and not stat.S_ISREG(os.lstat(target).st_mode):
        raise GoalFlowError(f"runtime path must be a regular file: {target}")
    return target


def recognized_legacy_authorities(root: Path) -> list[str]:
    """Return exact recognized legacy checkpoints, rejecting unsafe aliases even when broken."""
    recognized: list[str] = []
    for relative in LEGACY_AUTHORITY_PATHS:
        target = root / PurePosixPath(relative)
        try:
            os.lstat(target)
        except FileNotFoundError:
            secure_path_components(root, target, allow_missing=True)
            continue
        secure_path_components(root, target, expect_directory=False)
        recognized.append(relative)
    return recognized


def require_no_legacy_authority(root: Path) -> None:
    legacy = recognized_legacy_authorities(root)
    if legacy:
        raise GoalFlowError(
            f"recognized legacy authority exists at {legacy}; use an explicit bounded GoalFlow migration instead of init"
        )


def secure_bound_file_digest(root: Path, raw: str) -> str:
    """Hash one bound regular file through no-follow directory/file handles where supported."""
    relative = safe_relative(raw)
    root_real = root.resolve(strict=True)
    parts = PurePosixPath(relative).parts
    directory_descriptors: list[int] = []
    descriptor: int | None = None
    try:
        directory_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        file_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        if os.open not in getattr(os, "supports_dir_fd", set()):
            raise GoalFlowError("platform lacks secure dir_fd path traversal for authority binding verification")
        current = os.open(root_real, directory_flags)
        directory_descriptors.append(current)
        for part in parts[:-1]:
            current = os.open(part, directory_flags, dir_fd=current)
            observed = os.fstat(current)
            if not stat.S_ISDIR(observed.st_mode) or is_reparse_stat(observed):
                raise GoalFlowError(f"bound path ancestor is not a regular directory: {raw}")
            directory_descriptors.append(current)
        descriptor = os.open(parts[-1], file_flags, dir_fd=current)
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or is_reparse_stat(before):
            raise GoalFlowError(f"bound path is not a regular non-reparse file: {raw}")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            digest.update(chunk)
        after = os.fstat(descriptor)
        if total != before.st_size or not same_file_observation(before, after):
            raise GoalFlowError(f"bound file changed while being observed: {raw}")
        return digest.hexdigest()
    except GoalFlowError:
        raise
    except OSError as exc:
        raise GoalFlowError(f"unable to securely hash bound path {raw}: {exc}") from exc
    finally:
        if descriptor is not None:
            with contextlib.suppress(OSError):
                os.close(descriptor)
        for directory_descriptor in reversed(directory_descriptors):
            with contextlib.suppress(OSError):
                os.close(directory_descriptor)


def secure_file_observation(root: Path, raw: str, *, max_bytes: int = MAX_SINGLE_SCOPED_FILE_BYTES) -> dict[str, Any]:
    """Hash a contained regular file through one handle and fail closed on aliases/reparse/TOCTOU signals."""
    relative = enforce_scoped_path_policy(raw)
    root_observed = os.lstat(root)
    if stat.S_ISLNK(root_observed.st_mode) or is_reparse_stat(root_observed) or not stat.S_ISDIR(root_observed.st_mode):
        raise GoalFlowError(f"observation root must be a non-reparse directory: {root}")
    root_real = root.resolve(strict=True)
    cursor = root_real
    for part in PurePosixPath(relative).parts:
        cursor = cursor / part
        try:
            observed = os.lstat(cursor)
        except OSError as exc:
            raise GoalFlowError(f"required file is missing or unreadable: {relative}: {exc}") from exc
        if stat.S_ISLNK(observed.st_mode) or is_reparse_stat(observed):
            raise GoalFlowError(f"symlink/reparse paths are forbidden: {relative}")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(cursor, flags)
    except OSError as exc:
        raise GoalFlowError(f"unable to securely open {relative}: {exc}") from exc
    digest = hashlib.sha256()
    total = 0
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or is_reparse_stat(before):
            raise GoalFlowError(f"scoped path is not a regular non-reparse file: {relative}")
        if before.st_size > max_bytes:
            raise GoalFlowError(f"scoped file exceeds {max_bytes} bytes: {relative}")
        while True:
            chunk = os.read(descriptor, min(1024 * 1024, max_bytes + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise GoalFlowError(f"scoped file exceeds {max_bytes} bytes: {relative}")
            digest.update(chunk)
        after = os.fstat(descriptor)
        if total != before.st_size or not same_file_observation(before, after):
            raise GoalFlowError(f"file changed while being observed: {relative}")
    finally:
        os.close(descriptor)
    return {"path": relative, "sha256": digest.hexdigest(), "bytes": total}


def secure_migration_read(root: Path, raw: str, *, max_bytes: int = MAX_SINGLE_SCOPED_FILE_BYTES) -> tuple[dict[str, Any], bytes]:
    """Read one migration source through no-follow dir/file descriptors and bind file identity."""
    relative = enforce_scoped_path_policy(raw)
    root_real = root.resolve(strict=True)
    root_stat = os.lstat(root)
    if stat.S_ISLNK(root_stat.st_mode) or is_reparse_stat(root_stat) or not stat.S_ISDIR(root_stat.st_mode):
        raise GoalFlowError(f"migration root must be a non-reparse directory: {root}")
    parts = PurePosixPath(relative).parts
    directory_descriptors: list[int] = []
    descriptor: int | None = None
    try:
        directory_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        file_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        if os.open not in getattr(os, "supports_dir_fd", set()) or os.listdir not in getattr(os, "supports_fd", set()):
            raise GoalFlowError("platform lacks secure descriptor traversal for migration")
        current = os.open(root_real, directory_flags)
        directory_descriptors.append(current)
        for index, part in enumerate(parts):
            aliases = [name for name in os.listdir(current) if name.casefold() == part.casefold()]
            if aliases != [part]:
                raise GoalFlowError(f"migration path is missing or has a case alias: {relative}")
            if index < len(parts) - 1:
                current = os.open(part, directory_flags, dir_fd=current)
                observed_directory = os.fstat(current)
                if not stat.S_ISDIR(observed_directory.st_mode) or is_reparse_stat(observed_directory):
                    raise GoalFlowError(f"migration path ancestor is not a regular directory: {relative}")
                directory_descriptors.append(current)
            else:
                descriptor = os.open(part, file_flags, dir_fd=current)
        if descriptor is None:
            raise GoalFlowError("migration source path is empty")
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or is_reparse_stat(before) or before.st_size > max_bytes:
            raise GoalFlowError(f"migration source is not regular or exceeds {max_bytes} bytes: {relative}")
        data = bytearray()
        while True:
            chunk = os.read(descriptor, min(1024 * 1024, max_bytes + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > max_bytes:
                raise GoalFlowError(f"migration source exceeds {max_bytes} bytes: {relative}")
        after = os.fstat(descriptor)
        if len(data) != before.st_size or not same_file_observation(before, after):
            raise GoalFlowError(f"migration source changed while being read: {relative}")
        payload = bytes(data)
        return ({
            "path": relative,
            "sha256": sha256_bytes(payload),
            "bytes": len(payload),
            "device": before.st_dev,
            "inode": before.st_ino,
            "mtime_ns": before.st_mtime_ns,
        }, payload)
    except GoalFlowError:
        raise
    except OSError as exc:
        raise GoalFlowError(f"unable to securely read migration source {relative}: {exc}") from exc
    finally:
        if descriptor is not None:
            with contextlib.suppress(OSError):
                os.close(descriptor)
        for directory_descriptor in reversed(directory_descriptors):
            with contextlib.suppress(OSError):
                os.close(directory_descriptor)


def secure_read_json(root: Path, raw: str, *, max_bytes: int = MAX_JSON_BYTES) -> tuple[dict[str, Any], str]:
    relative = safe_relative(raw)
    root_observed = os.lstat(root)
    if stat.S_ISLNK(root_observed.st_mode) or is_reparse_stat(root_observed) or not stat.S_ISDIR(root_observed.st_mode):
        raise GoalFlowError(f"JSON root must be a non-reparse directory: {root}")
    root_real = root.resolve(strict=True)
    cursor = root_real
    for part in PurePosixPath(relative).parts:
        cursor = cursor / part
        try:
            observed = os.lstat(cursor)
        except OSError as exc:
            raise GoalFlowError(f"required JSON object is missing or unreadable: {relative}: {exc}") from exc
        if stat.S_ISLNK(observed.st_mode) or is_reparse_stat(observed):
            raise GoalFlowError(f"symlink/reparse JSON path is forbidden: {relative}")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(cursor, flags)
    except OSError as exc:
        raise GoalFlowError(f"unable to securely open JSON object {relative}: {exc}") from exc
    data = bytearray()
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > max_bytes:
            raise GoalFlowError(f"JSON object is not regular or exceeds {max_bytes} bytes: {relative}")
        while True:
            chunk = os.read(descriptor, min(1024 * 1024, max_bytes + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > max_bytes:
                raise GoalFlowError(f"JSON object exceeds {max_bytes} bytes: {relative}")
        after = os.fstat(descriptor)
        if len(data) != before.st_size or not same_file_observation(before, after):
            raise GoalFlowError(f"JSON object changed while being read: {relative}")
    finally:
        os.close(descriptor)
    try:
        value = json.loads(bytes(data).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GoalFlowError(f"invalid JSON object {relative}: {exc}") from exc
    if not isinstance(value, dict):
        raise GoalFlowError(f"JSON object must be a mapping: {relative}")
    return value, sha256_bytes(bytes(data))


WINDOWS_UNSUPPORTED_DIR_OPEN_ERRNOS = {errno.EACCES}
WINDOWS_UNSUPPORTED_DIR_OPEN_WINERRORS = {5}
WINDOWS_UNSUPPORTED_DIR_FSYNC_ERRNOS = {errno.EINVAL, errno.EBADF}
WINDOWS_UNSUPPORTED_DIR_FSYNC_WINERRORS = {1, 6, 50, 87}


def is_unsupported_windows_dir_fsync_error(exc: OSError, *, opening: bool = False) -> bool:
    if os.name != "nt":
        return False
    errnos = WINDOWS_UNSUPPORTED_DIR_OPEN_ERRNOS if opening else WINDOWS_UNSUPPORTED_DIR_FSYNC_ERRNOS
    winerrors = WINDOWS_UNSUPPORTED_DIR_OPEN_WINERRORS if opening else WINDOWS_UNSUPPORTED_DIR_FSYNC_WINERRORS
    return exc.errno in errnos or getattr(exc, "winerror", None) in winerrors


def fsync_dir(path: Path) -> None:
    """Sync a directory; only explicit Windows unsupported-operation errors are best-effort."""
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError as exc:
        if is_unsupported_windows_dir_fsync_error(exc, opening=True):
            return
        raise
    try:
        try:
            os.fsync(descriptor)
        except OSError as exc:
            if not is_unsupported_windows_dir_fsync_error(exc):
                raise
    finally:
        os.close(descriptor)


def atomic_write(path: Path, data: bytes, *, refuse_existing: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if refuse_existing and path.exists():
        raise GoalFlowError(f"refusing existing path: {path}")
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if refuse_existing and path.exists():
            raise GoalFlowError(f"refusing existing path: {path}")
        os.replace(temp_path, path)
        fsync_dir(path.parent)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def atomic_json(path: Path, value: Any, *, refuse_existing: bool = False) -> None:
    atomic_write(path, canonical_bytes(value), refuse_existing=refuse_existing)


def read_json(path: Path, *, max_bytes: int = MAX_JSON_BYTES) -> dict[str, Any]:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise GoalFlowError(f"unable to stat {path}: {exc}") from exc
    if size > max_bytes:
        raise GoalFlowError(f"JSON record exceeds {max_bytes} bytes: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GoalFlowError(f"invalid JSON record {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise GoalFlowError(f"JSON record must be an object: {path}")
    return value


def _route_strict_json_object(data: bytes, *, label: str) -> dict[str, Any]:
    """Decode one untrusted route request without JSON extension values or duplicate keys."""
    def reject_constant(value: str) -> None:
        raise ValueError(f"non-finite JSON value is forbidden: {value}")

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        value = json.loads(data.decode("utf-8"), parse_constant=reject_constant,
                           object_pairs_hook=reject_duplicates)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise GoalFlowError(
            f"invalid route request {label}: {_route_diagnostic_fragment(exc, 512)}"
        ) from exc
    if not isinstance(value, dict):
        raise GoalFlowError(f"route request must be an object: {label}")
    return value


def _route_request_components(path: Path) -> tuple[list[str], str]:
    """Return a lexical, no-dot path rooted at / without resolving caller input."""
    try:
        raw = os.fspath(path)
    except TypeError as exc:
        raise GoalFlowError("route request path is invalid") from exc
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise GoalFlowError("route request path is invalid")
    label = _route_diagnostic_fragment(raw, 256)
    if raw.startswith("/"):
        parts = raw.split("/")[1:]
    else:
        # Anchor relative input to cwd lexically; do not silently collapse . or ...
        cwd = os.getcwd()
        if not cwd.startswith("/") or "\x00" in cwd:
            raise GoalFlowError("route request path is invalid")
        parts = cwd.split("/")[1:] + raw.split("/")
    if not parts or any(not part or part in {".", ".."} for part in parts):
        raise GoalFlowError("route request path is invalid")

    # Darwin exposes these first-level system aliases as root-owned symlinks.  Permit
    # only their exact OS-owned form, then traverse the physical target no-follow.
    if sys.platform == "darwin" and parts[0] in {"var", "tmp", "etc"}:
        alias = "/" + parts[0]
        target = {"var": "private/var", "tmp": "private/tmp", "etc": "private/etc"}[parts[0]]
        try:
            alias_stat = os.lstat(alias)
            target_stat = os.lstat("/" + target)
            if (not stat.S_ISLNK(alias_stat.st_mode) or is_reparse_stat(alias_stat)
                    or alias_stat.st_uid != 0 or os.readlink(alias) != target
                    or not stat.S_ISDIR(target_stat.st_mode) or is_reparse_stat(target_stat)
                    or target_stat.st_uid != alias_stat.st_uid):
                raise GoalFlowError("route request path uses an unsafe system alias")
        except GoalFlowError:
            raise
        except OSError as exc:
            raise GoalFlowError("route request path uses an unsafe system alias") from exc
        parts = target.split("/") + parts[1:]
    return parts, label


def read_route_request(path: Path) -> dict[str, Any]:
    """Read one bounded regular request via no-follow descriptors from root."""
    parts, label = _route_request_components(path)
    required_flags = ("O_DIRECTORY", "O_NOFOLLOW")
    if (os.open not in getattr(os, "supports_dir_fd", set())
            or any(not getattr(os, name, 0) for name in required_flags)):
        raise GoalFlowError("platform lacks secure route-request path traversal")
    directory_descriptors: list[int] = []
    descriptor: int | None = None
    directory_flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0)
                       | os.O_DIRECTORY | os.O_NOFOLLOW)
    leaf_flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | os.O_NOFOLLOW
                  | getattr(os, "O_NONBLOCK", 0))
    try:
        current = os.open("/", directory_flags)
        directory_descriptors.append(current)
        for part in parts[:-1]:
            current = os.open(part, directory_flags, dir_fd=current)
            observed = os.fstat(current)
            if not stat.S_ISDIR(observed.st_mode) or is_reparse_stat(observed):
                raise GoalFlowError("route request ancestor is not a regular directory")
            directory_descriptors.append(current)
        descriptor = os.open(parts[-1], leaf_flags, dir_fd=current)
    except GoalFlowError:
        for directory_descriptor in reversed(directory_descriptors):
            os.close(directory_descriptor)
        raise
    except OSError as exc:
        for directory_descriptor in reversed(directory_descriptors):
            os.close(directory_descriptor)
        raise GoalFlowError(f"unable to securely open route request {label}") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or is_reparse_stat(before) or before.st_size > MAX_JSON_BYTES:
            raise GoalFlowError(f"route request is not regular or exceeds {MAX_JSON_BYTES} bytes: {label}")
        data = bytearray()
        while True:
            chunk = os.read(descriptor, min(1024 * 1024, MAX_JSON_BYTES + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_JSON_BYTES:
                raise GoalFlowError(f"route request exceeds {MAX_JSON_BYTES} bytes: {label}")
        after = os.fstat(descriptor)
        if len(data) != before.st_size or not same_file_observation(before, after):
            raise GoalFlowError("route request changed while being read")
    except OSError as exc:
        raise GoalFlowError(f"unable to read route request {label}") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        for directory_descriptor in reversed(directory_descriptors):
            os.close(directory_descriptor)
    return _route_strict_json_object(bytes(data), label=label)


def _route_integer(value: Any, label: str, *, minimum: int = 0, maximum: int | None = None) -> int:
    if (isinstance(value, bool) or not isinstance(value, int)
            or value.bit_length() > MAX_ROUTE_INTEGER_BITS
            or value < minimum or (maximum is not None and value > maximum)):
        raise GoalFlowError(f"route {label} is invalid")
    return value


def _route_timestamp(value: Any, label: str) -> datetime_module.datetime:
    if not isinstance(value, str) or not value or len(value) > 64 or not ROUTE_TIMESTAMP_RE.fullmatch(value):
        raise GoalFlowError(f"route {label} is invalid")
    try:
        parsed = datetime_module.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError as exc:
        raise GoalFlowError(f"route {label} is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise GoalFlowError(f"route {label} must include a timezone")
    return parsed.astimezone(datetime_module.timezone.utc)


def _route_id(value: Any, label: str) -> str:
    """Validate route-only identifiers without reflecting untrusted input in errors."""
    if not isinstance(value, str) or len(value) > 128 or not ID_RE.fullmatch(value):
        raise GoalFlowError(f"route {label} is invalid")
    return value


def _route_member_list(value: Any, label: str, permitted: set[str]) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > len(permitted):
        raise GoalFlowError(f"route {label} is invalid")
    if any(not isinstance(item, str) or item not in permitted for item in value) or len(set(value)) != len(value):
        raise GoalFlowError(f"route {label} is invalid")
    return value


def route_capacity_aware(request: Any) -> dict[str, Any]:
    """Pure, deterministic capacity-aware routing proposal; never dispatches work."""
    top_keys = {"schema_version", "record_type", "request_id", "decision_time", "algorithm", "required", "candidates"}
    candidate_keys = {"id", "profiles", "result_profiles", "weight", "active", "pending", "max_concurrency", "enabled", "healthy", "circuit_open", "cooldown_until"}
    route_codex_request_keys = {
        "policy_version", "request_id", "decision_time", "current_task_id", "stage_id", "run_id",
        "active_agent_ids", "mode", "objective", "task_class", "features", "feature_evidence",
        "source_conflict", "authority", "source_precedence", "acceptance_checks", "context_manifest",
        "dependencies", "writer_lock", "fork", "required_capabilities", "host", "cooldowns",
    }
    route_codex_subject_keys = {
        "subject_run_id", "subject_executor_agent_id", "subject_execution_stopped",
        "subject_result_ref", "subject_result_sha256", "subject_writer_lock_reconciled",
    }
    route_codex_plan_keys = {
        "current_task_id", "policy_version", "reason", "risk_band", "route_plan",
        "run_id", "score", "stage_id", "status",
    }
    route_codex_nested_plan_keys = {
        "roles", "models", "efforts", "agent_ids", "subject_run_id",
        "subject_executor_agent_id", "subject_execution_stopped", "subject_result_ref",
        "subject_result_sha256", "subject_writer_lock_reconciled",
    }

    def is_route_codex_request(value: Any) -> bool:
        if not isinstance(value, dict) or frozenset(value) not in {
                frozenset(route_codex_request_keys),
                frozenset(route_codex_request_keys | route_codex_subject_keys)}:
            return False
        task_class = value.get("task_class")
        has_subject = set(value) == route_codex_request_keys | route_codex_subject_keys
        if (value.get("policy_version") != "1.3-design-terra-sol"
                or task_class not in {
                    "SCOUT", "RESEARCH", "PLAN", "IMPLEMENT", "REVIEW", "VERIFY",
                    "UI_OPERATE", "INCIDENT_TRIAGE",
                }
                or has_subject != (task_class in {"REVIEW", "VERIFY"})):
            return False
        if any(not isinstance(value.get(key), str) or not value[key]
               for key in ("request_id", "decision_time", "current_task_id", "stage_id", "run_id", "mode", "objective")):
            return False
        mapping_keys = {
            "features", "feature_evidence", "authority", "fork", "required_capabilities", "host",
        }
        list_keys = {
            "active_agent_ids", "source_precedence", "acceptance_checks", "context_manifest",
            "dependencies", "cooldowns",
        }
        if (not all(isinstance(value.get(key), dict) for key in mapping_keys)
                or not all(isinstance(value.get(key), list) for key in list_keys)
                or not isinstance(value.get("source_conflict"), bool)
                or (value.get("writer_lock") is not None
                    and not isinstance(value.get("writer_lock"), dict))):
            return False
        if not has_subject:
            return True
        subject_strings = (
            value.get("subject_run_id"), value.get("subject_executor_agent_id"),
            value.get("subject_result_ref"), value.get("subject_result_sha256"),
        )
        digest = value.get("subject_result_sha256")
        return (all(isinstance(item, str) and item for item in subject_strings)
                and isinstance(value.get("subject_execution_stopped"), bool)
                and isinstance(value.get("subject_writer_lock_reconciled"), bool)
                and len(digest) == 64
                and all(character in "0123456789abcdef" for character in digest))

    def is_route_codex_plan(value: Any) -> bool:
        if not isinstance(value, dict) or set(value) != route_codex_plan_keys:
            return False
        nested = value.get("route_plan")
        if (value.get("policy_version") != "1.3-design-terra-sol"
                or value.get("status") not in {
                    "READY", "BLOCK", "WAIT_OR_BLOCK", "UNAVAILABLE",
                    "BLOCK_AND_REPACKET", "ABSTAIN_TO_PARENT",
                }
                or not isinstance(value.get("reason"), str)
                or value.get("risk_band") not in {None, "LOW", "MODERATE", "HIGH"}
                or (value.get("score") is not None
                    and (isinstance(value.get("score"), bool) or not isinstance(value.get("score"), int)))
                or not isinstance(nested, dict) or set(nested) != route_codex_nested_plan_keys):
            return False
        if any(not isinstance(value.get(key), str) or not value[key]
               for key in ("current_task_id", "stage_id", "run_id")):
            return False
        role_names = {"terminal", "planner", "executor", "verifier"}
        role_maps = tuple(nested.get(key) for key in ("roles", "models", "efforts", "agent_ids"))
        if any(not isinstance(mapping, dict) or set(mapping) != role_names for mapping in role_maps):
            return False
        roles, models, efforts, agent_ids = role_maps
        for role in role_names:
            role_plan = roles[role]
            if role_plan is None:
                if any(mapping[role] is not None for mapping in (models, efforts, agent_ids)):
                    return False
                continue
            if (not isinstance(role_plan, dict) or set(role_plan) != {"profile_id", "capabilities"}
                    or not isinstance(role_plan.get("profile_id"), str) or not role_plan["profile_id"]
                    or not isinstance(role_plan.get("capabilities"), list)
                    or any(not isinstance(capability, str) or not capability
                           for capability in role_plan["capabilities"])
                    or any(not isinstance(mapping[role], str) or not mapping[role]
                           for mapping in (models, efforts, agent_ids))):
                return False
        subject_strings = (
            nested.get("subject_run_id"), nested.get("subject_executor_agent_id"),
            nested.get("subject_result_ref"), nested.get("subject_result_sha256"),
        )
        subject_bools = (
            nested.get("subject_execution_stopped"), nested.get("subject_writer_lock_reconciled"),
        )
        if all(item is None for item in subject_strings + subject_bools):
            return True
        digest = nested.get("subject_result_sha256")
        return (all(isinstance(item, str) and item for item in subject_strings)
                and all(isinstance(item, bool) for item in subject_bools)
                and len(digest) == 64
                and all(character in "0123456789abcdef" for character in digest))

    if is_route_codex_request(request) or is_route_codex_plan(request):
        raise GoalFlowError(
            "route request protocol mismatch: route-codex-subagents request/RoutePlan "
            "is not goalflow_route_request"
        )
    if not isinstance(request, dict) or set(request) != top_keys:
        raise GoalFlowError("route request schema is invalid")
    if _route_integer(request.get("schema_version"), "schema_version", minimum=1, maximum=1) != 1 or request.get("record_type") != "goalflow_route_request":
        raise GoalFlowError("route request schema is unsupported")
    request_id = _route_id(request.get("request_id"), "request_id")
    decision_time = _route_timestamp(request.get("decision_time"), "decision_time")
    algorithm = request.get("algorithm")
    if not isinstance(algorithm, dict) or set(algorithm) != {"name", "choice_count"} or algorithm.get("name") not in {"least_loaded", "power_of_two"}:
        raise GoalFlowError("route algorithm is invalid")
    choice_count = _route_integer(algorithm.get("choice_count"), "choice_count", minimum=1, maximum=MAX_ROUTE_CANDIDATES)
    required = request.get("required")
    if not isinstance(required, dict) or set(required) != {"profile", "result_profile"}:
        raise GoalFlowError("route required profile is invalid")
    profile, result_profile = required.get("profile"), required.get("result_profile")
    if not isinstance(profile, str) or profile not in AGENT_PROFILES or not isinstance(result_profile, str) or result_profile not in RESULT_PROJECTION_LIMITS:
        raise GoalFlowError("route required profile is invalid")
    candidates = request.get("candidates")
    if not isinstance(candidates, list) or not candidates or len(candidates) > MAX_ROUTE_CANDIDATES:
        raise GoalFlowError("route candidates are invalid")
    parsed: list[dict[str, Any]] = []
    identifiers: set[str] = set()
    for raw in candidates:
        if not isinstance(raw, dict) or set(raw) != candidate_keys:
            raise GoalFlowError("route candidate schema is invalid")
        candidate_id = _route_id(raw.get("id"), "candidate id")
        if candidate_id in identifiers:
            raise GoalFlowError("route candidate IDs must be unique")
        identifiers.add(candidate_id)
        profiles = _route_member_list(raw.get("profiles"), "candidate profiles", AGENT_PROFILES)
        result_profiles = _route_member_list(raw.get("result_profiles"), "candidate result_profiles", set(RESULT_PROJECTION_LIMITS))
        weight = _route_integer(raw.get("weight"), "candidate weight", minimum=1)
        active = _route_integer(raw.get("active"), "candidate active")
        pending = _route_integer(raw.get("pending"), "candidate pending")
        maximum = raw.get("max_concurrency")
        if maximum is not None:
            maximum = _route_integer(maximum, "candidate max_concurrency", minimum=1)
        for name in ("enabled", "healthy", "circuit_open"):
            if not isinstance(raw.get(name), bool):
                raise GoalFlowError(f"route candidate {name} is invalid")
        cooldown = raw.get("cooldown_until")
        cooldown_time = None if cooldown is None else _route_timestamp(cooldown, "candidate cooldown_until")
        parsed.append({"id": candidate_id, "profiles": profiles, "result_profiles": result_profiles,
                       "weight": weight, "active": active, "pending": pending, "max_concurrency": maximum,
                       "enabled": raw["enabled"], "healthy": raw["healthy"], "circuit_open": raw["circuit_open"],
                       "cooldown": cooldown_time})
    def tie(item: dict[str, Any]) -> tuple[str, str]:
        identity = item["id"]
        return hashlib.sha256(f"{request_id}:{identity}".encode("utf-8")).hexdigest(), identity
    eligible = [item for item in parsed if item["enabled"] and item["healthy"] and not item["circuit_open"]
                and profile in item["profiles"] and result_profile in item["result_profiles"]
                and (item["max_concurrency"] is None or item["active"] + item["pending"] < item["max_concurrency"])
                and (item["cooldown"] is None or item["cooldown"] <= decision_time)]
    eligible.sort(key=tie)
    considered = eligible if algorithm["name"] == "least_loaded" else eligible[:min(choice_count, len(eligible))]
    selected = None
    if considered:
        # Compare (active + pending + 1) / weight exactly, then the frozen tie key.
        selected = considered[0]
        for item in considered[1:]:
            left = (item["active"] + item["pending"] + 1) * selected["weight"]
            right = (selected["active"] + selected["pending"] + 1) * item["weight"]
            if left < right or (left == right and tie(item) < tie(selected)):
                selected = item
    result = {"schema_version": 1, "record_type": "goalflow_route_decision", "request_id": request_id,
              "decision_time": request["decision_time"], "algorithm": {"name": algorithm["name"], "choice_count": choice_count},
              "status": "proposed" if selected else "blocked", "reason": None if selected else "NO_ELIGIBLE_CAPACITY",
              "eligible_candidate_count": len(eligible), "considered_candidate_ids": [item["id"] for item in considered],
              "selected_candidate_id": selected["id"] if selected else None}
    if len(canonical_bytes(result)) > MAX_ROUTE_RESULT_BYTES:
        raise GoalFlowError(f"route result exceeds {MAX_ROUTE_RESULT_BYTES} bytes")
    return result


def require_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise GoalFlowError(f"invalid {label}: {value!r}")
    return value


def safe_path_schema() -> dict[str, Any]:
    """Generate the shared structural schema for persisted project-relative paths."""
    return {
        "type": "string", "minLength": 1, "maxLength": MAX_SAFE_PATH_LENGTH,
        "pattern": SAFE_PATH_PATTERN,
        "$comment": "Persisted paths use POSIX '/' only. Secret/private-key refusal is a separate CLI scoped-path policy.",
    }


def safe_relative(raw: str) -> str:
    """Validate an already-normalized persisted POSIX project-relative path; never rewrite it."""
    if not isinstance(raw, str) or len(raw) > MAX_SAFE_PATH_LENGTH or not SAFE_PATH_RE.fullmatch(raw):
        raise GoalFlowError(f"path must be a safe normalized POSIX project-relative string of at most {MAX_SAFE_PATH_LENGTH} characters: {raw!r}")
    return raw


def enforce_scoped_path_policy(raw: str) -> str:
    """Apply the security policy for paths whose file content may be scoped or published."""
    relative = safe_relative(raw)
    for part in PurePosixPath(relative).parts:
        folded = part.casefold()
        if folded in SECRET_PATH_PARTS or any(folded.startswith(name + ".") for name in SECRET_PATH_PARTS):
            raise GoalFlowError(f"secret-like path is forbidden by scoped-path policy: {raw!r}")
        compact = re.sub(r"[._ -]+", "", folded)
        stem = folded.split(".", 1)[0]
        if compact.startswith("privatekey") or stem in PRIVATE_KEY_BASENAMES or folded.endswith(PRIVATE_KEY_SUFFIXES):
            raise GoalFlowError(f"private-key-like path is forbidden by scoped-path policy: {raw!r}")
    return relative


def normalize_cli_relative(raw: str) -> str:
    """Normalize separator spelling only at a direct CLI-input boundary, then apply policy."""
    if not isinstance(raw, str):
        raise GoalFlowError(f"CLI path must be a string: {raw!r}")
    return enforce_scoped_path_policy(raw.replace("\\", "/"))


def require_unique_paths(paths: list[str], label: str) -> list[str]:
    normalized = [enforce_scoped_path_policy(item) for item in paths]
    folded = [item.casefold() for item in normalized]
    if len(folded) != len(set(folded)):
        raise GoalFlowError(f"{label} paths must be unique without case aliases")
    return normalized


def path_is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def contained_path(root: Path, raw: str, *, allow_missing: bool = True) -> Path:
    relative = enforce_scoped_path_policy(raw)
    root_real = root.resolve(strict=True)
    candidate = root / relative
    parent = candidate.parent.resolve(strict=True) if candidate.parent.exists() else candidate.parent.resolve()
    if not path_is_relative_to(parent, root_real):
        raise GoalFlowError(f"path escapes project root: {raw!r}")
    if candidate.exists() and not path_is_relative_to(candidate.resolve(), root_real):
        raise GoalFlowError(f"symlink path escapes project root: {raw!r}")
    if not allow_missing and not candidate.is_file():
        raise GoalFlowError(f"required file is missing: {raw!r}")
    return candidate


def project_identity(root: Path) -> str:
    return "sha256:" + sha256_bytes(str(root.resolve(strict=True)).encode("utf-8"))


def normalize_targets(targets: list[str]) -> list[str]:
    """Validate persisted target paths without separator rewriting."""
    return sorted(require_unique_paths(targets, "target"))


def normalize_cli_targets(targets: list[str]) -> list[str]:
    normalized = [normalize_cli_relative(item) for item in targets]
    folded = [item.casefold() for item in normalized]
    if len(folded) != len(set(folded)):
        raise GoalFlowError("CLI target paths must be unique without case aliases")
    return sorted(normalized)


def targets_digest(targets: list[str]) -> str:
    return sha256_bytes(canonical_bytes(normalize_targets(targets)))


def validate_input_binding(value: Any) -> None:
    required = {"schema_version", "record_type", "ref", "sha256", "reuse"}
    if not isinstance(value, dict) or set(value) != required:
        raise GoalFlowError("manifest input binding is malformed")
    if value.get("schema_version") != 1 or value.get("record_type") != INPUT_BINDING_RECORD_TYPE:
        raise GoalFlowError("unsupported manifest input binding schema")
    digest = value.get("sha256")
    if not isinstance(digest, str) or not HASH_RE.fullmatch(digest) or value.get("ref") != f"objects/sha256/{digest}.json":
        raise GoalFlowError("manifest input binding reference/digest mismatch")
    if value.get("reuse") not in {"created", "reused"}:
        raise GoalFlowError("manifest input binding provenance is invalid")


def validate_input_reference(value: Any) -> None:
    required = {"schema_version", "record_type", "project_root_identity", "path", "sha256", "bytes"}
    if not isinstance(value, dict) or set(value) != required:
        raise GoalFlowError("content-addressed input reference is malformed")
    if value.get("schema_version") != 1 or value.get("record_type") != INPUT_REFERENCE_RECORD_TYPE:
        raise GoalFlowError("unsupported content-addressed input reference schema")
    if not isinstance(value.get("project_root_identity"), str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value["project_root_identity"]):
        raise GoalFlowError("input reference project identity is invalid")
    enforce_scoped_path_policy(value.get("path", ""))
    if not isinstance(value.get("sha256"), str) or not HASH_RE.fullmatch(value["sha256"]):
        raise GoalFlowError("input reference content digest is invalid")
    if not isinstance(value.get("bytes"), int) or isinstance(value["bytes"], bool) or value["bytes"] < 0:
        raise GoalFlowError("input reference byte count is invalid")


def telemetry_metric(value: Any, provenance: str) -> dict[str, Any]:
    if provenance not in TELEMETRY_PROVENANCE:
        raise GoalFlowError("invalid telemetry provenance")
    return {"value": value, "provenance": provenance}


def validate_run_telemetry(value: Any) -> None:
    required = {"schema_version", "record_type", "metrics"}
    if not isinstance(value, dict) or set(value) != required:
        raise GoalFlowError("Run telemetry is malformed")
    if value.get("schema_version") != 1 or value.get("record_type") != RUN_TELEMETRY_RECORD_TYPE:
        raise GoalFlowError("unsupported Run telemetry schema")
    metrics = value.get("metrics")
    expected_metrics = {
        "input_file_count", "input_observation_count", "input_observation_elapsed_ns",
        "semantic_total_bytes", "semantic_unique_bytes", "semantic_reused_bytes",
        "model_assignment", "model_quality", "quota", "cost", "service_latency",
    }
    if not isinstance(metrics, dict) or set(metrics) != expected_metrics:
        raise GoalFlowError("Run telemetry metrics are incomplete or unknown")
    integer_metrics = {
        "input_file_count", "input_observation_count", "input_observation_elapsed_ns",
        "semantic_total_bytes", "semantic_unique_bytes", "semantic_reused_bytes",
    }
    for name, metric in metrics.items():
        if not isinstance(metric, dict) or set(metric) != {"value", "provenance"} or metric["provenance"] not in TELEMETRY_PROVENANCE:
            raise GoalFlowError("Run telemetry metric provenance is invalid")
        if name in integer_metrics and (not isinstance(metric["value"], int) or isinstance(metric["value"], bool) or metric["value"] < 0):
            raise GoalFlowError("Run telemetry integer metric is invalid")
    if metrics["model_assignment"]["provenance"] != "declared" or metrics["model_assignment"]["value"] not in AGENT_PROFILES:
        raise GoalFlowError("Run telemetry model assignment must be a declared agent profile")
    for name in ("model_quality", "quota", "cost", "service_latency"):
        if metrics[name] != {"value": None, "provenance": "unavailable"}:
            raise GoalFlowError(f"Run telemetry {name} must remain unavailable")
    if metrics["semantic_unique_bytes"]["value"] > metrics["semantic_total_bytes"]["value"] or metrics["semantic_reused_bytes"]["value"] > metrics["semantic_total_bytes"]["value"]:
        raise GoalFlowError("Run telemetry semantic byte totals are inconsistent")
    def reject_forbidden_keys(node: Any) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                if str(key).casefold() in TELEMETRY_FORBIDDEN_KEYS:
                    raise GoalFlowError("Run telemetry contains a forbidden sensitive/raw field")
                reject_forbidden_keys(child)
        elif isinstance(node, list):
            for child in node:
                reject_forbidden_keys(child)
    reject_forbidden_keys(value)
    if len(canonical_bytes(value)) > MAX_RUN_TELEMETRY_BYTES:
        raise GoalFlowError("Run telemetry exceeds 4 KiB")


def declared_context_exception(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {TELEMETRY_DECLARED_CONTEXT_KEY, TELEMETRY_ENVELOPE_KEY}:
        return value[TELEMETRY_DECLARED_CONTEXT_KEY]
    return value


def validate_manifest(value: dict[str, Any], *, allow_legacy_context_exception: bool = False) -> None:
    required = {"schema_version", "record_type", "goal_id", "stage_id", "run_id", "project_root_identity", "artifact_root", "limits", "inputs", "outputs", "forbidden", "context_exception"}
    if set(value) != required:
        raise GoalFlowError(f"manifest fields are incomplete or unknown: {sorted(set(value) ^ required)}")
    if value["schema_version"] != 1 or value["record_type"] != "goalflow_run_manifest":
        raise GoalFlowError("unsupported Run Manifest schema")
    for label in ("goal_id", "stage_id", "run_id"):
        require_id(value[label], label)
    limits = value.get("limits")
    if not isinstance(limits, dict) or set(limits) != {"max_files", "max_total_bytes"}:
        raise GoalFlowError("invalid manifest limits")
    if any(not isinstance(limits[key], int) or isinstance(limits[key], bool) for key in limits) or not 1 <= limits["max_files"] <= 100 or not 1 <= limits["max_total_bytes"] <= 10_485_760:
        raise GoalFlowError("manifest limits are outside schema bounds")
    inputs = value.get("inputs")
    outputs = value.get("outputs")
    if not isinstance(inputs, list) or not isinstance(outputs, list):
        raise GoalFlowError("manifest inputs and outputs must be arrays")
    if len(inputs) > limits["max_files"]:
        raise GoalFlowError("manifest input file limit exceeded")
    total = 0
    input_paths: list[str] = []
    for item in inputs:
        if not isinstance(item, dict) or not {"path", "sha256", "bytes", "reason"}.issubset(item) or set(item) - {"path", "sha256", "bytes", "reason", "locator"}:
            raise GoalFlowError("manifest input fields are incomplete or unknown")
        input_paths.append(enforce_scoped_path_policy(item.get("path", "")))
        if not isinstance(item["reason"], str) or not item["reason"] or len(item["reason"]) > 2000:
            raise GoalFlowError("manifest input reason is required and bounded")
        if "locator" in item:
            validate_input_binding(item["locator"])
        if not isinstance(item.get("bytes"), int) or isinstance(item["bytes"], bool) or item["bytes"] < 0:
            raise GoalFlowError("manifest input bytes must be nonnegative")
        total += item["bytes"]
        if not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", ""))):
            raise GoalFlowError("manifest input sha256 is invalid")
    if total > limits["max_total_bytes"]:
        raise GoalFlowError("manifest byte limit exceeded")
    output_paths = [enforce_scoped_path_policy(item.get("path", "")) for item in outputs if isinstance(item, dict) and set(item) == {"path", "kind"} and item.get("kind") in {"project_deliverable", "run_artifact"}]
    if len(output_paths) != len(outputs):
        raise GoalFlowError("manifest output fields/kind are invalid")
    if len(outputs) > limits["max_files"]:
        raise GoalFlowError("manifest output file limit exceeded")
    require_unique_paths(input_paths, "manifest input")
    require_unique_paths(output_paths, "manifest output")
    if input_paths != sorted(input_paths) or output_paths != sorted(output_paths):
        raise GoalFlowError("manifest paths must be sorted and unique without case aliases")
    artifact_root = safe_relative(value["artifact_root"])
    expected_artifact_root = f".codex-runtime/artifacts/{value['goal_id']}/{value['stage_id']}/{value['run_id']}"
    if artifact_root != expected_artifact_root:
        raise GoalFlowError("manifest artifact_root must exactly match its Goal/Stage/Run identity")
    if not isinstance(value["project_root_identity"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value["project_root_identity"]):
        raise GoalFlowError("invalid manifest project root identity")
    if not isinstance(value["forbidden"], list) or len(value["forbidden"]) > 20 or len(value["forbidden"]) != len(set(value["forbidden"])) or any(not isinstance(item, str) or not item or len(item) > 256 for item in value["forbidden"]):
        raise GoalFlowError("manifest forbidden entries must be unique bounded non-empty strings")
    context_exception = value["context_exception"]
    if context_exception is not None:
        canonical_envelope = isinstance(context_exception, dict) and set(context_exception) == {TELEMETRY_DECLARED_CONTEXT_KEY, TELEMETRY_ENVELOPE_KEY}
        if allow_legacy_context_exception and isinstance(context_exception, dict) and not canonical_envelope:
            return
        if not canonical_envelope:
            raise GoalFlowError("manifest context_exception must be null or the canonical telemetry envelope")
        if context_exception[TELEMETRY_DECLARED_CONTEXT_KEY] is not None and not allow_legacy_context_exception:
            raise GoalFlowError("caller-declared context_exception content is forbidden; store detail as an artifact and pass only its bound input reference")
        validate_run_telemetry(context_exception[TELEMETRY_ENVELOPE_KEY])


def validate_result(value: dict[str, Any], *, expected: tuple[str, str, str] | None = None) -> None:
    if len(canonical_bytes(value)) > MAX_RESULT_BYTES:
        raise GoalFlowError("Run Result exceeds 16 KiB")
    required = {"schema_version", "record_type", "goal_id", "stage_id", "run_id", "status", "summary", "findings", "artifacts", "blockers", "checks", "next_step"}
    allowed = required | {"verifies_run_id", "verdict", "actor_id", "changed_file_inventory"}
    if not required.issubset(value) or set(value) - allowed:
        raise GoalFlowError("Run Result fields are incomplete or unknown")
    if value.get("schema_version") != 1 or value.get("record_type") != "goalflow_run_result":
        raise GoalFlowError("unsupported Run Result schema")
    identity = tuple(value.get(key) for key in ("goal_id", "stage_id", "run_id"))
    for label, item in zip(("goal_id", "stage_id", "run_id"), identity):
        require_id(item, label)
    if expected is not None and identity != expected:
        raise GoalFlowError("Run Result identity mismatch")
    if value.get("status") not in RESULT_STATUSES:
        raise GoalFlowError("invalid Run Result status")
    summary = value.get("summary")
    if not isinstance(summary, list) or len(summary) > 5 or any(not isinstance(line, str) for line in summary) or sum(len(line) for line in summary) > 1200:
        raise GoalFlowError("Run Result summary is unbounded")
    for field, maximum in (
        ("findings", RESULT_PROJECTION_LIMITS["evidence"]["findings"]),
        ("artifacts", RESULT_PROJECTION_LIMITS["evidence"]["artifacts"]),
        ("blockers", RESULT_PROJECTION_LIMITS["evidence"]["blockers"]),
    ):
        if not isinstance(value.get(field), list) or len(value[field]) > maximum or any(not isinstance(item, str) or len(item) > MAX_TEXT_FIELD_LENGTH for item in value[field]):
            raise GoalFlowError(f"Run Result {field} is unbounded or malformed")
    checks = value["checks"]
    if not isinstance(checks, list) or len(checks) > 100:
        raise GoalFlowError("Run Result checks must be a bounded array")
    for check in checks:
        if not isinstance(check, dict) or set(check) != {"id", "status", "exit_code", "evidence_ref"}:
            raise GoalFlowError("Run Result check fields are invalid")
        require_id(check["id"], "Run Result check id")
        if check["status"] not in {"passed", "failed", "blocked"} or (check["exit_code"] is not None and (not isinstance(check["exit_code"], int) or isinstance(check["exit_code"], bool))) or not isinstance(check["evidence_ref"], str) or not check["evidence_ref"] or len(check["evidence_ref"]) > MAX_SAFE_PATH_LENGTH:
            raise GoalFlowError("Run Result check values are invalid")
    if not isinstance(value["next_step"], str) or len(value["next_step"]) > 2000:
        raise GoalFlowError("Run Result next_step must be a bounded string")
    if "verifies_run_id" in value:
        require_id(value["verifies_run_id"], "verifies_run_id")
    if ("verdict" in value) != ("verifies_run_id" in value):
        raise GoalFlowError("Run Result verdict and verifies_run_id must appear together")
    if "verdict" in value and value["verdict"] not in VERDICTS:
        raise GoalFlowError("Run Result verdict is invalid")
    if "actor_id" in value:
        require_id(value["actor_id"], "actor_id")
    require_unique_paths(value["artifacts"], "Run Result artifact")
    if "changed_file_inventory" in value:
        enforce_scoped_path_policy(value["changed_file_inventory"])


def validate_new_result_context(value: dict[str, Any], result_profile: str | None = None) -> None:
    """Validate the pre-dispatch parent projection chosen for a newly checkpointed Result.

    Older immutable Results retain their existing read compatibility through
    ``validate_result``. A Run without ``result_profile`` stays on that legacy
    validation path; every newly prepared Run records an explicit profile.
    """
    if result_profile is None:
        return
    limits = RESULT_PROJECTION_LIMITS.get(result_profile)
    if limits is None:
        raise GoalFlowError("invalid Run Result projection profile")
    if len(canonical_bytes(value)) > limits["max_bytes"]:
        raise GoalFlowError(f"new Run Result exceeds the {result_profile or 'legacy'} projection byte budget")
    summary = value["summary"]
    if sum(len(item) for item in summary) > limits["summary_chars"]:
        raise GoalFlowError("new Run Result summary exceeds the parent-context budget")
    details = [*summary, *value["findings"], *value["blockers"], value["next_step"]]
    for item in details:
        if "\n" in item or "\r" in item:
            raise GoalFlowError("new Run Result parent-facing text must be single-line; store detailed text as a Run artifact")
    for field in ("findings", "blockers"):
        if len(value[field]) > limits[field]:
            raise GoalFlowError(f"new Run Result {field} count exceeds the {result_profile or 'legacy'} projection budget")
        if any(len(item) > limits["detail_chars"] for item in value[field]):
            raise GoalFlowError(f"new Run Result {field} entry exceeds the parent-context budget")
    if len(value["artifacts"]) > limits["artifacts"]:
        raise GoalFlowError(f"new Run Result artifact count exceeds the {result_profile or 'legacy'} projection budget")
    if len(value["next_step"]) > limits["next_step_chars"]:
        raise GoalFlowError("new Run Result next_step exceeds the parent-context budget")
    if sum(len(item) for item in details) > limits["text_chars"]:
        raise GoalFlowError("new Run Result parent-facing text exceeds the aggregate context budget")
    normalized = [item.strip().casefold() for item in details if item.strip()]
    if len(normalized) != len(set(normalized)):
        raise GoalFlowError("new Run Result repeats parent-facing text; keep one canonical statement and reference artifacts for detail")
    if len(value["checks"]) > limits["checks"]:
        raise GoalFlowError("new Run Result check count exceeds the parent-context budget")
    parent_strings = [*details, *(check["evidence_ref"] for check in value["checks"])]
    for item in parent_strings:
        folded = item.casefold()
        if any(marker in folded for marker in FORBIDDEN_PARENT_RESULT_MARKERS) or LONG_ENCODED_RESULT_TOKEN_RE.search(item):
            raise GoalFlowError("new Run Result contains an embedded payload carrier; store content as an artifact and return its locator")


def empty_runtime(root: Path, runtime_id: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "record_type": "goalflow_runtime_index",
        "runtime_id": require_id(runtime_id, "runtime_id"),
        "project_root": {"canonical_rel": ".", "identity_hash": project_identity(root)},
        "revision": 0,
        "selected_goal_id": None,
        "goals": {},
        "writer_slot": None,
        "migration": {"status": "none", "authority_binding": None, "mutation_count_since_cutover": 0},
    }


def validate_index(value: dict[str, Any], root: Path) -> None:
    if value.get("schema_version") != 1 or value.get("record_type") != "goalflow_runtime_index":
        raise GoalFlowError("unsupported runtime schema")
    require_id(value.get("runtime_id"), "runtime_id")
    if value.get("project_root", {}).get("identity_hash") != project_identity(root):
        raise GoalFlowError("project-root identity mismatch")
    if not isinstance(value.get("revision"), int) or value["revision"] < 0:
        raise GoalFlowError("invalid runtime revision")
    if not isinstance(value.get("goals"), dict):
        raise GoalFlowError("runtime goals must be an object")
    selected = value.get("selected_goal_id")
    if selected is not None:
        require_id(selected, "selected_goal_id")
        if selected not in value["goals"]:
            raise GoalFlowError("selected Goal is missing")
    for goal_id, entry in value["goals"].items():
        require_id(goal_id, "indexed goal_id")
        if not isinstance(entry, dict) or set(entry) != {"state_ref", "sha256", "status", "revision"} or not HASH_RE.fullmatch(str(entry["sha256"])) or entry["state_ref"] != f"objects/sha256/{entry['sha256']}.json" or entry["status"] not in GOAL_STATUSES or not isinstance(entry["revision"], int) or isinstance(entry["revision"], bool) or entry["revision"] < 0:
            raise GoalFlowError("invalid indexed Goal binding")
    slot = value.get("writer_slot")
    if slot is not None:
        required = {"goal_id", "stage_id", "run_id", "targets", "targets_sha256"}
        if not isinstance(slot, dict) or set(slot) != required:
            raise GoalFlowError("invalid writer slot")
        for label in ("goal_id", "stage_id", "run_id"):
            require_id(slot[label], f"writer-slot {label}")
        if slot["targets_sha256"] != targets_digest(slot["targets"]):
            raise GoalFlowError("writer-slot target digest mismatch")


class Runtime:
    def __init__(self, root: Path, *, allow_legacy_v1: bool = False):
        self.root = root.resolve(strict=True)
        self.allow_legacy_v1 = allow_legacy_v1
        self.runtime = self.root / ".codex-runtime"
        self.state_path = self.runtime / "state.json"
        self.validate_layout()

    def validate_layout(self) -> None:
        """Validate every authority-bearing runtime ancestor before reads and writes."""
        secure_path_components(self.root, self.runtime, expect_directory=True)
        secure_path_components(self.root, self.state_path, expect_directory=False)
        secure_path_components(self.root, self.runtime / "objects", expect_directory=True)
        secure_path_components(self.root, self.runtime / "objects" / "sha256", expect_directory=True)
        for optional, directory in ((self.runtime / "mutation.lock", True), (self.runtime / "migration", True), (self.runtime / "artifacts", True)):
            try:
                os.lstat(optional)
            except FileNotFoundError:
                continue
            secure_path_components(self.root, optional, expect_directory=directory)
        owner = self.runtime / "mutation.lock" / "owner.json"
        try:
            os.lstat(owner)
        except FileNotFoundError:
            pass
        else:
            secure_path_components(self.root, owner, expect_directory=False)

    def load(self) -> dict[str, Any]:
        self.validate_layout()
        value, _ = secure_read_json(self.root, ".codex-runtime/state.json")
        validate_index(value, self.root)
        self.check_authority_binding(value)
        return value

    def check_authority_binding(self, state: dict[str, Any]) -> None:
        migration = state.get("migration", {})
        binding = migration.get("authority_binding")
        legacy = recognized_legacy_authorities(self.root)
        bound_paths = {
            entry.get("path")
            for entry in binding.get("paths", [])
            if isinstance(entry, dict)
        } if isinstance(binding, dict) else set()
        if legacy and (
            migration.get("status") not in {"active", "incident"}
            or binding is None
            or any(path not in bound_paths for path in legacy)
        ):
            raise GoalFlowError(
                "dual control planes detected; reconcile or explicitly migrate the recognized legacy authority"
            )
        if migration.get("status") not in {"active", "incident"} or binding is None:
            return
        for entry in binding.get("paths", []):
            if secure_bound_file_digest(self.root, entry["path"]) != entry["sha256"]:
                raise GoalFlowError("legacy authority binding drift; reconciliation required")

    def goal(self, state: dict[str, Any], goal_id: str) -> dict[str, Any]:
        self.validate_layout()
        require_id(goal_id, "goal_id")
        entry = state["goals"].get(goal_id)
        if not isinstance(entry, dict):
            raise GoalFlowError(f"unknown Goal: {goal_id}")
        ref = safe_relative(entry["state_ref"])
        if ref != f"objects/sha256/{entry['sha256']}.json":
            raise GoalFlowError("Goal object reference mismatch")
        goal, observed_digest = secure_read_json(self.runtime, ref)
        if observed_digest != entry["sha256"]:
            raise GoalFlowError("Goal object hash mismatch")
        validate_goal(goal, goal_id)
        if goal.get("assurance") is None and not self.allow_legacy_v1:
            raise GoalFlowError("legacy-v1 Goal read requires an explicit compatibility entry point or --compatibility-mode legacy-v1")
        if goal["revision"] != entry["revision"] or goal["status"] != entry["status"]:
            raise GoalFlowError("Goal index revision/status mismatch")
        self.validate_goal_objects(goal)
        return goal

    def bound_object(self, ref: str, digest: str, *, max_bytes: int = MAX_JSON_BYTES) -> dict[str, Any]:
        self.validate_layout()
        if not isinstance(digest, str) or not HASH_RE.fullmatch(digest):
            raise GoalFlowError("invalid bound object digest")
        expected_ref = f"objects/sha256/{digest}.json"
        if ref != expected_ref:
            raise GoalFlowError("bound object reference/digest mismatch")
        value, observed_digest = secure_read_json(self.runtime, ref, max_bytes=max_bytes)
        if observed_digest != digest:
            raise GoalFlowError("bound object hash mismatch")
        if sha256_bytes(canonical_bytes(value)) != digest:
            raise GoalFlowError("bound object is not canonical or digest mismatches content")
        return value

    def validate_goal_objects(self, goal: dict[str, Any]) -> None:
        identity = goal["goal_id"]
        for run_id, run in goal["runs"].items():
            manifest = self.bound_object(run["manifest_ref"], run["manifest_sha256"])
            validate_manifest(manifest, allow_legacy_context_exception=True)
            if (manifest["goal_id"], manifest["stage_id"], manifest["run_id"]) != (identity, run["stage_id"], run_id):
                raise GoalFlowError("nested Run Manifest identity mismatch")
            verify_manifest_input_references(self, manifest, observe_files=False)
            if run.get("result_ref") is None:
                if run.get("result_sha256") is not None:
                    raise GoalFlowError("Run Result digest exists without reference")
            else:
                result = self.bound_object(run["result_ref"], run.get("result_sha256"), max_bytes=MAX_RESULT_BYTES)
                validate_result(result, expected=(identity, run["stage_id"], run_id))
        assurance = goal.get("assurance")
        if assurance is not None:
            loaded: dict[str, list[dict[str, Any]]] = {}
            for collection, validator in (("snapshots", validate_goal_snapshot), ("validations", validate_validation_record), ("assessments", validate_assessment_record), ("approvals", validate_approval_record)):
                loaded[collection] = []
                for binding in assurance[collection]:
                    value = self.bound_object(binding["ref"], binding["sha256"])
                    validator(value, identity)
                    loaded[collection].append(value)
            validate_assurance_relations(goal, loaded)

    def object_write(self, value: dict[str, Any]) -> tuple[str, str]:
        self.validate_layout()
        data = canonical_bytes(value)
        digest = sha256_bytes(data)
        relative = f"objects/sha256/{digest}.json"
        path = self.runtime / relative
        try:
            os.lstat(path)
        except FileNotFoundError:
            secure_path_components(self.root, path, allow_missing=True)
            self.validate_layout()
            atomic_write(path, data, refuse_existing=True)
        else:
            secure_path_components(self.root, path, expect_directory=False)
            existing, observed_digest = secure_read_json(self.runtime, relative)
            if observed_digest != digest or canonical_bytes(existing) != data:
                raise GoalFlowError("content-addressed object collision")
        return relative, digest

    @contextlib.contextmanager
    def mutation(self, command: str, expected_revision: int) -> Iterator[dict[str, Any]]:
        state = self.load()
        if state["revision"] != expected_revision:
            raise GoalFlowError(f"stale revision: expected {expected_revision}, current {state['revision']}")
        lock = self.runtime / "mutation.lock"
        owner = {
            "schema_version": 1,
            "record_type": "goalflow_mutation_owner",
            "txn_id": str(uuid.uuid4()),
            "command": command,
            "base_state_sha256": sha256_bytes(canonical_bytes(state)),
            "expected_revision": expected_revision,
        }
        self.validate_layout()
        secure_path_components(self.root, lock, allow_missing=True)
        try:
            lock.mkdir()
        except FileExistsError as exc:
            raise GoalFlowError("mutation mutex is already held; reconcile explicitly") from exc
        try:
            secure_path_components(self.root, lock, expect_directory=True)
            secure_path_components(self.root, lock / "owner.json", allow_missing=True)
            atomic_json(lock / "owner.json", owner, refuse_existing=True)
            self.validate_layout()
            fsync_dir(self.runtime)
            observed_owner, _ = secure_read_json(self.root, ".codex-runtime/mutation.lock/owner.json")
            if observed_owner != owner:
                raise GoalFlowError("mutation mutex owner mismatch")
            yield state
        finally:
            self.validate_layout()
            owner_path = lock / "owner.json"
            try:
                os.lstat(owner_path)
            except FileNotFoundError:
                pass
            else:
                secure_path_components(self.root, owner_path, expect_directory=False)
                owner_path.unlink()
            try:
                os.lstat(lock)
            except FileNotFoundError:
                pass
            else:
                secure_path_components(self.root, lock, expect_directory=True)
                lock.rmdir()
            self.validate_layout()
            fsync_dir(self.runtime)

    def commit(self, state: dict[str, Any], *, base_revision: int) -> None:
        self.validate_layout()
        current, current_hash = secure_read_json(self.root, ".codex-runtime/state.json")
        if current["revision"] != base_revision or current_hash != sha256_bytes(canonical_bytes(current)):
            raise GoalFlowError("runtime checkpoint drift before commit")
        state["revision"] = base_revision + 1
        migration = state.get("migration", {})
        if migration.get("status") == "active":
            migration["mutation_count_since_cutover"] += 1
        validate_index(state, self.root)
        self.validate_layout()
        atomic_json(self.state_path, state)

    def commit_goal(self, state: dict[str, Any], goal: dict[str, Any], *, base_revision: int) -> None:
        validate_goal(goal, goal["goal_id"])
        ref, digest = self.object_write(goal)
        state["goals"][goal["goal_id"]] = {
            "state_ref": ref, "sha256": digest, "status": goal["status"], "revision": goal["revision"]
        }
        self.commit(state, base_revision=base_revision)


def validate_goal(goal: dict[str, Any], goal_id: str) -> None:
    require_id(goal_id, "goal_id")
    if goal.get("schema_version") != 1 or goal.get("record_type") != "goalflow_goal" or goal.get("goal_id") != goal_id:
        raise GoalFlowError("Goal identity/schema mismatch")
    goal_required = {"schema_version", "record_type", "goal_id", "objective", "status", "revision", "stage_order", "stages", "runs", "current_stage_id", "issues"}
    if not goal_required.issubset(goal) or set(goal) - (goal_required | {"format_version", "assurance"}):
        raise GoalFlowError("Goal fields are incomplete or unknown")
    assurance = goal.get("assurance")
    if assurance is None:
        if "format_version" in goal:
            raise GoalFlowError("legacy-v1 Goal must not masquerade as an assurance format")
    elif goal.get("format_version") != ASSURANCE_GOAL_FORMAT_VERSION:
        raise GoalFlowError("assurance Goal requires explicit format_version 2")
    if not isinstance(goal.get("objective"), str) or not goal["objective"] or len(goal["objective"]) > 4096:
        raise GoalFlowError("invalid Goal objective")
    if goal.get("status") not in GOAL_STATUSES or not isinstance(goal.get("revision"), int) or isinstance(goal["revision"], bool) or goal["revision"] < 0:
        raise GoalFlowError("invalid Goal lifecycle")
    if not isinstance(goal.get("issues"), list) or len(goal["issues"]) > 100 or any(not isinstance(item, str) for item in goal["issues"]):
        raise GoalFlowError("invalid Goal issues")
    order = goal.get("stage_order")
    stages = goal.get("stages")
    runs = goal.get("runs")
    if not isinstance(order, list) or len(order) != len(set(order)) or not isinstance(stages, dict) or not isinstance(runs, dict):
        raise GoalFlowError("invalid Goal graph")
    if set(order) != set(stages):
        raise GoalFlowError("Goal stage order mismatch")
    active = 0
    for stage_id in order:
        require_id(stage_id, "stage_id")
        stage = stages[stage_id]
        stage_fields = {"schema_version", "record_type", "goal_id", "stage_id", "kind", "status", "revision", "supersedes_stage_id", "run_ids"}
        if not isinstance(stage, dict) or set(stage) != stage_fields or stage.get("schema_version") != 1 or stage.get("record_type") != "goalflow_stage":
            raise GoalFlowError("invalid Stage schema/fields")
        if stage.get("goal_id") != goal_id or stage.get("stage_id") != stage_id or stage.get("kind") not in STAGE_KINDS or stage.get("status") not in STAGE_STATUSES:
            raise GoalFlowError("invalid Stage record")
        if not isinstance(stage["revision"], int) or isinstance(stage["revision"], bool) or stage["revision"] < 0 or not isinstance(stage["run_ids"], list) or len(stage["run_ids"]) != len(set(stage["run_ids"])):
            raise GoalFlowError("invalid Stage revision/Run order")
        for run_id in stage["run_ids"]:
            require_id(run_id, "Stage run_id")
        supersedes = stage["supersedes_stage_id"]
        if supersedes is not None:
            require_id(supersedes, "supersedes_stage_id")
        if stage["status"] in {"active", "awaiting_validation", "blocked"}:
            active += 1
        for run_id in stage.get("run_ids", []):
            run = runs.get(run_id)
            if not isinstance(run, dict) or (run.get("goal_id"), run.get("stage_id"), run.get("run_id")) != (goal_id, stage_id, run_id):
                raise GoalFlowError("Stage/Run identity mismatch")
    if active > 1:
        raise GoalFlowError("more than one nonterminal Stage is active")
    current = goal.get("current_stage_id")
    if current is not None and current not in stages:
        raise GoalFlowError("current Stage is missing")
    for run_id, run in runs.items():
        require_id(run_id, "run_id")
        run_required = {"schema_version", "record_type", "goal_id", "stage_id", "run_id", "objective", "profile", "actor_id", "leaf_only", "writer", "status", "revision", "manifest_ref", "manifest_sha256", "result_ref", "result_sha256", "retry_of", "verifies_run_id"}
        if not isinstance(run, dict) or not run_required.issubset(run) or set(run) - (run_required | {"accepted_by_validator_run_id", "accepted_verdict", "result_profile"}):
            raise GoalFlowError("Run fields are incomplete or unknown")
        if run.get("schema_version") != 1 or run.get("record_type") != "goalflow_run" or run.get("run_id") != run_id or run.get("goal_id") != goal_id:
            raise GoalFlowError("invalid Run record")
        if run.get("stage_id") not in stages or run_id not in stages[run["stage_id"]].get("run_ids", []):
            raise GoalFlowError("Run is not owned by its Stage")
        if run.get("status") not in RUN_STATUSES or run.get("profile") not in AGENT_PROFILES:
            raise GoalFlowError("invalid Run lifecycle/profile")
        if "result_profile" in run and run["result_profile"] not in RESULT_PROJECTION_LIMITS:
            raise GoalFlowError("invalid Run Result projection profile")
        if not isinstance(run["objective"], str) or not run["objective"] or len(run["objective"]) > MAX_TEXT_FIELD_LENGTH or run["leaf_only"] is not True or not isinstance(run["writer"], bool) or not isinstance(run["revision"], int) or isinstance(run["revision"], bool) or run["revision"] < 0:
            raise GoalFlowError("invalid Run objective/actor/authority/revision")
        require_id(run["actor_id"], "Run actor_id")
        manifest_digest = run.get("manifest_sha256")
        if not isinstance(manifest_digest, str) or not HASH_RE.fullmatch(manifest_digest) or run.get("manifest_ref") != f"objects/sha256/{manifest_digest}.json":
            raise GoalFlowError("Run Manifest reference/digest mismatch")
        result_ref, result_digest = run.get("result_ref"), run.get("result_sha256")
        if (result_ref is None) != (result_digest is None) or (result_digest is not None and (not isinstance(result_digest, str) or not HASH_RE.fullmatch(result_digest) or result_ref != f"objects/sha256/{result_digest}.json")):
            raise GoalFlowError("Run Result reference/digest mismatch")
        for relation in ("retry_of", "verifies_run_id"):
            related = run.get(relation)
            if related is not None:
                require_id(related, relation)
                if related == run_id or related not in runs:
                    raise GoalFlowError(f"Run {relation} must reference a distinct existing Run")
        accepted_by = run.get("accepted_by_validator_run_id")
        accepted_verdict = run.get("accepted_verdict")
        if (accepted_by is None) != (accepted_verdict is None) or (accepted_by is not None and (require_id(accepted_by, "accepted_by_validator_run_id") not in runs or accepted_verdict != "accept")):
            raise GoalFlowError("Run accepted validator/verdict relation is invalid")
    if assurance is not None:
        validate_assurance_state(assurance)


def trusted_identity_provider_available() -> bool:
    """Reserved host integration point; this standalone CLI intentionally has no trusted provider."""
    return False


def paper_assurance_policy() -> dict[str, Any]:
    """Safe built-in policy; this profile name is accepted only for this exact definition."""
    return {
        "schema_version": 1,
        "record_type": "goalflow_assurance_policy",
        "profile": "paper-review-v1",
        "validation": {"required": True, "allow_self_attested": False},
        "assessment": {
            "required": True,
            "assessor_types": ["model", "expert"],
            "limitations_required": True,
        },
        "approval": {
            "required": True,
            "approver_types": ["human"],
            "required_role": "author",
            "require_separation_claim": True,
            "identity_requirement": "self_attested",
        },
        "coverage": {"include_declared_run_artifacts": True, "include_claimed_artifacts": True},
        "budget": {"max_full_assessments": 2, "max_targeted_reassessments": 4},
    }


def custom_policy_profile(policy: dict[str, Any]) -> str:
    body = dict(policy)
    body["profile"] = "custom"
    return "custom-sha256-" + sha256_bytes(canonical_bytes(body))


def normalize_policy_profile(policy: dict[str, Any]) -> dict[str, Any]:
    normalized = json.loads(json.dumps(policy))
    if normalized.get("profile") == "custom":
        normalized["profile"] = custom_policy_profile(normalized)
    return normalized


def validate_assurance_policy(policy: dict[str, Any]) -> None:
    required = {"schema_version", "record_type", "profile", "validation", "assessment", "approval", "coverage", "budget"}
    if not isinstance(policy, dict) or set(policy) != required:
        raise GoalFlowError("assurance policy fields are incomplete or unknown")
    if policy["schema_version"] != 1 or policy["record_type"] != "goalflow_assurance_policy":
        raise GoalFlowError("unsupported assurance policy")
    profile = policy.get("profile")
    if profile == "paper-review-v1":
        if policy != paper_assurance_policy():
            raise GoalFlowError("paper-review-v1 is bound to its built-in policy and cannot be overridden")
    elif not isinstance(profile, str) or not re.fullmatch(r"custom-sha256-[0-9a-f]{64}", profile) or profile != custom_policy_profile(policy):
        raise GoalFlowError("custom policy profile must be content-addressed")
    validation = policy["validation"]
    if not isinstance(validation, dict) or set(validation) != {"required", "allow_self_attested"} or any(not isinstance(validation[key], bool) for key in validation):
        raise GoalFlowError("invalid validation policy")
    assessment = policy["assessment"]
    if not isinstance(assessment, dict) or set(assessment) != {"required", "assessor_types", "limitations_required"}:
        raise GoalFlowError("invalid assessment policy")
    if not isinstance(assessment["required"], bool) or not isinstance(assessment["limitations_required"], bool):
        raise GoalFlowError("invalid assessment requirement flags")
    types = assessment["assessor_types"]
    if not isinstance(types, list) or not types or len(types) != len(set(types)) or any(item not in {"model", "expert"} for item in types):
        raise GoalFlowError("invalid or duplicate assessment assessor types")
    approval = policy["approval"]
    approval_keys = {"required", "approver_types", "required_role", "require_separation_claim", "identity_requirement"}
    if not isinstance(approval, dict) or set(approval) != approval_keys:
        raise GoalFlowError("invalid approval policy")
    if not isinstance(approval["required"], bool) or not isinstance(approval["require_separation_claim"], bool):
        raise GoalFlowError("invalid approval requirement flags")
    approvers = approval["approver_types"]
    if not isinstance(approvers, list) or not approvers or len(approvers) != len(set(approvers)) or any(item != "human" for item in approvers):
        raise GoalFlowError("local final approval supports only self-attesting human records")
    if not isinstance(approval["required_role"], str) or not approval["required_role"]:
        raise GoalFlowError("approval required_role is invalid")
    if approval["identity_requirement"] not in {"self_attested", "verified"}:
        raise GoalFlowError("invalid approval identity requirement")
    if approval["identity_requirement"] == "verified" and not trusted_identity_provider_available():
        raise GoalFlowError("verified identity policy requires a trusted host identity provider; none is configured")
    coverage = policy["coverage"]
    if not isinstance(coverage, dict) or set(coverage) != {"include_declared_run_artifacts", "include_claimed_artifacts"} or any(not isinstance(coverage[key], bool) for key in coverage):
        raise GoalFlowError("invalid coverage policy")
    budget = policy["budget"]
    if not isinstance(budget, dict) or set(budget) != {"max_full_assessments", "max_targeted_reassessments"}:
        raise GoalFlowError("invalid assessment budget")
    for key in budget:
        if not isinstance(budget[key], int) or isinstance(budget[key], bool) or not 0 <= budget[key] <= 100:
            raise GoalFlowError("assessment budget must be an integer from 0 to 100")
    if assessment["required"] and budget["max_full_assessments"] == 0:
        raise GoalFlowError("required assessment is unsatisfiable with zero full-assessment budget")
    if budget["max_targeted_reassessments"] and budget["max_full_assessments"] == 0:
        raise GoalFlowError("targeted reassessment budget requires a full-assessment budget")


def validate_binding(binding: Any) -> None:
    if not isinstance(binding, dict) or set(binding) != {"ref", "sha256"}:
        raise GoalFlowError("invalid assurance object binding")
    if not HASH_RE.fullmatch(str(binding["sha256"])) or binding["ref"] != f"objects/sha256/{binding['sha256']}.json":
        raise GoalFlowError("assurance binding digest mismatch")


def validate_assurance_state(assurance: dict[str, Any]) -> None:
    keys = {"policy", "policy_sha256", "snapshots", "validations", "assessments", "approvals", "counters"}
    if not isinstance(assurance, dict) or set(assurance) != keys:
        raise GoalFlowError("invalid assurance state")
    validate_assurance_policy(assurance["policy"])
    if assurance["policy_sha256"] != sha256_bytes(canonical_bytes(assurance["policy"])):
        raise GoalFlowError("assurance policy digest mismatch")
    for key in ("snapshots", "validations", "assessments", "approvals"):
        if not isinstance(assurance[key], list):
            raise GoalFlowError(f"assurance {key} must be an array")
        for binding in assurance[key]:
            validate_binding(binding)
    counters = assurance["counters"]
    if not isinstance(counters, dict) or set(counters) != {"full_assessments", "targeted_reassessments"} or any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in counters.values()):
        raise GoalFlowError("invalid assurance counters")
    budget = assurance["policy"]["budget"]
    if counters["full_assessments"] > budget["max_full_assessments"] or counters["targeted_reassessments"] > budget["max_targeted_reassessments"]:
        raise GoalFlowError("assessment budget exceeded")


def validate_file_evidence(item: Any) -> None:
    if not isinstance(item, dict) or set(item) != {"path", "sha256", "bytes"}:
        raise GoalFlowError("evidence must bind path, sha256, and bytes")
    enforce_scoped_path_policy(item["path"])
    if not HASH_RE.fullmatch(str(item["sha256"])) or not isinstance(item["bytes"], int) or isinstance(item["bytes"], bool) or not 0 <= item["bytes"] <= MAX_SINGLE_SCOPED_FILE_BYTES:
        raise GoalFlowError("invalid evidence digest/size")


def validate_output_digest(item: Any) -> None:
    keys = {"sha256", "bytes", "captured_sha256", "captured_bytes", "truncated"}
    if not isinstance(item, dict) or set(item) != keys or not HASH_RE.fullmatch(str(item["sha256"])) or not HASH_RE.fullmatch(str(item["captured_sha256"])):
        raise GoalFlowError("invalid validation output digest")
    if any(not isinstance(item[key], int) or isinstance(item[key], bool) or item[key] < 0 for key in ("bytes", "captured_bytes")) or not isinstance(item["truncated"], bool):
        raise GoalFlowError("invalid validation output size")
    if item["captured_bytes"] > MAX_VALIDATION_OUTPUT_BYTES or item["captured_bytes"] > item["bytes"] or item["truncated"] != (item["captured_bytes"] < item["bytes"]):
        raise GoalFlowError("validation output bound is inconsistent")


def validate_validation_record(record: dict[str, Any], goal_id: str | None = None) -> None:
    keys = {"schema_version", "record_type", "goal_id", "stage_id", "run_id", "manifest_sha256", "result_sha256", "sequence", "supersedes_sha256", "execution_method", "assurance_level", "checks"}
    if not isinstance(record, dict) or set(record) != keys or record.get("schema_version") != 1 or record.get("record_type") != "goalflow_validation":
        raise GoalFlowError("invalid validation record")
    if goal_id is not None and record["goal_id"] != goal_id:
        raise GoalFlowError("validation Goal identity mismatch")
    for field in ("goal_id", "stage_id", "run_id"):
        require_id(record[field], field)
    if not HASH_RE.fullmatch(str(record["manifest_sha256"])) or not HASH_RE.fullmatch(str(record["result_sha256"])):
        raise GoalFlowError("validation subject digest is invalid")
    if not isinstance(record["sequence"], int) or isinstance(record["sequence"], bool) or record["sequence"] < 1:
        raise GoalFlowError("validation sequence is invalid")
    if record["supersedes_sha256"] is not None and not HASH_RE.fullmatch(str(record["supersedes_sha256"])):
        raise GoalFlowError("validation supersedes digest is invalid")
    method = record["execution_method"]
    expected_level = "tool_executed_local" if method == "tool_executed" else "self_attested_unverified"
    if method not in VALIDATION_METHODS or record["assurance_level"] != expected_level:
        raise GoalFlowError("validation execution method/assurance level is invalid")
    checks = record["checks"]
    if not isinstance(checks, list) or not checks:
        raise GoalFlowError("validation requires at least one check")
    ids: list[str] = []
    evidence_paths: list[str] = []
    for check in checks:
        expected = {"id", "status", "exit_code", "failure_reason", "argv", "executable", "executable_sha256", "stdout", "stderr", "evidence"}
        if not isinstance(check, dict) or set(check) != expected:
            raise GoalFlowError("invalid validation check structure")
        ids.append(require_id(check["id"], "check id"))
        if check["status"] not in {"passed", "failed"} or not isinstance(check["exit_code"], int) or isinstance(check["exit_code"], bool):
            raise GoalFlowError("invalid validation check status/exit code")
        if check["failure_reason"] not in {None, "nonzero_exit", "timeout", "output_limit"}:
            raise GoalFlowError("invalid validation failure reason")
        evidence = check["evidence"]
        if not isinstance(evidence, list) or not evidence:
            raise GoalFlowError("validation check requires evidence")
        for item in evidence:
            validate_file_evidence(item)
            evidence_paths.append(item["path"])
        if method == "tool_executed":
            argv = check["argv"]
            if not isinstance(argv, list) or not argv or len(argv) > MAX_VALIDATION_ARGS or any(not isinstance(arg, str) or not arg or len(arg.encode("utf-8")) > MAX_VALIDATION_ARG_BYTES for arg in argv):
                raise GoalFlowError("tool validation argv is invalid or unbounded")
            if not isinstance(check["executable"], str) or not check["executable"] or not HASH_RE.fullmatch(str(check["executable_sha256"])):
                raise GoalFlowError("tool validation executable binding is invalid")
            validate_output_digest(check["stdout"])
            validate_output_digest(check["stderr"])
            passed = check["exit_code"] == 0 and check["failure_reason"] is None
            if (check["status"] == "passed") != passed:
                raise GoalFlowError("tool validation status contradicts observed execution")
        elif any(check[key] is not None for key in ("argv", "executable", "executable_sha256", "stdout", "stderr", "failure_reason")) or check["status"] != "passed" or check["exit_code"] != 0:
            raise GoalFlowError("self-attested validation has invalid execution fields")
    if ids != sorted(set(ids)):
        raise GoalFlowError("validation check ids must be sorted and unique")
    require_unique_paths(evidence_paths, "validation evidence")
    if sum(item["bytes"] for check in checks for item in check["evidence"]) > MAX_VALIDATION_EVIDENCE_BYTES:
        raise GoalFlowError("validation evidence total byte limit exceeded")


def validate_goal_snapshot(snapshot: dict[str, Any], goal_id: str | None = None) -> None:
    keys = {"schema_version", "record_type", "goal_id", "policy_sha256", "supersedes_snapshot_sha256", "runs", "files", "limits"}
    if not isinstance(snapshot, dict) or set(snapshot) != keys or snapshot.get("schema_version") != 1 or snapshot.get("record_type") != "goalflow_goal_snapshot":
        raise GoalFlowError("invalid Goal snapshot")
    if goal_id is not None and snapshot["goal_id"] != goal_id:
        raise GoalFlowError("snapshot Goal identity mismatch")
    require_id(snapshot["goal_id"], "goal_id")
    if not HASH_RE.fullmatch(str(snapshot["policy_sha256"])):
        raise GoalFlowError("invalid snapshot policy digest")
    parent = snapshot["supersedes_snapshot_sha256"]
    if parent is not None and not HASH_RE.fullmatch(str(parent)):
        raise GoalFlowError("invalid superseded snapshot digest")
    if snapshot["limits"] != {"max_files": 100, "max_single_file_bytes": MAX_SINGLE_SCOPED_FILE_BYTES, "max_total_bytes": MAX_TOTAL_SNAPSHOT_BYTES}:
        raise GoalFlowError("snapshot safety limits mismatch")
    runs = snapshot["runs"]
    if not isinstance(runs, list) or not runs:
        raise GoalFlowError("Goal snapshot must cover delivery Runs")
    run_ids: list[str] = []
    for run in runs:
        expected = {"run_id", "stage_id", "manifest_ref", "manifest_sha256", "result_ref", "result_sha256"}
        if not isinstance(run, dict) or set(run) != expected:
            raise GoalFlowError("invalid snapshot Run binding")
        run_ids.append(require_id(run["run_id"], "snapshot run_id"))
        require_id(run["stage_id"], "snapshot stage_id")
        if not HASH_RE.fullmatch(str(run["manifest_sha256"])) or not HASH_RE.fullmatch(str(run["result_sha256"])) or run["manifest_ref"] != f"objects/sha256/{run['manifest_sha256']}.json" or run["result_ref"] != f"objects/sha256/{run['result_sha256']}.json":
            raise GoalFlowError("snapshot nested object binding mismatch")
    if run_ids != sorted(set(run_ids)):
        raise GoalFlowError("snapshot Run IDs must be sorted and unique")
    files = snapshot["files"]
    if not isinstance(files, list) or not files or len(files) > 100:
        raise GoalFlowError("Goal snapshot file coverage is empty or unbounded")
    paths: list[str] = []
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "bytes", "sources", "roles"}:
            raise GoalFlowError("invalid snapshot file binding")
        validate_file_evidence({key: item[key] for key in ("path", "sha256", "bytes")})
        if not isinstance(item["sources"], list) or not item["sources"] or item["sources"] != sorted(set(item["sources"])) or any(source not in run_ids for source in item["sources"]):
            raise GoalFlowError("snapshot file sources are invalid")
        if not isinstance(item["roles"], list) or not item["roles"] or item["roles"] != sorted(set(item["roles"])) or any(role not in {"manifest_input", "project_deliverable", "run_artifact", "claimed_artifact"} for role in item["roles"]):
            raise GoalFlowError("snapshot file roles are invalid")
        paths.append(item["path"])
    if paths != sorted(paths) or len(paths) != len(set(path.casefold() for path in paths)):
        raise GoalFlowError("snapshot files must be sorted and unique without case aliases")
    if sum(item["bytes"] for item in files) > MAX_TOTAL_SNAPSHOT_BYTES:
        raise GoalFlowError("snapshot total byte limit exceeded")


def validate_assessment_record(record: dict[str, Any], goal_id: str | None = None) -> None:
    keys = {"schema_version", "record_type", "goal_id", "snapshot_sha256", "sequence", "supersedes_sha256", "assessment_kind", "assessor", "authority", "assurance_level", "findings", "coverage", "limitations", "verdict"}
    if not isinstance(record, dict) or set(record) != keys or record.get("schema_version") != 1 or record.get("record_type") != "goalflow_assessment":
        raise GoalFlowError("invalid assessment record")
    if goal_id is not None and record["goal_id"] != goal_id:
        raise GoalFlowError("assessment Goal identity mismatch")
    require_id(record["goal_id"], "goal_id")
    if not HASH_RE.fullmatch(str(record["snapshot_sha256"])) or record["assessment_kind"] not in ASSESSMENT_KINDS or record["authority"] != "advisory" or record["assurance_level"] != "advisory_self_attested" or record["verdict"] not in ASSESSMENT_VERDICTS:
        raise GoalFlowError("invalid assessment binding/kind/authority/assurance/verdict")
    if not isinstance(record["sequence"], int) or isinstance(record["sequence"], bool) or record["sequence"] < 1 or (record["supersedes_sha256"] is not None and not HASH_RE.fullmatch(str(record["supersedes_sha256"]))):
        raise GoalFlowError("invalid assessment order/supersedes")
    actor = record["assessor"]
    if not isinstance(actor, dict) or set(actor) != {"type", "actor_id", "identity_assertion"} or actor["type"] not in {"model", "expert"} or actor["identity_assertion"] not in IDENTITY_ASSERTIONS:
        raise GoalFlowError("invalid assessor self-assertion")
    require_id(actor["actor_id"], "assessor actor_id")
    findings = record["findings"]
    if not isinstance(findings, list) or len(findings) > 100:
        raise GoalFlowError("assessment findings are invalid or unbounded")
    finding_ids: list[str] = []
    for item in findings:
        if not isinstance(item, dict) or set(item) != {"id", "severity", "summary", "status"}:
            raise GoalFlowError("assessment findings must be strictly structured")
        finding_ids.append(require_id(item["id"], "finding id"))
        if item["severity"] not in FINDING_SEVERITIES or item["status"] not in FINDING_STATUSES or not isinstance(item["summary"], str) or not item["summary"] or len(item["summary"]) > 2000:
            raise GoalFlowError("assessment finding enum/text is invalid")
    if len(finding_ids) != len(set(finding_ids)):
        raise GoalFlowError("assessment finding IDs must be unique")
    if record["verdict"] == "accept" and any(item["status"] == "open" and item["severity"] in {"blocker", "major"} for item in findings):
        raise GoalFlowError("accept verdict cannot contain open blocker or major findings")
    coverage = record["coverage"]
    if not isinstance(coverage, dict) or set(coverage) != {"run_ids", "paths"} or not isinstance(coverage["run_ids"], list) or not isinstance(coverage["paths"], list):
        raise GoalFlowError("invalid assessment coverage")
    for run_id in coverage["run_ids"]:
        require_id(run_id, "coverage run_id")
    require_unique_paths(coverage["paths"], "assessment coverage")
    if coverage["run_ids"] != sorted(set(coverage["run_ids"])) or coverage["paths"] != sorted(coverage["paths"]):
        raise GoalFlowError("assessment coverage must be sorted and unique")
    if not isinstance(record["limitations"], list) or len(record["limitations"]) > 20 or any(not isinstance(item, str) or not item or len(item) > 2000 for item in record["limitations"]):
        raise GoalFlowError("assessment limitations must be bounded strings")


def validate_approval_record(record: dict[str, Any], goal_id: str | None = None) -> None:
    keys = {"schema_version", "record_type", "goal_id", "snapshot_sha256", "sequence", "supersedes_sha256", "approver", "authority", "assurance_level", "decision", "statement", "separation_claim"}
    if not isinstance(record, dict) or set(record) != keys or record.get("schema_version") != 1 or record.get("record_type") != "goalflow_approval":
        raise GoalFlowError("invalid approval record")
    if goal_id is not None and record["goal_id"] != goal_id:
        raise GoalFlowError("approval Goal identity mismatch")
    require_id(record["goal_id"], "goal_id")
    if not HASH_RE.fullmatch(str(record["snapshot_sha256"])) or record["authority"] != "final" or record["assurance_level"] != "final_human_self_attestation" or record["decision"] not in {"approve", "reject", "revoke"} or not isinstance(record["statement"], str) or not record["statement"] or len(record["statement"]) > 4000:
        raise GoalFlowError("invalid approval binding/authority/assurance/decision")
    if not isinstance(record["sequence"], int) or isinstance(record["sequence"], bool) or record["sequence"] < 1 or (record["supersedes_sha256"] is not None and not HASH_RE.fullmatch(str(record["supersedes_sha256"]))):
        raise GoalFlowError("invalid approval order/supersedes")
    actor = record["approver"]
    if not isinstance(actor, dict) or set(actor) != {"type", "actor_id", "role", "identity_assertion"} or actor["type"] != "human" or not isinstance(actor["role"], str) or not actor["role"] or len(actor["role"]) > 128 or actor["identity_assertion"] not in IDENTITY_ASSERTIONS:
        raise GoalFlowError("invalid human approver self-attestation")
    require_id(actor["actor_id"], "approver actor_id")
    claim = record["separation_claim"]
    if not isinstance(claim, dict) or set(claim) != {"claimed_separate", "assurance_level"} or not isinstance(claim["claimed_separate"], bool) or claim["assurance_level"] != "self_attested_unverified":
        raise GoalFlowError("invalid approval separation claim")


def new_assurance_state(policy: dict[str, Any]) -> dict[str, Any]:
    validate_assurance_policy(policy)
    return {
        "policy": policy,
        "policy_sha256": sha256_bytes(canonical_bytes(policy)),
        "snapshots": [], "validations": [], "assessments": [], "approvals": [],
        "counters": {"full_assessments": 0, "targeted_reassessments": 0},
    }


def category_latest(records: list[dict[str, Any]], bindings: list[dict[str, str]], category: Any) -> dict[Any, tuple[dict[str, Any], str]]:
    latest: dict[Any, tuple[dict[str, Any], str]] = {}
    for record, binding in zip(records, bindings):
        latest[category(record)] = (record, binding["sha256"])
    return latest


def validate_ordered_supersedes(records: list[dict[str, Any]], bindings: list[dict[str, str]], category: Any, label: str) -> None:
    previous: dict[Any, str] = {}
    for index, (record, binding) in enumerate(zip(records, bindings), 1):
        key = category(record)
        if record["sequence"] != index or record["supersedes_sha256"] != previous.get(key):
            raise GoalFlowError(f"{label} sequence/supersedes relation is invalid")
        previous[key] = binding["sha256"]


def validate_assurance_relations(goal: dict[str, Any], records: dict[str, list[dict[str, Any]]]) -> None:
    assurance = goal["assurance"]
    policy = assurance["policy"]
    snapshots: dict[str, dict[str, Any]] = {}
    previous_digest: str | None = None
    for binding, snapshot in zip(assurance["snapshots"], records["snapshots"]):
        digest = binding["sha256"]
        if snapshot["policy_sha256"] != assurance["policy_sha256"] or snapshot["supersedes_snapshot_sha256"] != previous_digest:
            raise GoalFlowError("snapshot policy/lineage relation is invalid")
        snapshots[digest] = snapshot
        previous_digest = digest
    validate_ordered_supersedes(records["validations"], assurance["validations"], lambda item: (item["run_id"], item["manifest_sha256"], item["result_sha256"]), "validation")
    validate_ordered_supersedes(records["assessments"], assurance["assessments"], lambda item: (item["snapshot_sha256"], item["assessment_kind"]), "assessment")
    validate_ordered_supersedes(records["approvals"], assurance["approvals"], lambda item: item["snapshot_sha256"], "approval")
    for validation in records["validations"]:
        run = goal["runs"].get(validation["run_id"])
        if not run or validation["stage_id"] != run["stage_id"] or validation["manifest_sha256"] != run["manifest_sha256"] or validation["result_sha256"] != run["result_sha256"]:
            raise GoalFlowError("validation subject relation is invalid")
    full_count = sum(item["assessment_kind"] == "full" for item in records["assessments"])
    targeted_count = sum(item["assessment_kind"] == "targeted" for item in records["assessments"])
    if assurance["counters"] != {"full_assessments": full_count, "targeted_reassessments": targeted_count}:
        raise GoalFlowError("assessment counters do not match immutable records")
    assessment_latest = category_latest(records["assessments"], assurance["assessments"], lambda item: (item["snapshot_sha256"], item["assessment_kind"]))
    for assessment in records["assessments"]:
        snapshot = snapshots.get(assessment["snapshot_sha256"])
        if snapshot is None or assessment["assessor"]["type"] not in policy["assessment"]["assessor_types"]:
            raise GoalFlowError("assessment policy/snapshot relation is invalid")
        if policy["assessment"]["limitations_required"] and not assessment["limitations"]:
            raise GoalFlowError("assessment policy requires explicit limitations")
        if assessment["assessment_kind"] == "full":
            expected = {"run_ids": sorted(item["run_id"] for item in snapshot["runs"]), "paths": sorted(item["path"] for item in snapshot["files"])}
        else:
            parent_digest = snapshot["supersedes_snapshot_sha256"]
            parent = snapshots.get(parent_digest) if parent_digest else None
            parent_effective = assessment_latest.get((parent_digest, "full")) if parent_digest else None
            if parent is None or parent_effective is None or parent_effective[0]["verdict"] != "accept":
                raise GoalFlowError("targeted assessment lacks a currently accepted full parent")
            changed_runs, changed_paths = snapshot_delta(parent, snapshot)
            expected = {"run_ids": changed_runs, "paths": changed_paths}
        if assessment["coverage"] != expected:
            raise GoalFlowError("assessment coverage relation is invalid")
    for approval in records["approvals"]:
        if approval["snapshot_sha256"] not in snapshots:
            raise GoalFlowError("approval snapshot relation is invalid")
        actor = approval["approver"]
        settings = policy["approval"]
        if actor["type"] not in settings["approver_types"] or actor["role"] != settings["required_role"]:
            raise GoalFlowError("approval policy relation is invalid")
        if settings["require_separation_claim"] and not approval["separation_claim"]["claimed_separate"]:
            raise GoalFlowError("approval policy requires an explicit unverified separation claim")


def accepted_validator_proves(goal: dict[str, Any], subject: dict[str, Any], runtime: Runtime) -> bool:
    """Legacy-v1 compatibility proof; actor strings are not an identity guarantee."""
    validator_id = subject.get("accepted_by_validator_run_id")
    validator = goal["runs"].get(validator_id)
    if (
        not isinstance(validator_id, str)
        or not isinstance(validator, dict)
        or validator_id == subject.get("run_id")
        or validator.get("profile") != "Validator"
        or validator.get("status") != "succeeded"
        or validator.get("verifies_run_id") != subject.get("run_id")
        or not validator.get("actor_id")
        or validator.get("actor_id") == subject.get("actor_id")
        or subject.get("status") != "succeeded"
        or subject.get("accepted_verdict") != "accept"
    ):
        return False
    try:
        result = run_result(validator, runtime)
    except GoalFlowError:
        return False
    checks = result.get("checks", [])
    return (
        result.get("status") == "succeeded"
        and result.get("verdict") == "accept"
        and result.get("verifies_run_id") == subject.get("run_id")
        and bool(checks)
        and all(check.get("status") == "passed" and check.get("exit_code") == 0 for check in checks)
    )


def has_accepted_validator(goal: dict[str, Any], stage: dict[str, Any], runtime: Runtime) -> bool:
    for validator_id in stage.get("run_ids", []):
        validator = goal["runs"].get(validator_id)
        if not isinstance(validator, dict):
            continue
        subject = goal["runs"].get(validator.get("verifies_run_id"))
        if isinstance(subject, dict) and subject.get("accepted_by_validator_run_id") == validator_id and accepted_validator_proves(goal, subject, runtime):
            return True
    return False


def secure_reuse_input_observation(root: Path, raw: str, *, max_bytes: int) -> dict[str, Any]:
    """Observe an input while rejecting case-fold aliases before following any component."""
    relative = enforce_scoped_path_policy(raw)
    parts = PurePosixPath(relative).parts
    directory_descriptors: list[int] = []
    descriptor: int | None = None
    try:
        root_observed = os.lstat(root)
        if stat.S_ISLNK(root_observed.st_mode) or is_reparse_stat(root_observed) or not stat.S_ISDIR(root_observed.st_mode):
            raise GoalFlowError(f"observation root must be a non-reparse directory: {root}")
        if (
            not hasattr(os, "O_NOFOLLOW")
            or os.open not in getattr(os, "supports_dir_fd", set())
            or os.stat not in getattr(os, "supports_dir_fd", set())
            or os.stat not in getattr(os, "supports_follow_symlinks", set())
            or os.listdir not in getattr(os, "supports_fd", set())
        ):
            raise GoalFlowError("platform lacks secure descriptor traversal for input observation")
        directory_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
        file_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | os.O_NOFOLLOW
        current = os.open(root, directory_flags)
        directory_descriptors.append(current)
        opened_root = os.fstat(current)
        if not stat.S_ISDIR(opened_root.st_mode) or is_reparse_stat(opened_root):
            raise GoalFlowError(f"observation root must be a non-reparse directory: {root}")
        for index, part in enumerate(parts):
            aliases = [name for name in os.listdir(current) if name.casefold() == part.casefold()]
            if aliases != [part]:
                raise GoalFlowError(f"input path is missing or has a case alias: {relative}")
            observed = os.stat(part, dir_fd=current, follow_symlinks=False)
            if stat.S_ISLNK(observed.st_mode) or is_reparse_stat(observed):
                raise GoalFlowError(f"symlink/reparse paths are forbidden: {relative}")
            if index < len(parts) - 1:
                if not stat.S_ISDIR(observed.st_mode):
                    raise GoalFlowError(f"input path ancestor is not a regular directory: {relative}")
                current = os.open(part, directory_flags, dir_fd=current)
                opened_directory = os.fstat(current)
                if not stat.S_ISDIR(opened_directory.st_mode) or is_reparse_stat(opened_directory):
                    raise GoalFlowError(f"input path ancestor is not a regular directory: {relative}")
                directory_descriptors.append(current)
            else:
                descriptor = os.open(part, file_flags, dir_fd=current)
        if descriptor is None:
            raise GoalFlowError("input path is empty")
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or is_reparse_stat(before):
            raise GoalFlowError(f"scoped path is not a regular non-reparse file: {relative}")
        if before.st_size > max_bytes:
            raise GoalFlowError(f"scoped file exceeds {max_bytes} bytes: {relative}")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(descriptor, min(1024 * 1024, max_bytes + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise GoalFlowError(f"scoped file exceeds {max_bytes} bytes: {relative}")
            digest.update(chunk)
        after = os.fstat(descriptor)
        if total != before.st_size or not same_file_observation(before, after):
            raise GoalFlowError(f"file changed while being observed: {relative}")
        return {"path": relative, "sha256": digest.hexdigest(), "bytes": total}
    except GoalFlowError:
        raise
    except OSError as exc:
        raise GoalFlowError(f"unable to securely observe input {relative}: {exc}") from exc
    finally:
        if descriptor is not None:
            with contextlib.suppress(OSError):
                os.close(descriptor)
        for directory_descriptor in reversed(directory_descriptors):
            with contextlib.suppress(OSError):
                os.close(directory_descriptor)


def input_reference_value(manifest: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "record_type": INPUT_REFERENCE_RECORD_TYPE,
        "project_root_identity": manifest["project_root_identity"],
        "path": item["path"],
        "sha256": item["sha256"],
        "bytes": item["bytes"],
    }


def load_input_reference(runtime: Runtime, manifest: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    binding = item.get("locator")
    validate_input_binding(binding)
    reference = runtime.bound_object(binding["ref"], binding["sha256"])
    validate_input_reference(reference)
    expected = input_reference_value(manifest, item)
    if reference != expected:
        if reference.get("path", "").casefold() == str(item.get("path", "")).casefold():
            raise GoalFlowError("aliased input reference path is forbidden")
        raise GoalFlowError("input reference path/content/project identity drift")
    return reference


def verify_manifest_input_references(runtime: Runtime, manifest: dict[str, Any], *, observe_files: bool) -> None:
    seen_references: set[str] = set()
    maximum = min(MAX_SINGLE_SCOPED_FILE_BYTES, manifest["limits"]["max_total_bytes"])
    for item in manifest["inputs"]:
        reference = load_input_reference(runtime, manifest, item)
        ref = item["locator"]["ref"]
        if ref in seen_references:
            raise GoalFlowError("aliased content-addressed input reference is forbidden")
        seen_references.add(ref)
        if observe_files:
            observed = secure_reuse_input_observation(runtime.root, item["path"], max_bytes=maximum)
            if observed["bytes"] != reference["bytes"] or observed["sha256"] != reference["sha256"]:
                raise GoalFlowError(f"reused input drifted: {item['path']}")


def prepare_manifest_input_bindings(runtime: Runtime, manifest: dict[str, Any], profile: str) -> dict[str, Any]:
    """Bind each current input to an immutable object and attach bounded preparation telemetry."""
    validate_manifest(manifest)
    if profile not in AGENT_PROFILES:
        raise GoalFlowError("invalid telemetry model assignment")
    declared_context = declared_context_exception(manifest["context_exception"])
    maximum = min(MAX_SINGLE_SCOPED_FILE_BYTES, manifest["limits"]["max_total_bytes"])
    started = time.monotonic_ns()
    seen_references: set[str] = set()
    unique_content: set[str] = set()
    unique_bytes = 0
    reused_bytes = 0
    for item in manifest["inputs"]:
        observed = secure_reuse_input_observation(runtime.root, item["path"], max_bytes=maximum)
        if observed["bytes"] != item["bytes"] or observed["sha256"] != item["sha256"]:
            raise GoalFlowError(f"Run Manifest input drift: {item['path']}")
        binding = item.get("locator")
        if binding is None:
            reference = input_reference_value(manifest, item)
            validate_input_reference(reference)
            ref, digest = runtime.object_write(reference)
            reuse = "created"
        else:
            reference = load_input_reference(runtime, manifest, item)
            ref, digest = binding["ref"], binding["sha256"]
            reuse = "reused"
            reused_bytes += item["bytes"]
        if ref in seen_references:
            raise GoalFlowError("aliased content-addressed input reference is forbidden")
        seen_references.add(ref)
        item["locator"] = {
            "schema_version": 1,
            "record_type": INPUT_BINDING_RECORD_TYPE,
            "ref": ref,
            "sha256": digest,
            "reuse": reuse,
        }
        if item["sha256"] not in unique_content:
            unique_content.add(item["sha256"])
            unique_bytes += item["bytes"]
    elapsed = max(0, time.monotonic_ns() - started)
    telemetry = {
        "schema_version": 1,
        "record_type": RUN_TELEMETRY_RECORD_TYPE,
        "metrics": {
            "input_file_count": telemetry_metric(len(manifest["inputs"]), "measured"),
            "input_observation_count": telemetry_metric(len(manifest["inputs"]), "measured"),
            "input_observation_elapsed_ns": telemetry_metric(elapsed, "measured"),
            "semantic_total_bytes": telemetry_metric(sum(item["bytes"] for item in manifest["inputs"]), "measured"),
            "semantic_unique_bytes": telemetry_metric(unique_bytes, "measured"),
            "semantic_reused_bytes": telemetry_metric(reused_bytes, "measured"),
            "model_assignment": telemetry_metric(profile, "declared"),
            "model_quality": telemetry_metric(None, "unavailable"),
            "quota": telemetry_metric(None, "unavailable"),
            "cost": telemetry_metric(None, "unavailable"),
            "service_latency": telemetry_metric(None, "unavailable"),
        },
    }
    validate_run_telemetry(telemetry)
    manifest["context_exception"] = {
        TELEMETRY_DECLARED_CONTEXT_KEY: declared_context,
        TELEMETRY_ENVELOPE_KEY: telemetry,
    }
    validate_manifest(manifest)
    return telemetry


def manifest_input_drift(root: Path, manifest: dict[str, Any]) -> list[str]:
    drift: list[str] = []
    for item in manifest["inputs"]:
        observed = secure_file_observation(root, item["path"], max_bytes=min(MAX_SINGLE_SCOPED_FILE_BYTES, manifest["limits"]["max_total_bytes"]))
        if observed["bytes"] != item["bytes"] or observed["sha256"] != item["sha256"]:
            drift.append(item["path"])
    return drift


def assurance_bind(value: dict[str, Any], runtime: Runtime) -> dict[str, str]:
    ref, digest = runtime.object_write(value)
    return {"ref": ref, "sha256": digest}


def assurance_objects(goal: dict[str, Any], runtime: Runtime, collection: str) -> list[dict[str, Any]]:
    return [runtime.bound_object(item["ref"], item["sha256"]) for item in goal["assurance"][collection]]


def run_manifest(run: dict[str, Any], runtime: Runtime) -> dict[str, Any]:
    manifest = runtime.bound_object(run["manifest_ref"], run["manifest_sha256"])
    validate_manifest(manifest, allow_legacy_context_exception=True)
    verify_manifest_input_references(runtime, manifest, observe_files=False)
    return manifest


def run_result(run: dict[str, Any], runtime: Runtime) -> dict[str, Any]:
    if not run.get("result_ref") or not run.get("result_sha256"):
        raise GoalFlowError(f"Run lacks a bound result: {run['run_id']}")
    result = runtime.bound_object(run["result_ref"], run["result_sha256"], max_bytes=MAX_RESULT_BYTES)
    validate_result(result, expected=(run["goal_id"], run["stage_id"], run["run_id"]))
    return result


def run_scope_paths(manifest: dict[str, Any], result: dict[str, Any], policy: dict[str, Any]) -> list[str]:
    paths = [item["path"] for item in manifest["inputs"]]
    paths.extend(item["path"] for item in manifest["outputs"] if item["kind"] == "project_deliverable" or policy["coverage"]["include_declared_run_artifacts"])
    if policy["coverage"]["include_claimed_artifacts"]:
        paths.extend(result.get("artifacts", []))
    unique: dict[str, str] = {}
    for raw in paths:
        relative = enforce_scoped_path_policy(raw)
        folded = relative.casefold()
        if folded in unique and unique[folded] != relative:
            raise GoalFlowError("Run assurance scope contains a case-insensitive path alias")
        unique[folded] = relative
    return sorted(unique.values())


def observed_file(root: Path, raw: str, sources: list[str], roles: list[str]) -> dict[str, Any]:
    item = secure_file_observation(root, raw)
    item["sources"] = sorted(set(sources))
    item["roles"] = sorted(set(roles))
    return item


def latest_delivery_scope(goal: dict[str, Any], runtime: Runtime) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Derive the authoritative latest delivery scope, including inputs and policy-selected artifacts."""
    policy = goal["assurance"]["policy"]
    ordered_runs: list[tuple[int, int, dict[str, Any], dict[str, Any]]] = []
    for stage_index, stage_id in enumerate(goal["stage_order"]):
        stage = goal["stages"][stage_id]
        for run_index, run_id in enumerate(stage.get("run_ids", [])):
            run = goal["runs"][run_id]
            manifest = run_manifest(run, runtime)
            if any(item["kind"] == "project_deliverable" for item in manifest["outputs"]):
                ordered_runs.append((stage_index, run_index, run, manifest))
    latest: dict[str, tuple[int, int, dict[str, Any], dict[str, Any]]] = {}
    folded_deliverables: dict[str, str] = {}
    for candidate in ordered_runs:
        for item in candidate[3]["outputs"]:
            if item["kind"] == "project_deliverable":
                folded = item["path"].casefold()
                prior = folded_deliverables.get(folded)
                if prior is not None and prior != item["path"]:
                    raise GoalFlowError("project deliverables contain a case alias")
                folded_deliverables[folded] = item["path"]
                latest[item["path"]] = candidate
    if not latest:
        raise GoalFlowError("assured Goal snapshot requires at least one declared project deliverable")
    selected = {candidate[2]["run_id"]: candidate for candidate in latest.values()}
    run_bindings: list[dict[str, Any]] = []
    file_metadata: dict[str, dict[str, Any]] = {}
    folded_paths: dict[str, str] = {}

    def add_file(path: str, run_id: str, role: str) -> None:
        relative = enforce_scoped_path_policy(path)
        folded = relative.casefold()
        prior = folded_paths.get(folded)
        if prior is not None and prior != relative:
            raise GoalFlowError("snapshot scope contains a case-insensitive path alias")
        folded_paths[folded] = relative
        metadata = file_metadata.setdefault(relative, {"sources": set(), "roles": set()})
        metadata["sources"].add(run_id)
        metadata["roles"].add(role)

    for run_id in sorted(selected):
        _, _, run, manifest = selected[run_id]
        if run["status"] != "succeeded":
            raise GoalFlowError(f"latest delivery Run is not succeeded: {run_id}")
        result = run_result(run, runtime)
        run_bindings.append({
            "run_id": run_id, "stage_id": run["stage_id"],
            "manifest_ref": run["manifest_ref"], "manifest_sha256": run["manifest_sha256"],
            "result_ref": run["result_ref"], "result_sha256": run["result_sha256"],
        })
        output_paths = {item["path"] for item in manifest["outputs"]}
        for item in manifest["inputs"]:
            add_file(item["path"], run_id, "manifest_input")
            if item["path"] not in output_paths:
                observed = secure_file_observation(runtime.root, item["path"], max_bytes=min(MAX_SINGLE_SCOPED_FILE_BYTES, manifest["limits"]["max_total_bytes"]))
                if observed["sha256"] != item["sha256"] or observed["bytes"] != item["bytes"]:
                    raise GoalFlowError(f"manifest input drifted before snapshot: {item['path']}")
        current_deliverables = {path for path, candidate in latest.items() if candidate[2]["run_id"] == run_id}
        for item in manifest["outputs"]:
            if item["kind"] == "project_deliverable" and item["path"] in current_deliverables:
                add_file(item["path"], run_id, "project_deliverable")
            elif item["kind"] == "run_artifact" and policy["coverage"]["include_declared_run_artifacts"]:
                add_file(item["path"], run_id, "run_artifact")
        if policy["coverage"]["include_claimed_artifacts"]:
            for raw in result.get("artifacts", []):
                add_file(raw, run_id, "claimed_artifact")
    if len(file_metadata) > 100:
        raise GoalFlowError("snapshot file count exceeds 100")
    files = [observed_file(runtime.root, path, sorted(meta["sources"]), sorted(meta["roles"])) for path, meta in sorted(file_metadata.items())]
    if not files or sum(item["bytes"] for item in files) > MAX_TOTAL_SNAPSHOT_BYTES:
        raise GoalFlowError("assured Goal snapshot is empty or exceeds total byte limit")
    return run_bindings, files


def latest_validation(goal: dict[str, Any], runtime: Runtime, run_binding: dict[str, Any]) -> dict[str, Any] | None:
    matches = [item for item in assurance_objects(goal, runtime, "validations") if (item["run_id"], item["manifest_sha256"], item["result_sha256"]) == (run_binding["run_id"], run_binding["manifest_sha256"], run_binding["result_sha256"])]
    return matches[-1] if matches else None


def validation_for_run(goal: dict[str, Any], run_binding: dict[str, Any], runtime: Runtime, *, recheck_evidence: bool = True) -> bool:
    record = latest_validation(goal, runtime, run_binding)
    if record is None:
        return False
    validate_validation_record(record, goal["goal_id"])
    policy = goal["assurance"]["policy"]["validation"]
    if record["execution_method"] == "self_attested" and not policy["allow_self_attested"]:
        return False
    if any(check["status"] != "passed" for check in record["checks"]):
        return False
    if recheck_evidence:
        for check in record["checks"]:
            for evidence in check["evidence"]:
                try:
                    observed = secure_file_observation(runtime.root, evidence["path"])
                except GoalFlowError:
                    return False
                if observed["bytes"] != evidence["bytes"] or observed["sha256"] != evidence["sha256"]:
                    return False
    return True


def snapshot_content_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Canonical content identity excludes only append-lineage metadata."""
    return {key: snapshot[key] for key in ("schema_version", "record_type", "goal_id", "policy_sha256", "runs", "files", "limits")}


def build_goal_snapshot(goal: dict[str, Any], runtime: Runtime) -> dict[str, Any]:
    assurance = goal["assurance"]
    runs, files = latest_delivery_scope(goal, runtime)
    if assurance["policy"]["validation"]["required"]:
        missing = [item["run_id"] for item in runs if not validation_for_run(goal, item, runtime)]
        if missing:
            raise GoalFlowError(f"snapshot Runs lack current passing tool validation: {missing}")
    parent = assurance["snapshots"][-1]["sha256"] if assurance["snapshots"] else None
    snapshot = {
        "schema_version": 1, "record_type": "goalflow_goal_snapshot", "goal_id": goal["goal_id"],
        "policy_sha256": assurance["policy_sha256"], "supersedes_snapshot_sha256": parent,
        "runs": runs, "files": files,
        "limits": {"max_files": 100, "max_single_file_bytes": MAX_SINGLE_SCOPED_FILE_BYTES, "max_total_bytes": MAX_TOTAL_SNAPSHOT_BYTES},
    }
    validate_goal_snapshot(snapshot, goal["goal_id"])
    if assurance["snapshots"]:
        previous_binding = assurance["snapshots"][-1]
        previous = runtime.bound_object(previous_binding["ref"], previous_binding["sha256"])
        validate_goal_snapshot(previous, goal["goal_id"])
        if canonical_bytes(snapshot_content_payload(previous)) == canonical_bytes(snapshot_content_payload(snapshot)):
            raise GoalFlowError("successor snapshot has no substantive Run/file/object scope change")
    return snapshot


def current_snapshot(goal: dict[str, Any], runtime: Runtime) -> tuple[dict[str, Any], str]:
    bindings = goal["assurance"]["snapshots"]
    if not bindings:
        raise GoalFlowError("assessment/approval/completion requires an explicit Goal snapshot")
    binding = bindings[-1]
    snapshot = runtime.bound_object(binding["ref"], binding["sha256"])
    validate_goal_snapshot(snapshot, goal["goal_id"])
    return snapshot, binding["sha256"]


def reverify_snapshot(goal: dict[str, Any], snapshot: dict[str, Any], digest: str, runtime: Runtime) -> None:
    if sha256_bytes(canonical_bytes(snapshot)) != digest or snapshot["policy_sha256"] != goal["assurance"]["policy_sha256"]:
        raise GoalFlowError("Goal snapshot identity/policy mismatch")
    expected_runs, expected_files = latest_delivery_scope(goal, runtime)
    if snapshot["runs"] != expected_runs:
        raise GoalFlowError("Goal delivery Run scope changed; rebuild snapshot")
    if snapshot["files"] != expected_files:
        raise GoalFlowError("Goal snapshot files changed; rebuild and reassess")
    for item in snapshot["runs"]:
        runtime.bound_object(item["manifest_ref"], item["manifest_sha256"])
        runtime.bound_object(item["result_ref"], item["result_sha256"], max_bytes=MAX_RESULT_BYTES)
    if goal["assurance"]["policy"]["validation"]["required"]:
        missing = [item["run_id"] for item in snapshot["runs"] if not validation_for_run(goal, item, runtime)]
        if missing:
            raise GoalFlowError(f"snapshot validation missing, superseded, non-tool, failed, or evidence drifted: {missing}")


def snapshot_delta(previous: dict[str, Any], current: dict[str, Any]) -> tuple[list[str], list[str]]:
    previous_files = {item["path"]: (item["sha256"], item["bytes"], item["sources"], item["roles"]) for item in previous["files"]}
    current_files = {item["path"]: (item["sha256"], item["bytes"], item["sources"], item["roles"]) for item in current["files"]}
    changed_paths = sorted(path for path in set(previous_files) | set(current_files) if previous_files.get(path) != current_files.get(path))
    previous_runs = {item["run_id"]: (item["manifest_sha256"], item["result_sha256"]) for item in previous["runs"]}
    current_runs = {item["run_id"]: (item["manifest_sha256"], item["result_sha256"]) for item in current["runs"]}
    changed_runs = sorted(run_id for run_id in set(previous_runs) | set(current_runs) if previous_runs.get(run_id) != current_runs.get(run_id))
    return changed_runs, changed_paths


def effective_assessment_kind(goal: dict[str, Any], runtime: Runtime, snapshot_digest: str, kind: str) -> dict[str, Any] | None:
    records = [item for item in assurance_objects(goal, runtime, "assessments") if item["snapshot_sha256"] == snapshot_digest and item["assessment_kind"] == kind]
    return records[-1] if records else None


def effective_assessment(goal: dict[str, Any], runtime: Runtime, snapshot_digest: str) -> dict[str, Any] | None:
    latest = [item for kind in sorted(ASSESSMENT_KINDS) if (item := effective_assessment_kind(goal, runtime, snapshot_digest, kind)) is not None]
    accepted = [item for item in latest if item["verdict"] == "accept"]
    return max(accepted, key=lambda item: item["sequence"]) if accepted else None


def effective_approval(goal: dict[str, Any], runtime: Runtime, snapshot_digest: str) -> dict[str, Any] | None:
    records = [item for item in assurance_objects(goal, runtime, "approvals") if item["snapshot_sha256"] == snapshot_digest]
    return records[-1] if records else None


def assurance_completion_gate(goal: dict[str, Any], runtime: Runtime) -> None:
    snapshot, digest = current_snapshot(goal, runtime)
    reverify_snapshot(goal, snapshot, digest, runtime)
    policy = goal["assurance"]["policy"]
    assessment = effective_assessment(goal, runtime, digest)
    if policy["assessment"]["required"] and assessment is None:
        raise GoalFlowError("Goal completion requires a current accepted assessment of the current snapshot")
    approval = effective_approval(goal, runtime, digest)
    if policy["approval"]["required"] and (approval is None or approval["decision"] != "approve"):
        raise GoalFlowError("Goal completion requires the latest final self-attestation to approve the current snapshot")


def accepted_outputs(goal: dict[str, Any], runtime: Runtime) -> list[dict[str, Any]]:
    """Return accepted project deliverables from the authoritative v2 snapshot or legacy acceptance."""
    entries: list[dict[str, Any]] = []
    if goal.get("assurance") is not None:
        assurance_completion_gate(goal, runtime)
        snapshot, _ = current_snapshot(goal, runtime)
        for item in snapshot["files"]:
            if "project_deliverable" not in item["roles"]:
                continue
            entries.append({
                "goal_id": goal["goal_id"],
                "path": item["path"],
                "sha256": item["sha256"],
                "bytes": item["bytes"],
            })
    else:
        for stage_id in goal["stage_order"]:
            stage = goal["stages"][stage_id]
            for run_id in stage["run_ids"]:
                run = goal["runs"][run_id]
                if not accepted_validator_proves(goal, run, runtime):
                    continue
                manifest = run_manifest(run, runtime)
                for item in manifest["outputs"]:
                    if item["kind"] == "project_deliverable":
                        entries.append({
                            "goal_id": goal["goal_id"],
                            "stage_id": stage_id,
                            "run_id": run_id,
                            "path": item["path"],
                        })
    if len(entries) > MAX_VIEW_ENTRIES:
        raise GoalFlowError(f"accepted output view exceeds {MAX_VIEW_ENTRIES} entries")
    return sorted(entries, key=lambda item: (item.get("stage_id", ""), item.get("run_id", ""), item["path"]))


def paginated_outputs(
    goal_id: str,
    goal_status: str,
    entries: list[dict[str, Any]],
    *,
    offset: int,
    limit: int,
    expected_view_digest: str | None = None,
) -> dict[str, Any]:
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise GoalFlowError("outputs offset must be a nonnegative integer")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_VIEW_ENTRIES:
        raise GoalFlowError(f"outputs limit must be between 1 and {MAX_VIEW_ENTRIES}")
    total = len(entries)
    if offset > total:
        raise GoalFlowError(f"outputs offset {offset} exceeds total {total}")
    view_digest = sha256_bytes(canonical_bytes({
        "goal_id": goal_id,
        "goal_status": goal_status,
        "outputs": entries,
    }))
    if expected_view_digest is not None and (not isinstance(expected_view_digest, str) or not HASH_RE.fullmatch(expected_view_digest)):
        raise GoalFlowError("outputs view digest must be a lowercase SHA-256")
    if offset > 0 and expected_view_digest is None:
        raise GoalFlowError("outputs pages after offset 0 require --view-digest from the previous page")
    if expected_view_digest is not None and expected_view_digest != view_digest:
        raise GoalFlowError("accepted outputs view changed; restart pagination at offset 0")

    page: list[dict[str, Any]] = []

    def envelope(items: list[dict[str, Any]]) -> dict[str, Any]:
        next_offset = offset + len(items)
        has_more = next_offset < total
        return {
            "schema_version": 1,
            "record_type": "goalflow_outputs",
            "goal_id": goal_id,
            "goal_status": goal_status,
            "total": total,
            "offset": offset,
            "count": len(items),
            "limit": limit,
            "view_digest": view_digest,
            "has_more": has_more,
            "next_offset": next_offset if has_more else None,
            "outputs": items,
        }

    for entry in entries[offset:offset + limit]:
        candidate = [*page, entry]
        if len(canonical_bytes(envelope(candidate))) > MAX_OUTPUT_PAGE_BYTES:
            break
        page = candidate
    if offset < total and not page:
        raise GoalFlowError("one accepted output entry exceeds the bounded page size")
    return bounded_view(envelope(page), label="accepted outputs page", maximum=MAX_OUTPUT_PAGE_BYTES)


def classify_legacy_snapshot(snapshot: dict[str, Any]) -> str:
    """Return completed, quiescence_required, or refuse; never infer safety."""
    if not isinstance(snapshot, dict) or not snapshot.get("inventory_complete"):
        return "refuse"
    if snapshot.get("read_uncertain") or snapshot.get("drift"):
        return "refuse"
    if snapshot.get("control_lock") not in (None, False, "absent"):
        return "refuse"
    if snapshot.get("repository_writer_lock") not in (None, False, "absent"):
        return "refuse"
    runs = snapshot.get("referenced_runs")
    if not isinstance(runs, list) or any(not isinstance(run, dict) for run in runs):
        return "refuse"
    if any(run.get("status") == "running" or run.get("actor_state") in {"active", "unknown"} for run in runs):
        return "refuse"
    if snapshot.get("task_status") in {"completed", "cancelled", "archived", "empty"}:
        if snapshot.get("active_stage") is None and not runs and not snapshot.get("pending_acceptance"):
            return "completed"
        return "refuse"
    if snapshot.get("task_status") in {"active", "blocked"}:
        if snapshot.get("all_known_mutators_stopped") is True and snapshot.get("mutator_inventory"):
            return "quiescence_required"
    return "refuse"


def snapshot_observation(root: Path, entries: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    if not isinstance(entries, list) or len(entries) > 100:
        raise GoalFlowError("migration snapshot source count is invalid or unbounded")
    raw_paths = [entry.get("path", "") for entry in entries if isinstance(entry, dict)]
    if len(raw_paths) != len(entries):
        raise GoalFlowError("migration snapshot entries must be objects")
    require_unique_paths(raw_paths, "migration snapshot")
    observed = [secure_migration_read(root, path)[0] for path in sorted(raw_paths)]
    if sum(item["bytes"] for item in observed) > MAX_TOTAL_SNAPSHOT_BYTES:
        raise GoalFlowError("migration snapshot exceeds total byte limit")
    content_binding = [{key: item[key] for key in ("path", "sha256", "bytes")} for item in observed]
    return observed, sha256_bytes(canonical_bytes(content_binding))


def migration_fault(barrier: str) -> None:
    """No-op seam patched by end-to-end fault-injection tests at real mutation barriers."""
    return None


def migration_staged_path(staging: Path, raw: str) -> Path:
    return staging / "migration" / "legacy" / PurePosixPath(enforce_scoped_path_policy(raw))


def verify_staged_migration_sources(root: Path, staging: Path, sources: list[dict[str, Any]]) -> None:
    if not isinstance(sources, list) or len(sources) > 100:
        raise GoalFlowError("staged migration sources are invalid or unbounded")
    paths = [item.get("path", "") for item in sources if isinstance(item, dict)]
    if len(paths) != len(sources):
        raise GoalFlowError("staged migration sources must be objects")
    require_unique_paths(paths, "staged migration source")
    for source in sources:
        if set(source) != {"path", "sha256", "bytes", "device", "inode", "mtime_ns"}:
            raise GoalFlowError("staged migration source binding is incomplete")
        destination = migration_staged_path(staging, source["path"])
        relative = destination.relative_to(root).as_posix()
        copied, _ = secure_migration_read(root, relative)
        if copied["sha256"] != source["sha256"] or copied["bytes"] != source["bytes"]:
            raise GoalFlowError(f"staged migration copy does not match H1: {source['path']}")


def migration_cutover_entries(plan: dict[str, Any], sources: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    checkpoint = enforce_scoped_path_policy(plan.get("legacy_checkpoint", ""))
    routes = plan.get("routing", [])
    if not isinstance(routes, list) or len(routes) > 100:
        raise GoalFlowError("migration routing inventory is invalid or unbounded")
    normalized: list[dict[str, Any]] = []
    for route in routes:
        if not isinstance(route, dict) or set(route) != {"path", "before_sha256", "after_text"}:
            raise GoalFlowError("migration routing entry is incomplete or unknown")
        path = enforce_scoped_path_policy(route["path"])
        if not HASH_RE.fullmatch(str(route["before_sha256"])) or not isinstance(route["after_text"], str):
            raise GoalFlowError("migration routing hashes/text are invalid")
        replacement = route["after_text"].encode("utf-8")
        if len(replacement) > MAX_SINGLE_SCOPED_FILE_BYTES:
            raise GoalFlowError("migration routing replacement is unbounded")
        normalized.append({**route, "path": path, "after_bytes": replacement})
    all_paths = [checkpoint, *(item["path"] for item in normalized)]
    require_unique_paths(all_paths, "migration cutover")
    source_paths = {item.get("path") for item in sources}
    if any(path not in source_paths for path in all_paths):
        raise GoalFlowError("checkpoint and routing files must be included in the H1 snapshot")
    return checkpoint, sorted(normalized, key=lambda item: item["path"])


def migration_write_journal(staging: Path, journal: dict[str, Any], phase: str) -> None:
    updated = dict(journal)
    updated["phase"] = phase
    atomic_json(staging / "migration" / "cutover-journal.json", updated)
    journal.clear()
    journal.update(updated)


def migration_restore_originals(root: Path, staging: Path, sources: list[dict[str, Any]], paths: list[str]) -> list[dict[str, Any]]:
    by_path = {item["path"]: item for item in sources}
    for raw in reversed(paths):
        source = by_path[raw]
        backup = migration_staged_path(staging, raw)
        backup_observed, data = secure_migration_read(root, backup.relative_to(root).as_posix())
        if backup_observed["sha256"] != source["sha256"] or backup_observed["bytes"] != source["bytes"]:
            raise GoalFlowError(f"migration recovery backup does not match H1: {raw}")
        atomic_write(root / PurePosixPath(raw), data)
        restored, _ = secure_migration_read(root, raw)
        if restored["sha256"] != source["sha256"] or restored["bytes"] != source["bytes"]:
            raise GoalFlowError(f"migration recovery failed to restore exact bytes: {raw}")
    refreshed, _ = snapshot_observation(root, [{"path": item["path"]} for item in sources])
    return refreshed


def migration_recover_interrupted(root: Path, staging: Path, plan: dict[str, Any]) -> None:
    journal_path = staging / "migration" / "cutover-journal.json"
    try:
        os.lstat(journal_path)
    except FileNotFoundError:
        return
    secure_path_components(root, journal_path, expect_directory=False)
    journal = read_json(journal_path)
    expected_plan = sha256_bytes(canonical_bytes(plan))
    if journal.get("record_type") != "goalflow_cutover_journal" or journal.get("migration_id") != plan.get("migration_id") or journal.get("plan_sha256") != expected_plan:
        raise GoalFlowError("stale or mismatched migration cutover journal")
    if journal.get("phase") in {"prepared", "rolled_back"}:
        return
    manifest_path = staging / "migration" / "import-manifest.json"
    manifest = read_json(manifest_path)
    sources = manifest.get("sources")
    checkpoint, routes = migration_cutover_entries(plan, sources)
    refreshed = migration_restore_originals(root, staging, sources, [checkpoint, *(item["path"] for item in routes)])
    manifest["sources"] = refreshed
    atomic_json(manifest_path, manifest)
    atomic_json(staging / "state.json", empty_runtime(root, f"migrated-{plan['migration_id']}"))
    migration_write_journal(staging, journal, "rolled_back")


def build_quiescence_attestation(plan: dict[str, Any], snapshot: dict[str, Any], inventory: dict[str, Any], labels: list[str]) -> dict[str, Any]:
    classification = classify_legacy_snapshot(snapshot)
    if classification == "refuse":
        raise GoalFlowError("legacy snapshot is active, uncertain, locked, or incomplete")
    if not labels:
        raise GoalFlowError("at least one stopped-session label is required")
    return {
        "schema_version": 1,
        "record_type": "goalflow_legacy_quiescence_attestation",
        "migration_id": plan["migration_id"],
        "plan_sha256": sha256_bytes(canonical_bytes(plan)),
        "project_root_identity": plan["project_root_identity"],
        "snapshot_class": "completed" if classification == "completed" else "explicitly_quiesced",
        "legacy_snapshot_sha256": plan["legacy_snapshot_sha256"],
        "mutator_inventory_sha256": sha256_bytes(canonical_bytes(inventory)),
        "stopped_session_ids_or_user_labels": sorted(set(labels)),
        "assertions": {
            "all_known_legacy_sessions_stopped": True,
            "no_legacy_session_will_restart_until_cutover_result": True,
            "no_legacy_control_or_project_writer_is_active": True,
            "exclusive_migration_window_established": True,
            "unaware_stale_session_cannot_be_mechanically_fenced": True,
            "residual_race_risk_accepted": True,
        },
    }


def race_outcome(family: str, barrier: str, *, writer_slot: bool = False) -> dict[str, Any]:
    """Deterministic oracle used by mandatory, no-skip adversarial tests."""
    if family == "cutover":
        if barrier not in MIGRATION_BARRIERS:
            raise GoalFlowError("unknown cutover race barrier")
        if barrier == "before_h1":
            return {"authority": "legacy", "publication": "bind_or_refuse", "violation": False}
        if barrier in {"after_h1_before_h2", "during_h2"}:
            return {"authority": "legacy", "publication": "drift_before_commit", "violation": True}
        if barrier == "after_h2_before_tombstone":
            return {"authority": "none", "publication": "quiescence_violation_after_H2", "violation": True}
        if barrier == "after_tombstone_before_runtime":
            return {"authority": "none", "publication": "blocked", "violation": True}
        return {"authority": "goalflow", "publication": "incident_block", "violation": True}
    if family == "transaction":
        if barrier not in TRANSACTION_BARRIERS:
            raise GoalFlowError("unknown transaction race barrier")
        if barrier in {"before_mutex", "after_mutex", "after_candidate", "before_root_replace"}:
            return {"authority": "goalflow", "publication": "unchanged_blocked", "writer_slot_preserved": writer_slot}
        return {"authority": "goalflow", "publication": "commit_then_incident", "writer_slot_preserved": writer_slot}
    if family == "executor":
        if barrier not in EXECUTOR_BARRIERS:
            raise GoalFlowError("unknown Executor race barrier")
        return {"authority": "goalflow", "publication": "reject_success", "writer_slot_preserved": True, "physical_write_prevented": False}
    raise GoalFlowError("unknown race family")


def command_init(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_root).resolve(strict=True)
    runtime = root / ".codex-runtime"
    if args.init_action == "plan":
        require_no_legacy_authority(root)
        try:
            os.lstat(runtime)
        except FileNotFoundError:
            secure_path_components(root, runtime, allow_missing=True)
        else:
            raise GoalFlowError("runtime already exists or is a symlink/junction/reparse point")
        state = empty_runtime(root, args.runtime_id)
        plan = {
            "schema_version": 1, "record_type": "goalflow_init_plan",
            "project_root_identity": project_identity(root), "target": ".codex-runtime",
            "state": state,
        }
        plan["plan_sha256"] = sha256_bytes(canonical_bytes(plan))
        return plan
    plan = read_json(Path(args.plan).resolve(strict=True))
    supplied = plan.pop("plan_sha256", None)
    computed = sha256_bytes(canonical_bytes(plan))
    if supplied != computed or args.confirm_sha != computed:
        raise GoalFlowError("initialization plan confirmation mismatch")
    require_no_legacy_authority(root)
    try:
        os.lstat(runtime)
    except FileNotFoundError:
        secure_path_components(root, runtime, allow_missing=True)
    else:
        raise GoalFlowError("refusing existing runtime symlink/junction/reparse target")
    staging = root / f".codex-runtime.tmp-{uuid.uuid4().hex}"
    secure_path_components(root, staging, allow_missing=True)
    try:
        (staging / "objects" / "sha256").mkdir(parents=True)
        secure_path_components(root, staging, expect_directory=True)
        secure_path_components(root, staging / "objects", expect_directory=True)
        secure_path_components(root, staging / "objects" / "sha256", expect_directory=True)
        secure_path_components(root, staging / "state.json", allow_missing=True)
        atomic_json(staging / "state.json", plan["state"], refuse_existing=True)
        secure_path_components(root, staging / "state.json", expect_directory=False)
        fsync_dir(staging)
        try:
            os.lstat(runtime)
        except FileNotFoundError:
            pass
        else:
            raise GoalFlowError("runtime target appeared during initialization")
        os.rename(staging, runtime)
        Runtime(root).validate_layout()
        fsync_dir(root)
    finally:
        try:
            os.lstat(staging)
        except FileNotFoundError:
            pass
        else:
            secure_path_components(root, staging, expect_directory=True)
            shutil.rmtree(staging)
    return {"status": "initialized", "revision": 0, "runtime": str(runtime)}


def runtime_for_args(args: argparse.Namespace) -> Runtime:
    explicit_legacy_entry = (getattr(args, "command", None) == "accept" or getattr(args, "goal_action", None) in {"create-legacy", "assurance-enable"})
    allow_legacy = getattr(args, "compatibility_mode", None) == "legacy-v1" or explicit_legacy_entry
    return Runtime(Path(args.project_root), allow_legacy_v1=allow_legacy)


def resolve_goal_id(state: dict[str, Any], requested_goal_id: str | None, *, view: str) -> str:
    goal_id = requested_goal_id or state["selected_goal_id"]
    if goal_id is None:
        if len(state["goals"]) == 1:
            goal_id = next(iter(state["goals"]))
        else:
            raise GoalFlowError(f"{view} requires an explicit unambiguous Goal")
    require_id(goal_id, "goal_id")
    if goal_id not in state["goals"]:
        raise GoalFlowError(f"unknown Goal: {goal_id}")
    return goal_id


def writer_slot_projection(slot: dict[str, Any] | None) -> dict[str, Any] | None:
    if slot is None:
        return None
    return {
        "goal_id": slot["goal_id"],
        "stage_id": slot["stage_id"],
        "run_id": slot["run_id"],
        "target_count": len(slot["targets"]),
        "targets_sha256": slot["targets_sha256"],
    }


def current_run_projection(run: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": run["run_id"],
        "status": run["status"],
        "profile": run["profile"],
        "result_profile": run.get("result_profile", "legacy"),
        "writer": run["writer"],
        "acceptance": run.get("accepted_verdict"),
    }


def command_read(args: argparse.Namespace) -> dict[str, Any]:
    runtime = runtime_for_args(args)
    state = runtime.load()
    if args.command == "inspect":
        return {"runtime_id": state["runtime_id"], "revision": state["revision"], "selected_goal_id": state["selected_goal_id"], "goal_count": len(state["goals"]), "writer_slot": writer_slot_projection(state["writer_slot"])}
    if args.command == "list-goals":
        goals = []
        for key, value in sorted(state["goals"].items()):
            goal = runtime.goal(state, key)
            goals.append({"goal_id": key, "status": value["status"], "revision": value["revision"], "format": "assurance-v2" if goal.get("format_version") == 2 else COMPATIBILITY_FORMAT_LABEL})
        return {"revision": state["revision"], "goals": goals}
    if args.command == "validate":
        snapshots_reverified = 0
        for goal_id in sorted(state["goals"]):
            goal = runtime.goal(state, goal_id)
            if goal.get("assurance") is not None and goal["assurance"]["snapshots"]:
                snapshot, digest = current_snapshot(goal, runtime)
                reverify_snapshot(goal, snapshot, digest, runtime)
                snapshots_reverified += 1
        return {"status": "valid", "revision": state["revision"], "goals_validated": len(state["goals"]), "snapshots_reverified": snapshots_reverified}
    goal_id = resolve_goal_id(state, args.goal_id, view=args.command)
    goal = runtime.goal(state, goal_id)
    if args.command == "outputs":
        return paginated_outputs(
            goal_id,
            goal["status"],
            accepted_outputs(goal, runtime),
            offset=args.offset,
            limit=args.limit,
            expected_view_digest=args.view_digest,
        )
    current = goal.get("current_stage_id")
    if args.compatibility_full:
        active_runs = [] if current is None else [
            run_id for run_id in goal["stages"][current]["run_ids"]
            if goal["runs"][run_id]["status"] not in {"succeeded", "failed", "blocked", "partial", "cancelled"}
        ]
        action = "append_stage" if current is None else ("reconcile_writer" if state["writer_slot"] else "inspect_active_runs")
        return {
            "goal_id": goal_id,
            "goal_status": goal["status"],
            "current_stage_id": current,
            "unfinished_run_ids": active_runs,
            "writer_slot": state["writer_slot"],
            "next_action": action,
        }
    stage = goal["stages"].get(current) if current is not None else None
    actionable_ids = [] if stage is None else [
        run_id for run_id in stage["run_ids"]
        if goal["runs"][run_id]["status"] in {"prepared", "running", "awaiting_validation"}
    ]
    if len(actionable_ids) > MAX_VIEW_ENTRIES:
        raise GoalFlowError(f"recovery view exceeds {MAX_VIEW_ENTRIES} actionable Runs")
    slot = writer_slot_projection(state["writer_slot"])
    terminal = goal["status"] in {"completed", "cancelled", "archived"}
    base = {
        "schema_version": 1,
        "record_type": "goalflow_recovery",
        "runtime_id": state["runtime_id"],
        "runtime_revision": state["revision"],
        "goal_revision": goal["revision"],
        "goal_id": goal_id,
        "goal_status": goal["status"],
        "current_stage_id": current,
        "unfinished_run_ids": actionable_ids,
        "writer_slot": slot,
    }
    if terminal:
        return bounded_view({
            **base,
            "goal": {
                "goal_id": goal_id,
                "status": goal["status"],
                "objective": bounded_text(goal.get("objective", ""), MAX_RECOVERY_OBJECTIVE_BYTES),
            },
            "current_stage": None,
            "current_run": None,
            "blockers": [],
            "next_action": "start_new_host_task",
            "handoff_capsule": {
                "completed_goal_id": goal_id,
                "goal_status": goal["status"],
                "accepted_outputs_command": f"outputs --goal-id {goal_id}",
                "recommendation": "Start a new host task or session before selecting or starting the next Goal.",
            },
        }, label="terminal handoff capsule")
    blockers: list[str] = []
    if goal["status"] == "blocked":
        blockers.append("goal_blocked")
    if stage is not None and stage["status"] == "blocked":
        blockers.append("stage_blocked")
    if slot is not None:
        blockers.append(f"writer_slot_held:{slot['goal_id']}/{slot['stage_id']}/{slot['run_id']}")
    if len(actionable_ids) > 1:
        blockers.append(f"ambiguous_actionable_runs:{len(actionable_ids)}")
    run = goal["runs"][actionable_ids[0]] if len(actionable_ids) == 1 else None
    actionable_stage = stage is not None and stage["status"] in {"active", "awaiting_validation", "blocked"}
    if not actionable_stage:
        action = "append_stage"
    elif goal["status"] == "blocked" or stage["status"] == "blocked":
        action = "resolve_blocker"
    elif slot is not None:
        action = "reconcile_writer"
    elif len(actionable_ids) > 1:
        action = "resolve_run_ambiguity"
    elif run is None:
        action = "prepare_bounded_run"
    elif run["status"] == "prepared":
        action = "start_current_run"
    elif run["status"] == "running":
        action = "reconcile_interrupted_run"
    else:
        action = "complete_assurance_flow" if goal.get("assurance") is not None else "perform_independent_validation"
    return bounded_view({
        **base,
        "goal": {
            "goal_id": goal_id,
            "status": goal["status"],
            "objective": bounded_text(goal.get("objective", ""), MAX_RECOVERY_OBJECTIVE_BYTES),
        },
        "current_stage": None if stage is None else {
            "stage_id": stage["stage_id"],
            "kind": stage["kind"],
            "status": stage["status"],
        },
        "current_run": None if run is None else current_run_projection(run),
        "blockers": blockers[:3],
        "next_action": action,
    }, label="recovery view")


def policy_from_args(args: argparse.Namespace, *, default_paper: bool = False) -> dict[str, Any] | None:
    profile = getattr(args, "assurance_profile", None)
    policy_path = getattr(args, "assurance_policy", None)
    if profile and policy_path:
        raise GoalFlowError("choose either assurance profile or policy file")
    if profile == "paper-review-v1" or (default_paper and not policy_path):
        return paper_assurance_policy()
    if policy_path:
        policy = normalize_policy_profile(read_json(Path(policy_path).resolve(strict=True)))
        validate_assurance_policy(policy)
        return policy
    return None


def command_goal(args: argparse.Namespace) -> dict[str, Any]:
    runtime = runtime_for_args(args)
    with runtime.mutation(f"goal {args.goal_action}", args.expected_revision) as state:
        base = state["revision"]
        if args.goal_action in {"create", "create-legacy"}:
            require_id(args.goal_id, "goal_id")
            if args.goal_id in state["goals"]:
                raise GoalFlowError("Goal already exists")
            goal = {"schema_version": 1, "record_type": "goalflow_goal", "goal_id": args.goal_id, "objective": args.objective, "status": "draft", "revision": 0, "stage_order": [], "stages": {}, "runs": {}, "current_stage_id": None, "issues": []}
            if args.goal_action == "create":
                policy = policy_from_args(args, default_paper=True)
                goal["format_version"] = ASSURANCE_GOAL_FORMAT_VERSION
                goal["assurance"] = new_assurance_state(policy)
            elif args.compatibility_confirm != "legacy-v1":
                raise GoalFlowError("legacy Goal creation requires --compatibility-confirm legacy-v1")
            runtime.commit_goal(state, goal, base_revision=base)
        elif args.goal_action == "select":
            runtime.goal(state, args.goal_id)
            state["selected_goal_id"] = args.goal_id
            runtime.commit(state, base_revision=base)
        elif args.goal_action == "assurance-enable":
            goal = runtime.goal(state, args.goal_id)
            if goal.get("assurance") is not None:
                raise GoalFlowError("Goal assurance is already enabled")
            if goal["status"] in {"completed", "cancelled", "archived"}:
                raise GoalFlowError("cannot enable assurance on a terminal Goal")
            policy = policy_from_args(args)
            if policy is None:
                raise GoalFlowError("assurance-enable requires a profile or policy")
            goal["format_version"] = ASSURANCE_GOAL_FORMAT_VERSION
            goal["assurance"] = new_assurance_state(policy)
            goal["revision"] += 1
            runtime.commit_goal(state, goal, base_revision=base)
        else:
            goal = runtime.goal(state, args.goal_id)
            if goal["status"] not in {"completed", "cancelled"}:
                raise GoalFlowError("only completed or cancelled Goals may be archived")
            goal["status"] = "archived"
            goal["revision"] += 1
            runtime.commit_goal(state, goal, base_revision=base)
    return {"status": args.goal_action, "goal_id": args.goal_id, "revision": args.expected_revision + 1}


def command_stage(args: argparse.Namespace) -> dict[str, Any]:
    runtime = runtime_for_args(args)
    with runtime.mutation(f"stage {args.stage_action}", args.expected_revision) as state:
        base = state["revision"]
        goal = runtime.goal(state, args.goal_id)
        if args.stage_action == "append":
            require_id(args.stage_id, "stage_id")
            if args.kind not in STAGE_KINDS or args.stage_id in goal["stages"]:
                raise GoalFlowError("invalid or duplicate Stage")
            if goal["current_stage_id"] is not None and goal["stages"][goal["current_stage_id"]]["status"] in {"active", "awaiting_validation", "blocked"}:
                raise GoalFlowError("current Stage is nonterminal")
            stage = {"schema_version": 1, "record_type": "goalflow_stage", "goal_id": args.goal_id, "stage_id": args.stage_id, "kind": args.kind, "status": "pending", "revision": 0, "supersedes_stage_id": args.supersedes, "run_ids": []}
            if args.supersedes is not None and args.supersedes not in goal["stages"]:
                raise GoalFlowError("superseded Stage is missing")
            goal["stages"][args.stage_id] = stage
            goal["stage_order"].append(args.stage_id)
        elif args.stage_action == "activate":
            stage = goal["stages"].get(args.stage_id)
            if not stage or stage["status"] != "pending":
                raise GoalFlowError("Stage is not pending")
            if stage["kind"] == "completed":
                if goal.get("assurance") is not None:
                    assurance_completion_gate(goal, runtime)
                else:
                    previous = goal["stages"].get(goal["stage_order"][-2]) if len(goal["stage_order"]) > 1 else None
                    if not previous or previous["kind"] != "validation" or previous["status"] != "succeeded":
                        raise GoalFlowError("Completed Stage requires succeeded Validation predecessor")
                    if not has_accepted_validator(goal, previous, runtime):
                        raise GoalFlowError("Goal completion requires a distinct accepted Validator Run")
                stage["status"] = "succeeded"
                goal["status"] = "completed"
            else:
                stage["status"] = "active"
                goal["status"] = "active"
            stage["revision"] += 1
            goal["current_stage_id"] = args.stage_id
        else:
            stage = goal["stages"].get(args.stage_id)
            if not stage or args.status not in STAGE_STATUSES:
                raise GoalFlowError("invalid Stage checkpoint")
            allowed = {"active": {"awaiting_validation", "succeeded", "blocked", "failed", "cancelled"}, "awaiting_validation": {"succeeded", "blocked", "failed"}, "blocked": {"active", "failed", "cancelled"}}
            if args.status not in allowed.get(stage["status"], set()):
                raise GoalFlowError("illegal Stage transition")
            if stage["kind"] == "validation" and args.status == "succeeded" and goal.get("assurance") is None and not has_accepted_validator(goal, stage, runtime):
                raise GoalFlowError("Validation Stage success requires a distinct accepted Validator Run")
            stage["status"] = args.status
            stage["revision"] += 1
        goal["revision"] += 1
        runtime.commit_goal(state, goal, base_revision=base)
    return {"status": args.stage_action, "goal_id": args.goal_id, "stage_id": args.stage_id, "revision": args.expected_revision + 1}


def command_run(args: argparse.Namespace) -> dict[str, Any]:
    runtime = runtime_for_args(args)
    telemetry: dict[str, Any] | None = None
    response_binding: dict[str, Any] | None = None
    response_result_profile: str | None = None
    with runtime.mutation(f"run {args.run_action}", args.expected_revision) as state:
        base = state["revision"]
        goal = runtime.goal(state, args.goal_id)
        stage = goal["stages"].get(args.stage_id)
        if not stage or stage["status"] != "active":
            raise GoalFlowError("Run requires the matching active Stage")
        if args.run_action == "prepare":
            require_id(args.run_id, "run_id")
            if args.profile not in AGENT_PROFILES:
                raise GoalFlowError(f"invalid agent profile: {args.profile!r}")
            if args.run_id in goal["runs"]:
                raise GoalFlowError("Run already exists")
            manifest = read_json(Path(args.manifest).resolve(strict=True))
            validate_manifest(manifest)
            if (manifest["goal_id"], manifest["stage_id"], manifest["run_id"]) != (args.goal_id, args.stage_id, args.run_id):
                raise GoalFlowError("Run Manifest identity mismatch")
            if manifest["project_root_identity"] != project_identity(runtime.root):
                raise GoalFlowError("Run Manifest project-root identity drift")
            telemetry = prepare_manifest_input_bindings(runtime, manifest, args.profile)
            if goal.get("assurance") is not None and not manifest["inputs"] and not manifest["outputs"]:
                raise GoalFlowError("assured Runs require a non-empty manifest scope")
            manifest_ref, manifest_hash = runtime.object_write(manifest)
            run = {"schema_version": 1, "record_type": "goalflow_run", "goal_id": args.goal_id, "stage_id": args.stage_id, "run_id": args.run_id, "objective": args.objective, "profile": args.profile, "actor_id": args.actor_id, "leaf_only": True, "writer": args.writer, "status": "prepared", "revision": 0, "manifest_ref": manifest_ref, "manifest_sha256": manifest_hash, "result_ref": None, "result_sha256": None, "retry_of": args.retry_of, "verifies_run_id": args.verifies_run_id, "result_profile": args.result_profile}
            goal["runs"][args.run_id] = run
            stage["run_ids"].append(args.run_id)
            response_result_profile = args.result_profile
        elif args.run_action == "start":
            run = goal["runs"].get(args.run_id)
            if not run or run["status"] != "prepared":
                raise GoalFlowError("Run is not prepared")
            manifest = run_manifest(run, runtime)
            verify_manifest_input_references(runtime, manifest, observe_files=True)
            if run["writer"]:
                slot = state["writer_slot"]
                if not slot or (slot["goal_id"], slot["stage_id"], slot["run_id"]) != (args.goal_id, args.stage_id, args.run_id):
                    raise GoalFlowError("writer slot does not match Run")
            run["status"] = "running"
            run["revision"] += 1
            response_result_profile = run.get("result_profile")
        else:
            run = goal["runs"].get(args.run_id)
            if not run or run["status"] != "running":
                raise GoalFlowError("Run is not running")
            result = read_json(Path(args.result).resolve(strict=True), max_bytes=MAX_RESULT_BYTES)
            validate_result(result, expected=(args.goal_id, args.stage_id, args.run_id))
            validate_new_result_context(result, run.get("result_profile"))
            if goal.get("assurance") is not None:
                for artifact in result.get("artifacts", []):
                    if not isinstance(artifact, str) or not artifact:
                        raise GoalFlowError("assured Run Result artifacts must be project-relative path strings")
                    enforce_scoped_path_policy(artifact)
            if run["writer"] and state["writer_slot"] is None:
                raise GoalFlowError("writer checkpoint requires held writer slot")
            result_ref, result_hash = runtime.object_write(result)
            run["result_ref"] = result_ref
            run["result_sha256"] = result_hash
            response_binding = {"result_ref": result_ref, "result_sha256": result_hash, "result_bytes": len(canonical_bytes(result))}
            response_result_profile = run.get("result_profile")
            # A writer's implementation claim is never final workflow authority.
            # Preserve the bound Result, but keep successful writers at the
            # validation boundary until the applicable acceptance gate advances
            # the Run.
            run["status"] = (
                "awaiting_validation"
                if result["status"] == "needs_review" or (run["writer"] and result["status"] == "succeeded")
                else result["status"]
            )
            run["revision"] += 1
        goal["revision"] += 1
        runtime.commit_goal(state, goal, base_revision=base)
    response = {"status": args.run_action, "run_id": args.run_id, "revision": args.expected_revision + 1}
    if response_result_profile is not None:
        response["result_profile"] = response_result_profile
    if response_binding is not None:
        response.update(response_binding)
    if telemetry is not None:
        response["telemetry"] = telemetry
    return response


def command_lock(args: argparse.Namespace) -> dict[str, Any]:
    runtime = runtime_for_args(args)
    with runtime.mutation(f"lock {args.lock_action}", args.expected_revision) as state:
        base = state["revision"]
        if args.lock_action == "acquire":
            if state["writer_slot"] is not None:
                raise GoalFlowError("repository writer slot is already held")
            goal = runtime.goal(state, args.goal_id)
            run = goal["runs"].get(args.run_id)
            if not run or run["stage_id"] != args.stage_id or run["status"] != "prepared" or not run["writer"]:
                raise GoalFlowError("writer Run is not prepared")
            manifest = run_manifest(run, runtime)
            declared = normalize_targets([item["path"] for item in manifest["outputs"] if item["kind"] == "project_deliverable"])
            targets = normalize_cli_targets(args.target)
            if targets != declared:
                raise GoalFlowError("writer targets do not exactly match Run Manifest")
            state["writer_slot"] = {"goal_id": args.goal_id, "stage_id": args.stage_id, "run_id": args.run_id, "targets": targets, "targets_sha256": targets_digest(targets)}
        elif args.lock_action == "release":
            slot = state["writer_slot"]
            if not slot or (slot["goal_id"], slot["stage_id"], slot["run_id"]) != (args.goal_id, args.stage_id, args.run_id):
                raise GoalFlowError("writer slot identity mismatch")
            goal = runtime.goal(state, args.goal_id)
            run = goal["runs"].get(args.run_id)
            if not run or run["stage_id"] != args.stage_id or not run["writer"]:
                raise GoalFlowError("writer slot does not reference a writer Run")
            releasable = run["status"] in {"awaiting_validation", "failed", "partial", "blocked"}
            if run["status"] == "succeeded":
                # Compatibility recovery for runtimes produced before successful
                # writer checkpoints were normalized to awaiting_validation.
                # Require the exact bound successful Result; assurance validation,
                # snapshot, assessment, and approval gates remain unchanged.
                releasable = run_result(run, runtime)["status"] == "succeeded"
            if not releasable:
                raise GoalFlowError("writer Run lacks checkpoint evidence")
            state["writer_slot"] = None
        else:
            if state["writer_slot"] is None:
                raise GoalFlowError("no writer slot requires reconciliation")
            raise GoalFlowError("reconciliation is decision-only; prepare a new explicit transaction")
        runtime.commit(state, base_revision=base)
    return {"status": args.lock_action, "revision": args.expected_revision + 1}


def command_accept(args: argparse.Namespace) -> dict[str, Any]:
    runtime = runtime_for_args(args)
    with runtime.mutation("accept record", args.expected_revision) as state:
        base = state["revision"]
        if state["writer_slot"] is not None:
            raise GoalFlowError("acceptance is blocked while writer slot is held")
        goal = runtime.goal(state, args.goal_id)
        if goal.get("assurance") is not None:
            raise GoalFlowError("legacy accept entry point is forbidden for format_version 2 assurance Goals")
        validator = goal["runs"].get(args.validator_run_id)
        subject = goal["runs"].get(args.subject_run_id)
        if not validator or not subject or validator["run_id"] == subject["run_id"] or validator.get("actor_id") == subject.get("actor_id"):
            raise GoalFlowError("validator separation of duty failed")
        if validator.get("profile") != "Validator":
            raise GoalFlowError("acceptance requires the Validator profile")
        if validator.get("verifies_run_id") != subject["run_id"] or validator["status"] != "succeeded":
            raise GoalFlowError("validator Run is not a succeeded verifier of subject")
        result = run_result(validator, runtime)
        if result.get("verdict") != args.verdict or result.get("verifies_run_id") != subject["run_id"]:
            raise GoalFlowError("validator result verdict mismatch")
        if args.verdict == "accept":
            checks = result.get("checks", [])
            if subject["status"] != "awaiting_validation" or not checks or any(check.get("status") != "passed" or check.get("exit_code") != 0 for check in checks):
                raise GoalFlowError("subject or required checks are not acceptable")
            subject["status"] = "succeeded"
            subject["accepted_by_validator_run_id"] = validator["run_id"]
            subject["accepted_verdict"] = "accept"
        else:
            subject["status"] = "failed" if args.verdict == "reject" else "blocked"
        subject["revision"] += 1
        goal["revision"] += 1
        runtime.commit_goal(state, goal, base_revision=base)
    return {"status": "recorded", "verdict": args.verdict, "subject_run_id": args.subject_run_id, "revision": args.expected_revision + 1}


def execute_bounded_process(argv: list[str], cwd: Path) -> tuple[int, bool, bool, dict[str, Any], dict[str, Any]]:
    """Drain pipes concurrently and terminate promptly on timeout or per-stream output overflow."""
    try:
        process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
    except OSError as exc:
        raise GoalFlowError(f"unable to start validation executable: {exc}") from exc
    output_limit = threading.Event()
    results: dict[str, dict[str, Any]] = {}

    def drain(name: str, handle: Any) -> None:
        digest = hashlib.sha256()
        captured = hashlib.sha256()
        total = 0
        captured_bytes = 0
        while True:
            chunk = handle.read(64 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            remaining = MAX_VALIDATION_OUTPUT_BYTES - captured_bytes
            if remaining > 0:
                prefix = chunk[:remaining]
                captured.update(prefix)
                captured_bytes += len(prefix)
            if total > MAX_VALIDATION_OUTPUT_BYTES and not output_limit.is_set():
                output_limit.set()
                with contextlib.suppress(OSError):
                    process.kill()
        handle.close()
        results[name] = {"sha256": digest.hexdigest(), "bytes": total, "captured_sha256": captured.hexdigest(), "captured_bytes": captured_bytes, "truncated": captured_bytes < total}

    assert process.stdout is not None and process.stderr is not None
    threads = [threading.Thread(target=drain, args=("stdout", process.stdout), daemon=True), threading.Thread(target=drain, args=("stderr", process.stderr), daemon=True)]
    for thread in threads:
        thread.start()
    timeout = False
    try:
        exit_code = process.wait(timeout=MAX_VALIDATION_SECONDS)
    except subprocess.TimeoutExpired:
        timeout = True
        with contextlib.suppress(OSError):
            process.kill()
        exit_code = process.wait(timeout=10)
    for thread in threads:
        thread.join(timeout=10)
    if any(thread.is_alive() for thread in threads) or set(results) != {"stdout", "stderr"}:
        raise GoalFlowError("unable to bound validation command output")
    return exit_code, timeout, output_limit.is_set(), results["stdout"], results["stderr"]


def hash_executable(path: Path) -> str:
    resolved = path.resolve(strict=True)
    observed = os.lstat(resolved)
    if stat.S_ISLNK(observed.st_mode) or is_reparse_stat(observed) or not stat.S_ISREG(observed.st_mode):
        raise GoalFlowError("validation executable must resolve to a regular non-reparse file")
    if observed.st_size > 256 * 1024 * 1024:
        raise GoalFlowError("validation executable exceeds 256 MiB")
    before = resolved.stat()
    digest = sha256_file(resolved)
    after = resolved.stat()
    if not same_file_observation(before, after):
        raise GoalFlowError("validation executable changed while hashing")
    return digest


def execute_validation_check(runtime: Runtime, check_id: str, command_path: Path, expected_paths: list[str]) -> dict[str, Any]:
    supplied = read_json(command_path, max_bytes=32_768)
    if set(supplied) != {"argv", "evidence"}:
        raise GoalFlowError("validation command must contain only argv and evidence")
    argv = supplied["argv"]
    if not isinstance(argv, list) or not argv or len(argv) > MAX_VALIDATION_ARGS or any(not isinstance(arg, str) or not arg or len(arg.encode("utf-8")) > MAX_VALIDATION_ARG_BYTES for arg in argv):
        raise GoalFlowError("validation argv is empty or exceeds command limits")
    if Path(argv[0]).name.casefold() in FORBIDDEN_VALIDATION_EXECUTABLES:
        raise GoalFlowError("shell executables are forbidden; provide a direct argv command")
    executable_text = shutil.which(argv[0]) if not Path(argv[0]).is_absolute() else argv[0]
    if not executable_text:
        raise GoalFlowError("validation executable was not found")
    executable = Path(executable_text).resolve(strict=True)
    executable_digest = hash_executable(executable)
    evidence_paths = sorted(require_unique_paths(supplied["evidence"], "validation evidence")) if isinstance(supplied["evidence"], list) else []
    if evidence_paths != expected_paths:
        raise GoalFlowError("validation evidence paths must exactly cover the Run assurance scope")
    exit_code, timeout, output_limit, stdout, stderr = execute_bounded_process([str(executable), *argv[1:]], runtime.root)
    failure_reason = "timeout" if timeout else ("output_limit" if output_limit else ("nonzero_exit" if exit_code != 0 else None))
    evidence = [secure_file_observation(runtime.root, path) for path in evidence_paths]
    if sum(item["bytes"] for item in evidence) > MAX_VALIDATION_EVIDENCE_BYTES:
        raise GoalFlowError("validation evidence exceeds total byte limit")
    return {
        "id": require_id(check_id, "check id"), "status": "passed" if failure_reason is None else "failed",
        "exit_code": exit_code, "failure_reason": failure_reason,
        "argv": argv, "executable": str(executable), "executable_sha256": executable_digest,
        "stdout": stdout, "stderr": stderr, "evidence": evidence,
    }


def stamp_record_order(record: dict[str, Any], goal: dict[str, Any], runtime: Runtime, collection: str, category: Any) -> None:
    prior_records = assurance_objects(goal, runtime, collection)
    bindings = goal["assurance"][collection]
    record["sequence"] = len(prior_records) + 1
    record["supersedes_sha256"] = None
    wanted = category(record)
    for prior, binding in zip(prior_records, bindings):
        if category(prior) == wanted:
            record["supersedes_sha256"] = binding["sha256"]


def command_assurance(args: argparse.Namespace) -> dict[str, Any]:
    runtime = runtime_for_args(args)
    validation_passed: bool | None = None
    with runtime.mutation(f"assurance {args.assurance_action}", args.expected_revision) as state:
        base = state["revision"]
        if state["writer_slot"] is not None:
            raise GoalFlowError("assurance mutation is blocked while writer slot is held")
        goal = runtime.goal(state, args.goal_id)
        if goal.get("format_version") != ASSURANCE_GOAL_FORMAT_VERSION or goal.get("assurance") is None:
            raise GoalFlowError("Goal is legacy-v1; use the explicit assurance-enable compatibility migration")
        if goal["status"] in {"completed", "cancelled", "archived"}:
            raise GoalFlowError("assurance records cannot be added to a terminal Goal")
        assurance = goal["assurance"]
        if args.assurance_action in {"validation-run", "validation-record"}:
            run = goal["runs"].get(args.run_id)
            if not run or run["status"] not in {"awaiting_validation", "succeeded"}:
                raise GoalFlowError("validation subject must have a ready Run Result")
            result = run_result(run, runtime)
            manifest = run_manifest(run, runtime)
            expected_paths = run_scope_paths(manifest, result, assurance["policy"])
            if not expected_paths:
                raise GoalFlowError("validation subject has empty evidence scope")
            if args.assurance_action == "validation-run":
                check = execute_validation_check(runtime, args.check_id, Path(args.command_file).resolve(strict=True), expected_paths)
                method = "tool_executed"
                level = "tool_executed_local"
            else:
                supplied = read_json(Path(args.checks).resolve(strict=True))
                if set(supplied) != {"checks"} or not isinstance(supplied["checks"], list) or not supplied["checks"]:
                    raise GoalFlowError("self-attested validation input requires non-empty checks")
                checks: list[dict[str, Any]] = []
                for item in supplied["checks"]:
                    if not isinstance(item, dict) or set(item) != {"id", "status", "exit_code", "evidence"} or item["status"] != "passed" or item["exit_code"] != 0:
                        raise GoalFlowError("self-attested checks must explicitly claim passed with exit code zero")
                    checks.append({
                        "id": item["id"], "status": "passed", "exit_code": 0, "failure_reason": None,
                        "argv": None, "executable": None, "executable_sha256": None, "stdout": None, "stderr": None,
                        "evidence": item["evidence"],
                    })
                check = None
                method = "self_attested"
                level = "self_attested_unverified"
            record = {
                "schema_version": 1, "record_type": "goalflow_validation", "goal_id": goal["goal_id"],
                "stage_id": run["stage_id"], "run_id": run["run_id"],
                "manifest_sha256": run["manifest_sha256"], "result_sha256": run["result_sha256"],
                "execution_method": method, "assurance_level": level,
                "checks": [check] if check is not None else checks,
            }
            stamp_record_order(record, goal, runtime, "validations", lambda item: (item["run_id"], item["manifest_sha256"], item["result_sha256"]))
            validate_validation_record(record, goal["goal_id"])
            actual_paths = sorted(item["path"] for item in record["checks"] for item in item["evidence"])
            if actual_paths != expected_paths:
                raise GoalFlowError("validation evidence must exactly cover the Run assurance scope")
            for item in (evidence for check_item in record["checks"] for evidence in check_item["evidence"]):
                observed = secure_file_observation(runtime.root, item["path"])
                if observed["bytes"] != item["bytes"] or observed["sha256"] != item["sha256"]:
                    raise GoalFlowError("validation evidence does not match the securely observed file")
            assurance["validations"].append(assurance_bind(record, runtime))
            validation_passed = all(item["status"] == "passed" for item in record["checks"]) and (method == "tool_executed" or assurance["policy"]["validation"]["allow_self_attested"])
            if validation_passed and run["status"] == "awaiting_validation":
                run["status"] = "succeeded"
                run["revision"] += 1
        elif args.assurance_action == "snapshot-create":
            snapshot = build_goal_snapshot(goal, runtime)
            binding = assurance_bind(snapshot, runtime)
            assurance["snapshots"].append(binding)
        elif args.assurance_action == "assessment-record":
            snapshot, snapshot_digest = current_snapshot(goal, runtime)
            reverify_snapshot(goal, snapshot, snapshot_digest, runtime)
            record = read_json(Path(args.record).resolve(strict=True))
            expected_input_keys = {"schema_version", "record_type", "goal_id", "snapshot_sha256", "assessment_kind", "assessor", "authority", "assurance_level", "findings", "coverage", "limitations", "verdict"}
            if set(record) != expected_input_keys:
                raise GoalFlowError("assessment input fields are incomplete or attempt to control ordering")
            stamp_record_order(record, goal, runtime, "assessments", lambda item: (item["snapshot_sha256"], item["assessment_kind"]))
            validate_assessment_record(record, goal["goal_id"])
            if record["snapshot_sha256"] != snapshot_digest:
                raise GoalFlowError("assessment must bind the current Goal snapshot")
            policy = assurance["policy"]["assessment"]
            if record["assessor"]["type"] not in policy["assessor_types"]:
                raise GoalFlowError("assessment actor type violates policy")
            if policy["limitations_required"] and not record["limitations"]:
                raise GoalFlowError("assessment policy requires explicit limitations")
            all_runs = sorted(item["run_id"] for item in snapshot["runs"])
            all_paths = sorted(item["path"] for item in snapshot["files"])
            if record["assessment_kind"] == "full":
                if assurance["counters"]["full_assessments"] >= assurance["policy"]["budget"]["max_full_assessments"]:
                    raise GoalFlowError("full assessment budget exhausted")
                if record["coverage"] != {"run_ids": all_runs, "paths": all_paths}:
                    raise GoalFlowError("full assessment must cover every snapshot Run and file")
                assurance["counters"]["full_assessments"] += 1
            else:
                if assurance["counters"]["targeted_reassessments"] >= assurance["policy"]["budget"]["max_targeted_reassessments"]:
                    raise GoalFlowError("targeted reassessment budget exhausted")
                parent_digest = snapshot["supersedes_snapshot_sha256"]
                if parent_digest is None:
                    raise GoalFlowError("targeted reassessment requires a previous snapshot")
                parent_bindings = [item for item in assurance["snapshots"] if item["sha256"] == parent_digest]
                if not parent_bindings:
                    raise GoalFlowError("targeted reassessment parent snapshot is missing")
                parent = runtime.bound_object(parent_bindings[-1]["ref"], parent_bindings[-1]["sha256"])
                parent_full = effective_assessment_kind(goal, runtime, parent_digest, "full")
                if parent_full is None or parent_full["verdict"] != "accept":
                    raise GoalFlowError("targeted reassessment requires a currently accepted full assessment of its parent")
                changed_runs, changed_paths = snapshot_delta(parent, snapshot)
                if not changed_runs and not changed_paths:
                    raise GoalFlowError("targeted reassessment requires a changed snapshot")
                if record["coverage"] != {"run_ids": changed_runs, "paths": changed_paths}:
                    raise GoalFlowError("targeted reassessment must exactly cover the snapshot delta")
                assurance["counters"]["targeted_reassessments"] += 1
            assurance["assessments"].append(assurance_bind(record, runtime))
        elif args.assurance_action == "approval-record":
            snapshot, snapshot_digest = current_snapshot(goal, runtime)
            reverify_snapshot(goal, snapshot, snapshot_digest, runtime)
            record = read_json(Path(args.record).resolve(strict=True))
            expected_input_keys = {"schema_version", "record_type", "goal_id", "snapshot_sha256", "approver", "authority", "assurance_level", "decision", "statement", "separation_claim"}
            if set(record) != expected_input_keys:
                raise GoalFlowError("approval input fields are incomplete or attempt to control ordering")
            stamp_record_order(record, goal, runtime, "approvals", lambda item: item["snapshot_sha256"])
            validate_approval_record(record, goal["goal_id"])
            if record["snapshot_sha256"] != snapshot_digest:
                raise GoalFlowError("approval must bind the current Goal snapshot")
            policy = assurance["policy"]["approval"]
            actor = record["approver"]
            if actor["type"] not in policy["approver_types"] or actor["role"] != policy["required_role"]:
                raise GoalFlowError("approver type/role violates policy")
            if policy["identity_requirement"] != "self_attested":
                raise GoalFlowError("verified identity is unavailable without a trusted host provider")
            if policy["require_separation_claim"] and not record["separation_claim"]["claimed_separate"]:
                raise GoalFlowError("approval requires an explicit self-attested separation claim")
            if record["decision"] == "approve" and assurance["policy"]["assessment"]["required"] and effective_assessment(goal, runtime, snapshot_digest) is None:
                raise GoalFlowError("approval requires a currently accepted assessment of the same snapshot")
            assurance["approvals"].append(assurance_bind(record, runtime))
        else:
            raise GoalFlowError("unsupported assurance action")
        goal["revision"] += 1
        runtime.commit_goal(state, goal, base_revision=base)
    result = {"status": args.assurance_action, "goal_id": args.goal_id, "revision": args.expected_revision + 1}
    if args.assurance_action == "snapshot-create":
        result["snapshot_sha256"] = binding["sha256"]
    if validation_passed is not None:
        result["validation_passed"] = validation_passed
    return result


def command_migrate(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_root).resolve(strict=True)
    if args.migrate_action == "classify":
        return {"classification": classify_legacy_snapshot(read_json(Path(args.snapshot).resolve(strict=True)))}
    plan = read_json(Path(args.plan).resolve(strict=True))
    if plan.get("record_type") != "goalflow_migration_plan" or plan.get("project_root_identity") != project_identity(root):
        raise GoalFlowError("invalid migration plan or project identity")
    migration_id = require_id(plan["migration_id"], "migration_id")
    staging = root / f".codex-runtime.tmp-{migration_id}"
    runtime_target = root / ".codex-runtime"
    plan_sha256 = sha256_bytes(canonical_bytes(plan))
    if args.migrate_action == "cutover":
        if args.confirm_sha != plan_sha256:
            raise GoalFlowError("migration plan confirmation mismatch")
        try:
            os.lstat(runtime_target)
        except FileNotFoundError:
            try:
                os.lstat(staging)
            except FileNotFoundError:
                pass
            else:
                migration_recover_interrupted(root, staging, plan)
        else:
            state = Runtime(root).load()
            migration = state.get("migration", {})
            binding = migration.get("authority_binding", {})
            if migration.get("status") != "active" or binding.get("migration_id") != migration_id or binding.get("plan_sha256") != plan_sha256:
                raise GoalFlowError("runtime target belongs to a different or incomplete migration")
            return {"status": "cutover", "authority": "goalflow", "recovered": True, "next_action": "normal GoalFlow operation"}
    observed, digest = snapshot_observation(root, plan.get("legacy_snapshot", []))
    if args.migrate_action == "attest-quiescence":
        snapshot = read_json(Path(args.snapshot).resolve(strict=True))
        inventory = read_json(Path(args.inventory).resolve(strict=True))
        if digest != plan.get("legacy_snapshot_sha256"):
            raise GoalFlowError("H1 does not match migration plan")
        attestation = build_quiescence_attestation(plan, snapshot, inventory, args.stopped_label)
        attestation["attestation_sha256"] = sha256_bytes(canonical_bytes(attestation))
        return attestation
    attestation = read_json(Path(args.attestation).resolve(strict=True))
    supplied = attestation.pop("attestation_sha256", None)
    if supplied != sha256_bytes(canonical_bytes(attestation)) or attestation.get("plan_sha256") != plan_sha256:
        raise GoalFlowError("attestation confirmation or plan binding mismatch")
    if digest != plan.get("legacy_snapshot_sha256") or attestation.get("legacy_snapshot_sha256") != digest:
        raise GoalFlowError("drift_before_commit")
    if args.migrate_action == "preflight":
        return {"status": "eligible", "h1": digest, "observed": observed, "next_action": "stage"}
    if args.migrate_action == "stage":
        migration_cutover_entries(plan, observed)
        for target in (staging, runtime_target):
            try:
                os.lstat(target)
            except FileNotFoundError:
                secure_path_components(root, target, allow_missing=True)
            else:
                raise GoalFlowError("migration staging or runtime target already exists or is reparse-aliased")
        (staging / "migration" / "legacy").mkdir(parents=True)
        (staging / "objects" / "sha256").mkdir(parents=True)
        for directory in (staging, staging / "migration", staging / "migration" / "legacy", staging / "objects", staging / "objects" / "sha256"):
            secure_path_components(root, directory, expect_directory=True)
        for entry in observed:
            migration_fault("stage_before_source_copy")
            copied_observation, data = secure_migration_read(root, entry["path"])
            if copied_observation != entry:
                raise GoalFlowError(f"migration source drifted after H1: {entry['path']}")
            destination = migration_staged_path(staging, entry["path"])
            destination.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(destination, data, refuse_existing=True)
            verified, _ = secure_migration_read(root, destination.relative_to(root).as_posix())
            if verified["sha256"] != entry["sha256"] or verified["bytes"] != entry["bytes"]:
                raise GoalFlowError(f"migration staged bytes do not match H1: {entry['path']}")
            migration_fault("stage_after_source_copy")
        atomic_json(staging / "migration" / "import-manifest.json", {"record_type": "goalflow_import_manifest", "migration_id": migration_id, "h1": digest, "sources": observed}, refuse_existing=True)
        secure_path_components(root, staging / "state.json", allow_missing=True)
        atomic_json(staging / "state.json", empty_runtime(root, f"migrated-{migration_id}"), refuse_existing=True)
        secure_path_components(root, staging / "state.json", expect_directory=False)
        fsync_dir(staging)
        return {"status": "staged", "h1": digest, "staging": staging.name, "next_action": "validate"}
    if args.migrate_action == "validate":
        for path, is_directory in ((staging, True), (staging / "migration", True), (staging / "objects", True), (staging / "objects" / "sha256", True), (staging / "migration" / "import-manifest.json", False), (staging / "state.json", False)):
            secure_path_components(root, path, expect_directory=is_directory)
        manifest = read_json(staging / "migration" / "import-manifest.json")
        candidate = read_json(staging / "state.json")
        validate_index(candidate, root)
        if manifest.get("h1") != digest or manifest.get("sources") != observed:
            raise GoalFlowError("staged migration H1 mismatch")
        verify_staged_migration_sources(root, staging, observed)
        return {"status": "validated", "h1": digest, "next_action": "cutover"}
    if args.migrate_action == "cutover":
        for path, is_directory in ((staging, True), (staging / "migration", True), (staging / "objects", True), (staging / "objects" / "sha256", True), (staging / "migration" / "import-manifest.json", False), (staging / "state.json", False)):
            secure_path_components(root, path, expect_directory=is_directory)
        manifest = read_json(staging / "migration" / "import-manifest.json")
        sources = manifest.get("sources")
        if manifest.get("h1") != digest or sources != observed:
            raise GoalFlowError("drift_before_commit")
        verify_staged_migration_sources(root, staging, sources)
        checkpoint, routes = migration_cutover_entries(plan, sources)
        by_path = {item["path"]: item for item in sources}
        for raw in [checkpoint, *(item["path"] for item in routes)]:
            current, _ = secure_migration_read(root, raw)
            if current != by_path[raw]:
                raise GoalFlowError("drift_before_commit")
        for route in routes:
            if by_path[route["path"]]["sha256"] != route["before_sha256"]:
                raise GoalFlowError("routing before_sha256 does not match H1")
        state = read_json(staging / "state.json")
        validate_index(state, root)
        validated_new_root_sha256 = sha256_file(staging / "state.json")
        checkpoint_source = by_path[checkpoint]
        tombstone = {
            "record_type": "goalflow_legacy_authority_tombstone",
            "status": "revoked",
            "migration_id": migration_id,
            "plan_sha256": plan_sha256,
            "legacy_checkpoint_sha256": checkpoint_source["sha256"],
            "validated_new_root_sha256": validated_new_root_sha256,
        }
        tombstone_bytes = canonical_bytes(tombstone)
        binding_paths = [{"path": checkpoint, "sha256": sha256_bytes(tombstone_bytes)}] + [
            {"path": item["path"], "sha256": sha256_bytes(item["after_bytes"])} for item in routes
        ]
        state["migration"] = {
            "status": "active",
            "authority_binding": {"migration_id": migration_id, "plan_sha256": plan_sha256, "paths": binding_paths},
            "mutation_count_since_cutover": 0,
        }
        atomic_json(staging / "state.json", state)
        journal = {
            "record_type": "goalflow_cutover_journal",
            "migration_id": migration_id,
            "plan_sha256": plan_sha256,
            "h1": digest,
            "phase": "prepared",
            "originals": [{key: by_path[path][key] for key in ("path", "sha256", "bytes")} for path in [checkpoint, *(item["path"] for item in routes)]],
            "replacements": binding_paths,
        }
        migration_write_journal(staging, journal, "prepared")
        migration_fault("cutover_before_h2")
        h2_observed, h2 = snapshot_observation(root, plan.get("legacy_snapshot", []))
        if h2 != digest or h2_observed != sources:
            raise GoalFlowError("drift_before_commit")
        migration_fault("cutover_after_h2")
        publication_durable = False
        try:
            migration_write_journal(staging, journal, "applying_routes")
            for route in routes:
                migration_fault("cutover_before_route_write")
                atomic_write(root / PurePosixPath(route["path"]), route["after_bytes"])
                written, _ = secure_migration_read(root, route["path"])
                if written["sha256"] != sha256_bytes(route["after_bytes"]) or written["bytes"] != len(route["after_bytes"]):
                    raise GoalFlowError("routing publication did not match prepared bytes")
                migration_fault("cutover_after_route_write")
            migration_write_journal(staging, journal, "revoking_checkpoint")
            migration_fault("cutover_before_checkpoint_tombstone")
            atomic_write(root / PurePosixPath(checkpoint), tombstone_bytes)
            revoked, _ = secure_migration_read(root, checkpoint)
            if revoked["sha256"] != sha256_bytes(tombstone_bytes) or revoked["bytes"] != len(tombstone_bytes):
                raise GoalFlowError("legacy checkpoint tombstone did not match prepared bytes")
            migration_fault("cutover_after_checkpoint_tombstone")
            migration_write_journal(staging, journal, "ready_to_publish")
            try:
                os.lstat(runtime_target)
            except FileNotFoundError:
                secure_path_components(root, runtime_target, allow_missing=True)
            else:
                raise GoalFlowError("runtime target appeared or became reparse-aliased during migration")
            migration_fault("publication_before_rename")
            os.rename(staging, runtime_target)
            migration_fault("publication_after_rename")
            Runtime(root).load()
            migration_fault("publication_after_validation")
            fsync_dir(root)
            publication_durable = True
            migration_fault("publication_after_fsync")
            return {"status": "cutover", "h1": digest, "h2": h2, "authority": "goalflow"}
        except Exception as exc:
            if publication_durable:
                raise GoalFlowError("cutover committed durably; retry is idempotent") from exc
            try:
                if runtime_target.exists() and not staging.exists():
                    os.rename(runtime_target, staging)
                    fsync_dir(root)
                if journal.get("phase") not in {"prepared", "rolled_back"}:
                    refreshed = migration_restore_originals(root, staging, sources, [checkpoint, *(item["path"] for item in routes)])
                    manifest["sources"] = refreshed
                    atomic_json(staging / "migration" / "import-manifest.json", manifest)
                atomic_json(staging / "state.json", empty_runtime(root, f"migrated-{migration_id}"))
                migration_write_journal(staging, journal, "rolled_back")
            except Exception as recovery_exc:
                raise GoalFlowError(f"cutover failed and exact backups require recovery: {recovery_exc}") from exc
            raise
    if args.migrate_action == "rollback":
        runtime = Runtime(root)
        state = runtime.load()
        if state["migration"]["mutation_count_since_cutover"] != 0 or state["writer_slot"] is not None or (runtime.runtime / "mutation.lock").exists():
            raise GoalFlowError("rollback forbidden after mutation or while locked")
        raise GoalFlowError("rollback requires an exact separately authorized restore plan")
    raise GoalFlowError("unsupported migration action")


def validate_task_binding(binding: dict[str, Any], *, allow_legacy_v1: bool = False) -> str | None:
    """Validate a task association; legacy Goal reads require explicit compatibility mode."""
    try:
        root = Path(binding["project_root"]).expanduser().resolve(strict=True)
        if project_identity(root) != binding["project_root_identity"]:
            raise GoalFlowError("task binding project-root identity mismatch")
        runtime = Runtime(root, allow_legacy_v1=allow_legacy_v1)
        state = runtime.load()
        if state["runtime_id"] != binding["runtime_id"]:
            raise GoalFlowError("task binding runtime_id mismatch")
        goal = runtime.goal(state, binding["goal_id"])
        stage_id = binding.get("stage_id")
        run_id = binding.get("run_id")
        if stage_id is not None and stage_id not in goal["stages"]:
            raise GoalFlowError(f"task binding Stage is missing: {stage_id}")
        if run_id is not None:
            run = goal["runs"].get(run_id)
            if not isinstance(run, dict) or run.get("stage_id") != stage_id:
                raise GoalFlowError(f"task binding Run is missing or belongs to another Stage: {run_id}")
        return None
    except (GoalFlowError, OSError, KeyError, TypeError, ValueError, RecursionError, MemoryError) as exc:
        return str(exc)


def prepare_task_binding(args: argparse.Namespace) -> dict[str, Any] | None:
    supplied = [args.goal_id, args.stage_id, args.run_id]
    if not any(supplied):
        return None
    if args.goal_id is None or (args.run_id is not None and args.stage_id is None):
        raise GoalFlowError("task binding requires --goal-id, and --run-id also requires --stage-id")
    root = Path(args.project_root).expanduser().resolve(strict=True)
    allow_legacy = getattr(args, "compatibility_mode", None) == "legacy-v1"
    runtime = Runtime(root, allow_legacy_v1=allow_legacy)
    state = runtime.load()
    binding = {
        "project_root": str(root),
        "project_root_identity": project_identity(root),
        "runtime_id": state["runtime_id"],
        "goal_id": require_id(args.goal_id, "task goal_id"),
        "stage_id": require_id(args.stage_id, "task stage_id") if args.stage_id is not None else None,
        "run_id": require_id(args.run_id, "task run_id") if args.run_id is not None else None,
    }
    error = validate_task_binding(binding, allow_legacy_v1=allow_legacy)
    if error:
        raise GoalFlowError(error)
    return binding


def command_task(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if not getattr(args, "workspace", None):
        args.workspace = args.project_root
    allow_legacy = getattr(args, "compatibility_mode", None) == "legacy-v1"
    validator = lambda binding: validate_task_binding(binding, allow_legacy_v1=allow_legacy)
    if args.task_action == "init":
        args.goalflow_binding = prepare_task_binding(args)
    try:
        return goalflow_tasks.dispatch_task(args, validator)
    except goalflow_tasks.GoalFlowTaskError as exc:
        raise GoalFlowError(str(exc)) from exc
    except (OSError, RecursionError, MemoryError) as exc:
        raise GoalFlowError(f"task operation failed closed: {exc}") from exc


def add_assurance_policy_arguments(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    group = parser.add_mutually_exclusive_group(required=required)
    group.add_argument("--assurance-profile", choices=["paper-review-v1"], help="enable an explicit orthogonal assurance policy profile")
    group.add_argument("--assurance-policy", help="path to a custom assurance policy JSON record")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="goalflow", description="GoalFlow workflow runtime and recoverable task records; legacy-v1 is explicit compatibility only")
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--compatibility-mode", choices=["legacy-v1"], help="explicitly permit legacy-v1 Goal reads/mutations for compatibility")
    parser.add_argument("--version", action="version", version=f"GoalFlow {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    route = sub.add_parser("route", help="produce a pure capacity-aware routing proposal")
    route.add_argument("--request", required=True, help="bounded JSON route request file")
    for name in ("inspect", "validate", "list-goals"):
        sub.add_parser(name)
    recover = sub.add_parser("recover")
    recover.add_argument("--goal-id")
    recovery_view = recover.add_mutually_exclusive_group()
    recovery_view.add_argument("--compact", action="store_true", help="compatibility alias for the default bounded recovery view")
    recovery_view.add_argument("--legacy-full", dest="compatibility_full", action="store_true", help="explicitly request the pre-0.4 recovery projection")
    outputs = sub.add_parser("outputs"); outputs.add_argument("--goal-id", required=True); outputs.add_argument("--offset", type=int, default=0); outputs.add_argument("--limit", type=int, default=50); outputs.add_argument("--view-digest")
    init = sub.add_parser("init"); init_sub = init.add_subparsers(dest="init_action", required=True)
    init_plan = init_sub.add_parser("plan"); init_plan.add_argument("--runtime-id", required=True)
    init_apply = init_sub.add_parser("apply"); init_apply.add_argument("--plan", required=True); init_apply.add_argument("--confirm-sha", required=True)
    goal = sub.add_parser("goal"); goal_sub = goal.add_subparsers(dest="goal_action", required=True)
    create = goal_sub.add_parser("create", help="create a format_version 2 assurance Goal; defaults safely to paper-review-v1"); create.add_argument("--goal-id", required=True); create.add_argument("--objective", required=True); create.add_argument("--expected-revision", type=int, required=True); add_assurance_policy_arguments(create)
    legacy_create = goal_sub.add_parser("create-legacy", help="explicit compatibility entry point for legacy-v1 Goals")
    legacy_create.add_argument("--goal-id", required=True); legacy_create.add_argument("--objective", required=True); legacy_create.add_argument("--compatibility-confirm", required=True, choices=["legacy-v1"]); legacy_create.add_argument("--expected-revision", type=int, required=True)
    for action in ("select", "archive"):
        item = goal_sub.add_parser(action); item.add_argument("--goal-id", required=True); item.add_argument("--expected-revision", type=int, required=True)
    enable = goal_sub.add_parser("assurance-enable", help="migrate a nonterminal legacy Goal to snapshot assurance")
    enable.add_argument("--goal-id", required=True); enable.add_argument("--expected-revision", type=int, required=True); add_assurance_policy_arguments(enable, required=True)
    stage = sub.add_parser("stage"); stage_sub = stage.add_subparsers(dest="stage_action", required=True)
    append = stage_sub.add_parser("append"); append.add_argument("--goal-id", required=True); append.add_argument("--stage-id", required=True); append.add_argument("--kind", required=True); append.add_argument("--supersedes"); append.add_argument("--expected-revision", type=int, required=True)
    activate = stage_sub.add_parser("activate"); activate.add_argument("--goal-id", required=True); activate.add_argument("--stage-id", required=True); activate.add_argument("--expected-revision", type=int, required=True)
    checkpoint = stage_sub.add_parser("checkpoint"); checkpoint.add_argument("--goal-id", required=True); checkpoint.add_argument("--stage-id", required=True); checkpoint.add_argument("--status", required=True); checkpoint.add_argument("--expected-revision", type=int, required=True)
    run = sub.add_parser("run"); run_sub = run.add_subparsers(dest="run_action", required=True)
    prepare = run_sub.add_parser("prepare")
    for flag in ("goal-id", "stage-id", "run-id", "objective", "actor-id", "manifest"):
        prepare.add_argument(f"--{flag}", required=True)
    prepare.add_argument("--profile", choices=sorted(AGENT_PROFILES), required=True)
    prepare.add_argument("--result-profile", choices=sorted(RESULT_PROJECTION_LIMITS), default=DEFAULT_RESULT_PROFILE, help="pre-dispatch parent-facing Result budget; evidence must be selected explicitly")
    prepare.add_argument("--writer", action="store_true"); prepare.add_argument("--retry-of"); prepare.add_argument("--verifies-run-id"); prepare.add_argument("--expected-revision", type=int, required=True)
    start = run_sub.add_parser("start")
    for flag in ("goal-id", "stage-id", "run-id"): start.add_argument(f"--{flag}", required=True)
    start.add_argument("--expected-revision", type=int, required=True)
    run_checkpoint = run_sub.add_parser("checkpoint")
    for flag in ("goal-id", "stage-id", "run-id", "result"): run_checkpoint.add_argument(f"--{flag}", required=True)
    run_checkpoint.add_argument("--expected-revision", type=int, required=True)
    lock = sub.add_parser("lock"); lock_sub = lock.add_subparsers(dest="lock_action", required=True)
    acquire = lock_sub.add_parser("acquire")
    for flag in ("goal-id", "stage-id", "run-id"): acquire.add_argument(f"--{flag}", required=True)
    acquire.add_argument("--target", action="append", required=True); acquire.add_argument("--expected-revision", type=int, required=True)
    for action in ("release", "reconcile"):
        item = lock_sub.add_parser(action)
        for flag in ("goal-id", "stage-id", "run-id"): item.add_argument(f"--{flag}", required=True)
        item.add_argument("--expected-revision", type=int, required=True)
    accept = sub.add_parser("accept", help="legacy v1 Validator acceptance"); accept_sub = accept.add_subparsers(dest="accept_action", required=True); record = accept_sub.add_parser("record")
    for flag in ("goal-id", "validator-run-id", "subject-run-id", "verdict"): record.add_argument(f"--{flag}", required=True)
    record.add_argument("--expected-revision", type=int, required=True)
    assurance = sub.add_parser("assurance", help="record deterministic validation, immutable snapshots, advisory assessment, and final approval")
    assurance_sub = assurance.add_subparsers(dest="assurance_action", required=True)
    validation_run = assurance_sub.add_parser("validation-run", help="execute one direct argv command without a shell and record bounded output/evidence hashes")
    validation_run.add_argument("--goal-id", required=True); validation_run.add_argument("--run-id", required=True); validation_run.add_argument("--check-id", required=True); validation_run.add_argument("--command-file", required=True); validation_run.add_argument("--expected-revision", type=int, required=True)
    validation_record = assurance_sub.add_parser("validation-record", help="record a self-attested check; does not satisfy the default required gate")
    validation_record.add_argument("--goal-id", required=True); validation_record.add_argument("--run-id", required=True); validation_record.add_argument("--checks", required=True); validation_record.add_argument("--expected-revision", type=int, required=True)
    snapshot_create = assurance_sub.add_parser("snapshot-create", help="derive complete latest delivery scope and content hash it")
    snapshot_create.add_argument("--goal-id", required=True); snapshot_create.add_argument("--expected-revision", type=int, required=True)
    for action in ("assessment-record", "approval-record"):
        item = assurance_sub.add_parser(action, help="record a caller-produced structured record; no model is invoked")
        item.add_argument("--goal-id", required=True); item.add_argument("--record", required=True); item.add_argument("--expected-revision", type=int, required=True)
    migrate = sub.add_parser("migrate"); mig_sub = migrate.add_subparsers(dest="migrate_action", required=True)
    classify = mig_sub.add_parser("classify"); classify.add_argument("--snapshot", required=True)
    attest = mig_sub.add_parser("attest-quiescence"); attest.add_argument("--plan", required=True); attest.add_argument("--snapshot", required=True); attest.add_argument("--inventory", required=True); attest.add_argument("--stopped-label", action="append", required=True)
    for action in ("preflight", "stage", "validate", "cutover", "rollback"):
        item = mig_sub.add_parser(action); item.add_argument("--plan", required=True); item.add_argument("--attestation", required=True)
        if action == "cutover": item.add_argument("--confirm-sha", required=True)
    goalflow_tasks.add_task_parser(sub)
    return parser


def dispatch(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "route":
        return route_capacity_aware(read_route_request(Path(args.request)))
    if args.command == "init": return command_init(args)
    if args.command in {"inspect", "validate", "list-goals", "recover", "outputs"}: return command_read(args)
    if args.command == "goal": return command_goal(args)
    if args.command == "stage": return command_stage(args)
    if args.command == "run": return command_run(args)
    if args.command == "lock": return command_lock(args)
    if args.command == "accept": return command_accept(args)
    if args.command == "assurance": return command_assurance(args)
    if args.command == "migrate": return command_migrate(args)
    if args.command == "task": return command_task(args)
    raise GoalFlowError("unknown command")


def main(argv: list[str] | None = None) -> int:
    try:
        goalflow_tasks.install_signal_handlers()
        result = dispatch(build_parser().parse_args(argv))
        if isinstance(result, tuple):
            payload, code = result
        else:
            payload, code = result, 0
        sys.stdout.buffer.write(canonical_bytes(payload))
        return code
    except GoalFlowError as exc:
        sys.stderr.write(f"goalflow: {exc}\n")
        return 2
    except (OSError, RecursionError, MemoryError) as exc:
        sys.stderr.write(f"goalflow: operation failed closed: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
