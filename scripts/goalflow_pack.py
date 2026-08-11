#!/usr/bin/env python3
"""Build a deterministic, safety-first source ZIP for GoalFlow.

This utility intentionally has no access to GoalFlow runtime state.  A package
is an export artifact, never workflow evidence or a replacement for a Run's
identity, input hashes, writer lock, validation, or approval gates.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import tempfile
import zipfile
from pathlib import Path
from typing import Iterator


class PackError(ValueError):
    """Raised when a source tree cannot be packaged safely."""


FIXED_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
VCS_NAMES = frozenset({".git", ".hg", ".svn", ".bzr", "cvs"})
CACHE_NAMES = frozenset({"__pycache__", ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", "node_modules"})
BUILD_NAMES = frozenset({"build", "dist", ".eggs", "htmlcov", ".coverage"})
CONTROL_ROOT_NAMES = frozenset({".codex-runtime", ".pi-tasks", ".goalflow"})
CONTROL_PLAN_CHILDREN = frozenset({"artifacts", "tasks", "orchestration"})
SECRET_EXACT_NAMES = frozenset({".env", ".apikey", "credential", "credentials", "secret", "secrets", "token", "tokens"})
PRIVATE_KEY_NAMES = frozenset({"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "privatekey", "private-key", "private_key"})
PRIVATE_KEY_SUFFIXES = (".key", ".pem", ".p12", ".pfx")
WINDOWS_DEVICE_NAMES = frozenset({"con", "prn", "aux", "nul"})


def _is_reparse_point(observed: os.stat_result) -> bool:
    attributes = getattr(observed, "st_file_attributes", 0)
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(flag and attributes & flag)


def _secret_name(name: str) -> bool:
    folded = name.casefold()
    if folded in SECRET_EXACT_NAMES or folded.startswith(".env."):
        return True
    if folded in PRIVATE_KEY_NAMES or folded.endswith(PRIVATE_KEY_SUFFIXES):
        return True
    words = [word for word in folded.replace("-", ".").replace("_", ".").split(".") if word]
    return any(word in {"secret", "secrets", "token", "tokens", "credential", "credentials"} for word in words)


def _validate_component(name: str) -> None:
    if not isinstance(name, str) or not name or name in {".", ".."}:
        raise PackError("archive path component is empty or traversal")
    if any(character in name for character in ("/", "\\", "\x00", ":")):
        raise PackError(f"archive path component is unsafe: {name!r}")
    if name[-1] in {".", " "}:
        raise PackError(f"archive path component has an ambiguous suffix: {name!r}")
    stem = name.split(".", 1)[0].casefold()
    if stem in WINDOWS_DEVICE_NAMES or (len(stem) > 3 and stem[:3] in {"com", "lpt"} and stem[3:].isdigit()):
        raise PackError(f"archive path component is a Windows device name: {name!r}")


def _checked_directory_path(path: Path, description: str) -> Path:
    """Reject a non-directory, link, or reparse component before entering it."""
    supplied = Path(path).expanduser()
    if supplied.is_absolute():
        current = Path(supplied.anchor)
        components = supplied.parts[1:]
    else:
        current = Path.cwd()
        components = supplied.parts
    for component in (None, *components):
        if component is not None:
            if component == ".":
                continue
            if component == "..":
                current = current.parent
            else:
                current = current / component
        try:
            observed = os.lstat(current)
        except OSError as exc:
            raise PackError(f"{description} is missing or unreadable: {path}") from exc
        if stat.S_ISLNK(observed.st_mode) or _is_reparse_point(observed) or not stat.S_ISDIR(observed.st_mode):
            raise PackError(f"{description} contains a non-normal directory component: {current}")
    return supplied


def _excluded(parts: tuple[str, ...]) -> bool:
    folded = tuple(part.casefold() for part in parts)
    if any(_secret_name(part) for part in parts):
        return True
    if any(part in VCS_NAMES | CACHE_NAMES | BUILD_NAMES | CONTROL_ROOT_NAMES for part in folded):
        return True
    return len(folded) >= 2 and folded[0] == "plan" and folded[1] in CONTROL_PLAN_CHILDREN


def _checked_root(source: Path, root_name: str | None) -> tuple[Path, str]:
    supplied = _checked_directory_path(Path(source), "source root")
    resolved = supplied.resolve(strict=True)
    name = root_name if root_name is not None else resolved.name
    _validate_component(name)
    if _secret_name(name):
        raise PackError("archive root name is secret-bearing")
    return resolved, name


def _assert_case_unique(entries: list[os.DirEntry[str]], relative: tuple[str, ...]) -> None:
    seen: dict[str, str] = {}
    for entry in entries:
        previous = seen.setdefault(entry.name.casefold(), entry.name)
        if previous != entry.name:
            display = "/".join(relative) or "."
            raise PackError(f"case-fold alias in source directory {display!r}: {previous!r} and {entry.name!r}")


def _read_stable_regular(path: Path, expected: os.stat_result) -> bytes:
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None:
        raise PackError("platform lacks O_NOFOLLOW; refusing unsafe source read")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | nofollow)
    except OSError as exc:
        raise PackError(f"unable to open source file safely: {path}") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or _is_reparse_point(before) or before.st_nlink != 1:
            raise PackError(f"source file is not an unaliased regular file: {path}")
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (expected.st_dev, expected.st_ino, expected.st_size, expected.st_mtime_ns):
            raise PackError(f"source file changed before opening: {path}")
        if before.st_size > MAX_FILE_BYTES:
            raise PackError(f"source file exceeds {MAX_FILE_BYTES} bytes: {path}")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        data = b"".join(chunks)
        after = os.fstat(descriptor)
        current = os.lstat(path)
        if len(data) != before.st_size or (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) or (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
            raise PackError(f"source file changed while being read: {path}")
        return data
    finally:
        os.close(descriptor)


def _files(source: Path) -> Iterator[tuple[tuple[str, ...], bytes]]:
    def visit(directory: Path, relative: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], bytes]]:
        try:
            entries = sorted(list(os.scandir(directory)), key=lambda entry: entry.name.encode("utf-8", "surrogateescape"))
        except OSError as exc:
            raise PackError(f"unable to enumerate source directory: {directory}") from exc
        _assert_case_unique(entries, relative)
        for entry in entries:
            _validate_component(entry.name)
            candidate = relative + (entry.name,)
            try:
                observed = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise PackError(f"unable to inspect source entry: {'/'.join(candidate)}") from exc
            if stat.S_ISLNK(observed.st_mode) or _is_reparse_point(observed):
                raise PackError(f"symbolic link or reparse point is forbidden: {'/'.join(candidate)}")
            if _excluded(candidate):
                continue
            path = directory / entry.name
            if stat.S_ISDIR(observed.st_mode):
                yield from visit(path, candidate)
            elif stat.S_ISREG(observed.st_mode):
                yield candidate, _read_stable_regular(path, observed)
            else:
                raise PackError(f"special source entry is forbidden: {'/'.join(candidate)}")

    yield from visit(source, ())


def _zip_info(name: str, *, directory: bool = False) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=FIXED_TIMESTAMP)
    info.create_system = 3
    info.create_version = 20
    info.extract_version = 20
    info.flag_bits = 0
    info.compress_type = zipfile.ZIP_STORED
    info.extra = b""
    info.comment = b""
    info.external_attr = ((stat.S_IFDIR | 0o755) if directory else (stat.S_IFREG | 0o644)) << 16
    return info


def build_archive(source: Path | str, output: Path | str, *, root_name: str | None = None) -> dict[str, object]:
    """Create *output* atomically and return deterministic archive metadata."""
    source_root, archive_root = _checked_root(Path(source), root_name)
    output_path = Path(output).expanduser()
    try:
        output_parent = _checked_directory_path(output_path.parent, "output parent").resolve(strict=True)
    except OSError as exc:
        raise PackError(f"output parent is missing or unsafe: {output_path.parent}") from exc
    output_path = output_parent / output_path.name
    try:
        output_path.relative_to(source_root)
    except ValueError:
        pass
    else:
        raise PackError("output archive must not be inside the source root")
    try:
        existing = os.lstat(output_path)
    except FileNotFoundError:
        existing = None
    if existing is not None and (stat.S_ISLNK(existing.st_mode) or _is_reparse_point(existing) or not stat.S_ISREG(existing.st_mode)):
        raise PackError("existing output path is not a normal regular file")

    total = 0
    count = 0
    descriptor, temporary_name = tempfile.mkstemp(prefix=".goalflow-pack-", suffix=".zip", dir=output_parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED, strict_timestamps=True) as archive:
            archive.comment = b""
            archive.writestr(_zip_info(f"{archive_root}/", directory=True), b"")
            for relative, data in _files(source_root):
                total += len(data)
                if total > MAX_ARCHIVE_BYTES:
                    raise PackError(f"source payload exceeds {MAX_ARCHIVE_BYTES} bytes")
                archive.writestr(_zip_info(f"{archive_root}/{'/'.join(relative)}"), data)
                count += 1
        with temporary.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        os.replace(temporary, output_path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return {"output": str(output_path), "sha256": digest, "entries": count, "source_bytes": total, "root": archive_root}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a deterministic, safety-first GoalFlow source ZIP")
    parser.add_argument("--source", required=True, help="normal source directory to package")
    parser.add_argument("--output", required=True, help="ZIP output outside the source directory")
    parser.add_argument("--root-name", help="single archive root directory (defaults to source basename)")
    args = parser.parse_args(argv)
    try:
        result = build_archive(args.source, args.output, root_name=args.root_name)
    except PackError as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
