#!/usr/bin/env python3
"""GoalFlow v1 deterministic Goal/Stage/Run runtime CLI (standard library only)."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

VERSION = "0.1.0"
SCHEMA_VERSION = 1
MAX_JSON_BYTES = 262_144
MAX_RESULT_BYTES = 16_384
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SECRET_PARTS = {".env", ".apikey", "credential", "credentials", "secret", "secrets", "token", "tokens"}
GOAL_STATUSES = {"draft", "active", "blocked", "completed", "cancelled", "archived"}
STAGE_KINDS = {"review", "planning", "implementation", "validation", "completed"}
STAGE_STATUSES = {"pending", "active", "awaiting_validation", "succeeded", "blocked", "failed", "cancelled"}
RUN_STATUSES = {"prepared", "running", "awaiting_validation", "succeeded", "partial", "blocked", "failed", "cancelled", "stale"}
RESULT_STATUSES = {"succeeded", "needs_review", "partial", "blocked", "failed"}
VERDICTS = {"accept", "revise", "reject", "blocked"}
AGENT_PROFILES = {"Explorer", "Planner", "Executor", "Reviewer", "Validator"}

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


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fsync_dir(path: Path) -> None:
    """Best-effort directory durability; Windows cannot open directories this way."""
    try:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        pass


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


def require_id(value: str, label: str) -> str:
    if not ID_RE.fullmatch(value):
        raise GoalFlowError(f"invalid {label}: {value!r}")
    return value


def safe_relative(raw: str) -> str:
    candidate = PurePosixPath(raw.replace("\\", "/"))
    if candidate.is_absolute() or not candidate.parts or any(part in {"", ".", ".."} for part in candidate.parts):
        raise GoalFlowError(f"path must be normalized project-relative: {raw!r}")
    if any(part.lower() in SECRET_PARTS for part in candidate.parts):
        raise GoalFlowError(f"secret-like path is forbidden: {raw!r}")
    return candidate.as_posix()


def path_is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def contained_path(root: Path, raw: str, *, allow_missing: bool = True) -> Path:
    relative = safe_relative(raw)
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
    normalized = sorted({safe_relative(item) for item in targets})
    if len(normalized) != len(targets):
        raise GoalFlowError("target paths must be unique after normalization")
    return normalized


def targets_digest(targets: list[str]) -> str:
    return sha256_bytes(canonical_bytes(normalize_targets(targets)))


def validate_manifest(value: dict[str, Any]) -> None:
    required = {"schema_version", "record_type", "goal_id", "stage_id", "run_id", "project_root_identity", "artifact_root", "limits", "inputs", "outputs", "forbidden", "context_exception"}
    if required - value.keys():
        raise GoalFlowError(f"manifest missing fields: {sorted(required - value.keys())}")
    if value["schema_version"] != 1 or value["record_type"] != "goalflow_run_manifest":
        raise GoalFlowError("unsupported Run Manifest schema")
    for label in ("goal_id", "stage_id", "run_id"):
        require_id(value[label], label)
    limits = value.get("limits")
    if not isinstance(limits, dict) or not isinstance(limits.get("max_files"), int) or not isinstance(limits.get("max_total_bytes"), int):
        raise GoalFlowError("invalid manifest limits")
    inputs = value.get("inputs")
    outputs = value.get("outputs")
    if not isinstance(inputs, list) or not isinstance(outputs, list):
        raise GoalFlowError("manifest inputs and outputs must be arrays")
    if len(inputs) > limits["max_files"]:
        raise GoalFlowError("manifest input file limit exceeded")
    total = 0
    input_paths: list[str] = []
    for item in inputs:
        if not isinstance(item, dict):
            raise GoalFlowError("manifest input must be an object")
        input_paths.append(safe_relative(item.get("path", "")))
        if not isinstance(item.get("bytes"), int) or item["bytes"] < 0:
            raise GoalFlowError("manifest input bytes must be nonnegative")
        total += item["bytes"]
        if not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", ""))):
            raise GoalFlowError("manifest input sha256 is invalid")
    if total > limits["max_total_bytes"]:
        raise GoalFlowError("manifest byte limit exceeded")
    output_paths = [safe_relative(item.get("path", "")) for item in outputs if isinstance(item, dict)]
    if len(output_paths) != len(outputs):
        raise GoalFlowError("manifest output must be an object")
    if input_paths != sorted(set(input_paths)) or output_paths != sorted(set(output_paths)):
        raise GoalFlowError("manifest paths must be sorted and unique")
    safe_relative(value["artifact_root"])


def validate_result(value: dict[str, Any], *, expected: tuple[str, str, str] | None = None) -> None:
    if len(canonical_bytes(value)) > MAX_RESULT_BYTES:
        raise GoalFlowError("Run Result exceeds 16 KiB")
    if value.get("schema_version") != 1 or value.get("record_type") != "goalflow_run_result":
        raise GoalFlowError("unsupported Run Result schema")
    identity = tuple(value.get(key) for key in ("goal_id", "stage_id", "run_id"))
    if expected is not None and identity != expected:
        raise GoalFlowError("Run Result identity mismatch")
    if value.get("status") not in RESULT_STATUSES:
        raise GoalFlowError("invalid Run Result status")
    summary = value.get("summary")
    if not isinstance(summary, list) or len(summary) > 5 or sum(len(str(line)) for line in summary) > 1200:
        raise GoalFlowError("Run Result summary is unbounded")
    for field, maximum in (("findings", 5), ("artifacts", 5), ("blockers", 3)):
        if not isinstance(value.get(field), list) or len(value[field]) > maximum:
            raise GoalFlowError(f"Run Result {field} is unbounded")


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
    if value.get("project_root", {}).get("identity_hash") != project_identity(root):
        raise GoalFlowError("project-root identity mismatch")
    if not isinstance(value.get("revision"), int) or value["revision"] < 0:
        raise GoalFlowError("invalid runtime revision")
    if not isinstance(value.get("goals"), dict):
        raise GoalFlowError("runtime goals must be an object")
    selected = value.get("selected_goal_id")
    if selected is not None and selected not in value["goals"]:
        raise GoalFlowError("selected Goal is missing")
    slot = value.get("writer_slot")
    if slot is not None:
        required = {"goal_id", "stage_id", "run_id", "targets", "targets_sha256"}
        if not isinstance(slot, dict) or required - slot.keys():
            raise GoalFlowError("invalid writer slot")
        if slot["targets_sha256"] != targets_digest(slot["targets"]):
            raise GoalFlowError("writer-slot target digest mismatch")


class Runtime:
    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)
        self.runtime = self.root / ".codex-runtime"
        self.state_path = self.runtime / "state.json"

    def load(self) -> dict[str, Any]:
        value = read_json(self.state_path)
        validate_index(value, self.root)
        self.check_authority_binding(value)
        return value

    def check_authority_binding(self, state: dict[str, Any]) -> None:
        migration = state.get("migration", {})
        binding = migration.get("authority_binding")
        if migration.get("status") not in {"active", "incident"} or binding is None:
            return
        for entry in binding.get("paths", []):
            path = contained_path(self.root, entry["path"], allow_missing=False)
            if sha256_file(path) != entry["sha256"]:
                raise GoalFlowError("legacy authority binding drift; reconciliation required")

    def goal(self, state: dict[str, Any], goal_id: str) -> dict[str, Any]:
        require_id(goal_id, "goal_id")
        entry = state["goals"].get(goal_id)
        if not isinstance(entry, dict):
            raise GoalFlowError(f"unknown Goal: {goal_id}")
        ref = safe_relative(entry["state_ref"])
        if ref != f"objects/sha256/{entry['sha256']}.json":
            raise GoalFlowError("Goal object reference mismatch")
        path = contained_path(self.runtime, ref, allow_missing=False)
        if sha256_file(path) != entry["sha256"]:
            raise GoalFlowError("Goal object hash mismatch")
        goal = read_json(path)
        validate_goal(goal, goal_id)
        if goal["revision"] != entry["revision"] or goal["status"] != entry["status"]:
            raise GoalFlowError("Goal index revision/status mismatch")
        return goal

    def object_write(self, value: dict[str, Any]) -> tuple[str, str]:
        data = canonical_bytes(value)
        digest = sha256_bytes(data)
        relative = f"objects/sha256/{digest}.json"
        path = self.runtime / relative
        if path.exists():
            if path.read_bytes() != data:
                raise GoalFlowError("content-addressed object collision")
        else:
            atomic_write(path, data, refuse_existing=True)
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
            "base_state_sha256": sha256_file(self.state_path),
            "expected_revision": expected_revision,
        }
        try:
            lock.mkdir()
        except FileExistsError as exc:
            raise GoalFlowError("mutation mutex is already held; reconcile explicitly") from exc
        try:
            atomic_json(lock / "owner.json", owner, refuse_existing=True)
            fsync_dir(self.runtime)
            if read_json(lock / "owner.json") != owner:
                raise GoalFlowError("mutation mutex owner mismatch")
            yield state
        finally:
            owner_path = lock / "owner.json"
            if owner_path.exists():
                owner_path.unlink()
            if lock.exists():
                lock.rmdir()
            fsync_dir(self.runtime)

    def commit(self, state: dict[str, Any], *, base_revision: int) -> None:
        current_hash = sha256_file(self.state_path)
        current = read_json(self.state_path)
        if current["revision"] != base_revision or current_hash != sha256_bytes(canonical_bytes(current)):
            raise GoalFlowError("runtime checkpoint drift before commit")
        state["revision"] = base_revision + 1
        migration = state.get("migration", {})
        if migration.get("status") == "active":
            migration["mutation_count_since_cutover"] += 1
        validate_index(state, self.root)
        atomic_json(self.state_path, state)

    def commit_goal(self, state: dict[str, Any], goal: dict[str, Any], *, base_revision: int) -> None:
        validate_goal(goal, goal["goal_id"])
        ref, digest = self.object_write(goal)
        state["goals"][goal["goal_id"]] = {
            "state_ref": ref, "sha256": digest, "status": goal["status"], "revision": goal["revision"]
        }
        self.commit(state, base_revision=base_revision)


def validate_goal(goal: dict[str, Any], goal_id: str) -> None:
    if goal.get("schema_version") != 1 or goal.get("record_type") != "goalflow_goal" or goal.get("goal_id") != goal_id:
        raise GoalFlowError("Goal identity/schema mismatch")
    if goal.get("status") not in GOAL_STATUSES or not isinstance(goal.get("revision"), int):
        raise GoalFlowError("invalid Goal lifecycle")
    order = goal.get("stage_order")
    stages = goal.get("stages")
    runs = goal.get("runs")
    if not isinstance(order, list) or len(order) != len(set(order)) or not isinstance(stages, dict) or not isinstance(runs, dict):
        raise GoalFlowError("invalid Goal graph")
    if set(order) != set(stages):
        raise GoalFlowError("Goal stage order mismatch")
    active = 0
    for stage_id in order:
        stage = stages[stage_id]
        if stage.get("goal_id") != goal_id or stage.get("stage_id") != stage_id or stage.get("kind") not in STAGE_KINDS or stage.get("status") not in STAGE_STATUSES:
            raise GoalFlowError("invalid Stage record")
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


def has_accepted_validator(goal: dict[str, Any], stage: dict[str, Any], runtime: Runtime) -> bool:
    """Prove that this Validation Stage contains an independent accepted Validator."""
    for validator_id in stage.get("run_ids", []):
        validator = goal["runs"].get(validator_id)
        if not isinstance(validator, dict) or validator.get("profile") != "Validator" or validator.get("status") != "succeeded":
            continue
        subject_id = validator.get("verifies_run_id")
        subject = goal["runs"].get(subject_id)
        if not isinstance(subject, dict) or subject_id == validator_id:
            continue
        if not validator.get("actor_id") or validator.get("actor_id") == subject.get("actor_id"):
            continue
        if subject.get("status") != "succeeded" or subject.get("accepted_by_validator_run_id") != validator_id or subject.get("accepted_verdict") != "accept":
            continue
        result_ref = validator.get("result_ref")
        if not result_ref:
            continue
        result = read_json(contained_path(runtime.runtime, result_ref, allow_missing=False), max_bytes=MAX_RESULT_BYTES)
        if result.get("verdict") != "accept" or result.get("verifies_run_id") != subject_id:
            continue
        checks = result.get("checks", [])
        if not checks or any(check.get("status") != "passed" or check.get("exit_code") != 0 for check in checks):
            continue
        return True
    return False


def manifest_input_drift(root: Path, manifest: dict[str, Any]) -> list[str]:
    drift: list[str] = []
    for item in manifest["inputs"]:
        path = contained_path(root, item["path"], allow_missing=False)
        if path.stat().st_size != item["bytes"] or sha256_file(path) != item["sha256"]:
            drift.append(item["path"])
    return drift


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
    observed: list[dict[str, Any]] = []
    for entry in sorted(entries, key=lambda item: item.get("path", "")):
        path_text = safe_relative(entry.get("path", ""))
        path = contained_path(root, path_text, allow_missing=False)
        if path.is_symlink() or not path.is_file():
            raise GoalFlowError(f"migration source must be a regular non-symlink file: {path_text}")
        observed.append({"path": path_text, "bytes": path.stat().st_size, "sha256": sha256_file(path)})
    return observed, sha256_bytes(canonical_bytes(observed))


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
        if runtime.exists():
            raise GoalFlowError("runtime already exists")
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
    if runtime.exists() or runtime.is_symlink():
        raise GoalFlowError("refusing existing or symlink runtime")
    staging = root / f".codex-runtime.tmp-{uuid.uuid4().hex}"
    try:
        (staging / "objects" / "sha256").mkdir(parents=True)
        atomic_json(staging / "state.json", plan["state"], refuse_existing=True)
        fsync_dir(staging)
        os.rename(staging, runtime)
        fsync_dir(root)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return {"status": "initialized", "revision": 0, "runtime": str(runtime)}


def command_read(args: argparse.Namespace) -> dict[str, Any]:
    runtime = Runtime(Path(args.project_root))
    state = runtime.load()
    if args.command == "inspect":
        return {"runtime_id": state["runtime_id"], "revision": state["revision"], "selected_goal_id": state["selected_goal_id"], "goal_count": len(state["goals"]), "writer_slot": state["writer_slot"]}
    if args.command == "list-goals":
        return {"revision": state["revision"], "goals": [{"goal_id": key, "status": value["status"], "revision": value["revision"]} for key, value in sorted(state["goals"].items())]}
    if args.command == "validate":
        for goal_id in sorted(state["goals"]):
            runtime.goal(state, goal_id)
        return {"status": "valid", "revision": state["revision"], "goals_validated": len(state["goals"])}
    goal_id = args.goal_id or state["selected_goal_id"]
    if goal_id is None:
        if len(state["goals"]) == 1:
            goal_id = next(iter(state["goals"]))
        else:
            raise GoalFlowError("recovery requires an explicit unambiguous Goal")
    goal = runtime.goal(state, goal_id)
    current = goal.get("current_stage_id")
    active_runs = [] if current is None else [run_id for run_id in goal["stages"][current]["run_ids"] if goal["runs"][run_id]["status"] not in {"succeeded", "failed", "blocked", "partial", "cancelled"}]
    action = "append_stage" if current is None else ("reconcile_writer" if state["writer_slot"] else "inspect_active_runs")
    return {"goal_id": goal_id, "goal_status": goal["status"], "current_stage_id": current, "unfinished_run_ids": active_runs, "writer_slot": state["writer_slot"], "next_action": action}


def command_goal(args: argparse.Namespace) -> dict[str, Any]:
    runtime = Runtime(Path(args.project_root))
    with runtime.mutation(f"goal {args.goal_action}", args.expected_revision) as state:
        base = state["revision"]
        if args.goal_action == "create":
            require_id(args.goal_id, "goal_id")
            if args.goal_id in state["goals"]:
                raise GoalFlowError("Goal already exists")
            goal = {"schema_version": 1, "record_type": "goalflow_goal", "goal_id": args.goal_id, "objective": args.objective, "status": "draft", "revision": 0, "stage_order": [], "stages": {}, "runs": {}, "current_stage_id": None, "issues": []}
            runtime.commit_goal(state, goal, base_revision=base)
        elif args.goal_action == "select":
            runtime.goal(state, args.goal_id)
            state["selected_goal_id"] = args.goal_id
            runtime.commit(state, base_revision=base)
        else:
            goal = runtime.goal(state, args.goal_id)
            if goal["status"] not in {"completed", "cancelled"}:
                raise GoalFlowError("only completed or cancelled Goals may be archived")
            goal["status"] = "archived"
            goal["revision"] += 1
            runtime.commit_goal(state, goal, base_revision=base)
    return {"status": args.goal_action, "goal_id": args.goal_id, "revision": args.expected_revision + 1}


def command_stage(args: argparse.Namespace) -> dict[str, Any]:
    runtime = Runtime(Path(args.project_root))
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
            if stage["kind"] == "validation" and args.status == "succeeded" and not has_accepted_validator(goal, stage, runtime):
                raise GoalFlowError("Validation Stage success requires a distinct accepted Validator Run")
            stage["status"] = args.status
            stage["revision"] += 1
        goal["revision"] += 1
        runtime.commit_goal(state, goal, base_revision=base)
    return {"status": args.stage_action, "goal_id": args.goal_id, "stage_id": args.stage_id, "revision": args.expected_revision + 1}


def command_run(args: argparse.Namespace) -> dict[str, Any]:
    runtime = Runtime(Path(args.project_root))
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
            if manifest["project_root_identity"] != project_identity(runtime.root) or manifest_input_drift(runtime.root, manifest):
                raise GoalFlowError("Run Manifest input/root drift")
            manifest_ref, manifest_hash = runtime.object_write(manifest)
            run = {"schema_version": 1, "record_type": "goalflow_run", "goal_id": args.goal_id, "stage_id": args.stage_id, "run_id": args.run_id, "objective": args.objective, "profile": args.profile, "actor_id": args.actor_id, "leaf_only": True, "writer": args.writer, "status": "prepared", "revision": 0, "manifest_ref": manifest_ref, "manifest_sha256": manifest_hash, "result_ref": None, "result_sha256": None, "retry_of": args.retry_of, "verifies_run_id": args.verifies_run_id}
            goal["runs"][args.run_id] = run
            stage["run_ids"].append(args.run_id)
        elif args.run_action == "start":
            run = goal["runs"].get(args.run_id)
            if not run or run["status"] != "prepared":
                raise GoalFlowError("Run is not prepared")
            manifest = read_json(contained_path(runtime.runtime, run["manifest_ref"], allow_missing=False))
            if manifest_input_drift(runtime.root, manifest):
                raise GoalFlowError("Run input drift")
            if run["writer"]:
                slot = state["writer_slot"]
                if not slot or (slot["goal_id"], slot["stage_id"], slot["run_id"]) != (args.goal_id, args.stage_id, args.run_id):
                    raise GoalFlowError("writer slot does not match Run")
            run["status"] = "running"
            run["revision"] += 1
        else:
            run = goal["runs"].get(args.run_id)
            if not run or run["status"] != "running":
                raise GoalFlowError("Run is not running")
            result = read_json(Path(args.result).resolve(strict=True), max_bytes=MAX_RESULT_BYTES)
            validate_result(result, expected=(args.goal_id, args.stage_id, args.run_id))
            if run["writer"] and state["writer_slot"] is None:
                raise GoalFlowError("writer checkpoint requires held writer slot")
            result_ref, result_hash = runtime.object_write(result)
            run["result_ref"] = result_ref
            run["result_sha256"] = result_hash
            run["status"] = "awaiting_validation" if result["status"] == "needs_review" else result["status"]
            run["revision"] += 1
        goal["revision"] += 1
        runtime.commit_goal(state, goal, base_revision=base)
    return {"status": args.run_action, "run_id": args.run_id, "revision": args.expected_revision + 1}


def command_lock(args: argparse.Namespace) -> dict[str, Any]:
    runtime = Runtime(Path(args.project_root))
    with runtime.mutation(f"lock {args.lock_action}", args.expected_revision) as state:
        base = state["revision"]
        if args.lock_action == "acquire":
            if state["writer_slot"] is not None:
                raise GoalFlowError("repository writer slot is already held")
            goal = runtime.goal(state, args.goal_id)
            run = goal["runs"].get(args.run_id)
            if not run or run["stage_id"] != args.stage_id or run["status"] != "prepared" or not run["writer"]:
                raise GoalFlowError("writer Run is not prepared")
            manifest = read_json(contained_path(runtime.runtime, run["manifest_ref"], allow_missing=False))
            declared = normalize_targets([item["path"] for item in manifest["outputs"] if item["kind"] == "project_deliverable"])
            targets = normalize_targets(args.target)
            if targets != declared:
                raise GoalFlowError("writer targets do not exactly match Run Manifest")
            state["writer_slot"] = {"goal_id": args.goal_id, "stage_id": args.stage_id, "run_id": args.run_id, "targets": targets, "targets_sha256": targets_digest(targets)}
        elif args.lock_action == "release":
            slot = state["writer_slot"]
            if not slot or (slot["goal_id"], slot["stage_id"], slot["run_id"]) != (args.goal_id, args.stage_id, args.run_id):
                raise GoalFlowError("writer slot identity mismatch")
            goal = runtime.goal(state, args.goal_id)
            if goal["runs"][args.run_id]["status"] not in {"awaiting_validation", "failed", "partial", "blocked"}:
                raise GoalFlowError("writer Run lacks checkpoint evidence")
            state["writer_slot"] = None
        else:
            if state["writer_slot"] is None:
                raise GoalFlowError("no writer slot requires reconciliation")
            raise GoalFlowError("reconciliation is decision-only; prepare a new explicit transaction")
        runtime.commit(state, base_revision=base)
    return {"status": args.lock_action, "revision": args.expected_revision + 1}


def command_accept(args: argparse.Namespace) -> dict[str, Any]:
    runtime = Runtime(Path(args.project_root))
    with runtime.mutation("accept record", args.expected_revision) as state:
        base = state["revision"]
        if state["writer_slot"] is not None:
            raise GoalFlowError("acceptance is blocked while writer slot is held")
        goal = runtime.goal(state, args.goal_id)
        validator = goal["runs"].get(args.validator_run_id)
        subject = goal["runs"].get(args.subject_run_id)
        if not validator or not subject or validator["run_id"] == subject["run_id"] or validator.get("actor_id") == subject.get("actor_id"):
            raise GoalFlowError("validator separation of duty failed")
        if validator.get("profile") != "Validator":
            raise GoalFlowError("acceptance requires the Validator profile")
        if validator.get("verifies_run_id") != subject["run_id"] or validator["status"] != "succeeded":
            raise GoalFlowError("validator Run is not a succeeded verifier of subject")
        result = read_json(contained_path(runtime.runtime, validator["result_ref"], allow_missing=False), max_bytes=MAX_RESULT_BYTES)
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


def command_migrate(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.project_root).resolve(strict=True)
    if args.migrate_action == "classify":
        return {"classification": classify_legacy_snapshot(read_json(Path(args.snapshot).resolve(strict=True)))}
    plan = read_json(Path(args.plan).resolve(strict=True))
    if plan.get("record_type") != "goalflow_migration_plan" or plan.get("project_root_identity") != project_identity(root):
        raise GoalFlowError("invalid migration plan or project identity")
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
    if supplied != sha256_bytes(canonical_bytes(attestation)) or attestation.get("plan_sha256") != sha256_bytes(canonical_bytes(plan)):
        raise GoalFlowError("attestation confirmation or plan binding mismatch")
    if digest != plan.get("legacy_snapshot_sha256") or attestation.get("legacy_snapshot_sha256") != digest:
        raise GoalFlowError("drift_before_commit")
    if args.migrate_action == "preflight":
        return {"status": "eligible", "h1": digest, "observed": observed, "next_action": "stage"}
    migration_id = require_id(plan["migration_id"], "migration_id")
    staging = root / f".codex-runtime.tmp-{migration_id}"
    if args.migrate_action == "stage":
        if staging.exists() or (root / ".codex-runtime").exists():
            raise GoalFlowError("migration staging or runtime target already exists")
        (staging / "migration" / "legacy").mkdir(parents=True)
        for entry in observed:
            source = contained_path(root, entry["path"], allow_missing=False)
            destination = staging / "migration" / "legacy" / entry["path"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            data = source.read_bytes()
            atomic_write(destination, data, refuse_existing=True)
        atomic_json(staging / "migration" / "import-manifest.json", {"record_type": "goalflow_import_manifest", "migration_id": migration_id, "h1": digest, "sources": observed}, refuse_existing=True)
        atomic_json(staging / "state.json", empty_runtime(root, f"migrated-{migration_id}"), refuse_existing=True)
        fsync_dir(staging)
        return {"status": "staged", "h1": digest, "staging": staging.name, "next_action": "validate"}
    if args.migrate_action == "validate":
        manifest = read_json(staging / "migration" / "import-manifest.json")
        candidate = read_json(staging / "state.json")
        validate_index(candidate, root)
        if manifest.get("h1") != digest:
            raise GoalFlowError("staged migration H1 mismatch")
        return {"status": "validated", "h1": digest, "next_action": "cutover"}
    if args.migrate_action == "cutover":
        if args.confirm_sha != sha256_bytes(canonical_bytes(plan)):
            raise GoalFlowError("migration plan confirmation mismatch")
        manifest = read_json(staging / "migration" / "import-manifest.json")
        if manifest.get("h1") != digest:
            raise GoalFlowError("drift_before_commit")
        _, h2 = snapshot_observation(root, plan.get("legacy_snapshot", []))
        if h2 != digest:
            raise GoalFlowError("drift_before_commit")
        checkpoint = contained_path(root, plan["legacy_checkpoint"], allow_missing=False)
        tombstone = {"record_type": "goalflow_legacy_authority_tombstone", "status": "revoked", "migration_id": migration_id, "plan_sha256": sha256_bytes(canonical_bytes(plan)), "legacy_checkpoint_sha256": sha256_file(checkpoint), "validated_new_root_sha256": sha256_file(staging / "state.json")}
        atomic_json(checkpoint, tombstone)
        for route in sorted(plan.get("routing", []), key=lambda item: item["path"]):
            route_path = contained_path(root, route["path"], allow_missing=False)
            if sha256_file(route_path) != route["before_sha256"]:
                raise GoalFlowError("quiescence_violation_after_H2")
            atomic_write(route_path, route["after_text"].encode("utf-8"))
        state = read_json(staging / "state.json")
        state["migration"] = {"status": "active", "authority_binding": {"migration_id": migration_id, "plan_sha256": sha256_bytes(canonical_bytes(plan)), "paths": [{"path": plan["legacy_checkpoint"], "sha256": sha256_file(checkpoint)}] + [{"path": item["path"], "sha256": sha256_file(contained_path(root, item["path"], allow_missing=False))} for item in plan.get("routing", [])]}, "mutation_count_since_cutover": 0}
        atomic_json(staging / "state.json", state)
        os.rename(staging, root / ".codex-runtime")
        fsync_dir(root)
        return {"status": "cutover", "h1": digest, "h2": h2, "authority": "goalflow"}
    if args.migrate_action == "rollback":
        runtime = Runtime(root)
        state = runtime.load()
        if state["migration"]["mutation_count_since_cutover"] != 0 or state["writer_slot"] is not None or (runtime.runtime / "mutation.lock").exists():
            raise GoalFlowError("rollback forbidden after mutation or while locked")
        raise GoalFlowError("rollback requires an exact separately authorized restore plan")
    raise GoalFlowError("unsupported migration action")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="goalflow", description="Deterministic GoalFlow v1 runtime CLI")
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--version", action="version", version=f"GoalFlow {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect", "validate", "list-goals"):
        sub.add_parser(name)
    recover = sub.add_parser("recover"); recover.add_argument("--goal-id")
    init = sub.add_parser("init"); init_sub = init.add_subparsers(dest="init_action", required=True)
    init_plan = init_sub.add_parser("plan"); init_plan.add_argument("--runtime-id", required=True)
    init_apply = init_sub.add_parser("apply"); init_apply.add_argument("--plan", required=True); init_apply.add_argument("--confirm-sha", required=True)
    goal = sub.add_parser("goal"); goal_sub = goal.add_subparsers(dest="goal_action", required=True)
    create = goal_sub.add_parser("create"); create.add_argument("--goal-id", required=True); create.add_argument("--objective", required=True); create.add_argument("--expected-revision", type=int, required=True)
    for action in ("select", "archive"):
        item = goal_sub.add_parser(action); item.add_argument("--goal-id", required=True); item.add_argument("--expected-revision", type=int, required=True)
    stage = sub.add_parser("stage"); stage_sub = stage.add_subparsers(dest="stage_action", required=True)
    append = stage_sub.add_parser("append"); append.add_argument("--goal-id", required=True); append.add_argument("--stage-id", required=True); append.add_argument("--kind", required=True); append.add_argument("--supersedes"); append.add_argument("--expected-revision", type=int, required=True)
    activate = stage_sub.add_parser("activate"); activate.add_argument("--goal-id", required=True); activate.add_argument("--stage-id", required=True); activate.add_argument("--expected-revision", type=int, required=True)
    checkpoint = stage_sub.add_parser("checkpoint"); checkpoint.add_argument("--goal-id", required=True); checkpoint.add_argument("--stage-id", required=True); checkpoint.add_argument("--status", required=True); checkpoint.add_argument("--expected-revision", type=int, required=True)
    run = sub.add_parser("run"); run_sub = run.add_subparsers(dest="run_action", required=True)
    prepare = run_sub.add_parser("prepare")
    for flag in ("goal-id", "stage-id", "run-id", "objective", "actor-id", "manifest"):
        prepare.add_argument(f"--{flag}", required=True)
    prepare.add_argument("--profile", choices=sorted(AGENT_PROFILES), required=True)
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
    accept = sub.add_parser("accept"); accept_sub = accept.add_subparsers(dest="accept_action", required=True); record = accept_sub.add_parser("record")
    for flag in ("goal-id", "validator-run-id", "subject-run-id", "verdict"): record.add_argument(f"--{flag}", required=True)
    record.add_argument("--expected-revision", type=int, required=True)
    migrate = sub.add_parser("migrate"); mig_sub = migrate.add_subparsers(dest="migrate_action", required=True)
    classify = mig_sub.add_parser("classify"); classify.add_argument("--snapshot", required=True)
    attest = mig_sub.add_parser("attest-quiescence"); attest.add_argument("--plan", required=True); attest.add_argument("--snapshot", required=True); attest.add_argument("--inventory", required=True); attest.add_argument("--stopped-label", action="append", required=True)
    for action in ("preflight", "stage", "validate", "cutover", "rollback"):
        item = mig_sub.add_parser(action); item.add_argument("--plan", required=True); item.add_argument("--attestation", required=True)
        if action == "cutover": item.add_argument("--confirm-sha", required=True)
    return parser


def dispatch(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "init": return command_init(args)
    if args.command in {"inspect", "validate", "list-goals", "recover"}: return command_read(args)
    if args.command == "goal": return command_goal(args)
    if args.command == "stage": return command_stage(args)
    if args.command == "run": return command_run(args)
    if args.command == "lock": return command_lock(args)
    if args.command == "accept": return command_accept(args)
    if args.command == "migrate": return command_migrate(args)
    raise GoalFlowError("unknown command")


def main(argv: list[str] | None = None) -> int:
    try:
        result = dispatch(build_parser().parse_args(argv))
        sys.stdout.buffer.write(canonical_bytes(result))
        return 0
    except GoalFlowError as exc:
        sys.stderr.write(f"goalflow: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
