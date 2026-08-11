#!/usr/bin/env python3
"""Deterministic, offline GoalFlow structural-efficiency gate.

The gate evaluates declared workload topology and locally derived byte counts.  It
does not call a model or infer quality, quota, cost, token use, or service latency.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
CASE_RECORD_TYPE = "goalflow_efficiency_cases"
BASELINE_RECORD_TYPE = "goalflow_efficiency_baseline"
RESULT_RECORD_TYPE = "goalflow_efficiency_benchmark"
PROVENANCE = {"measured", "declared", "derived", "unavailable"}
TIERS = {"simple", "complex", "deep"}
PROFILES = {"Explorer", "Planner", "Executor", "Reviewer", "Validator"}
EFFORTS = {"low", "medium", "high"}
VALIDATION_STRENGTHS = {"independent", "self_attested", "none"}
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
ID_RE = re.compile(r"^EFF-[0-9]{2}(?:-[LMH])?$")
REQUIRED_BEHAVIORS = {
    "markdown_checksum",
    "vcs_safe_packaging",
    "read_only_review",
    "immutable_input_reuse",
    "homogeneous_batch",
    "retry_lock_coordination",
    "compact_terminal_handoff",
    "route_calibration_low",
    "route_calibration_medium",
    "route_calibration_high",
    "dual_control_fail_closed",
}
METRIC_NAMES = {
    "run_count",
    "semantic_total_bytes",
    "semantic_unique_bytes",
    "semantic_repeated_bytes",
    "control_record_bytes",
    "manifest_file_count",
    "discovery_scan_count",
    "compact_recovery_bytes",
    "elapsed_ns",
}
UNAVAILABLE_CLAIMS = {
    "live_model_quality",
    "live_quota",
    "live_cost",
    "token_usage",
    "service_latency",
}


class EfficiencyError(ValueError):
    """Raised when a case, baseline, or gate input fails closed."""


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EfficiencyError(f"unable to read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise EfficiencyError(f"JSON root must be an object: {path}")
    return value


def metric(value: Any, provenance: str) -> dict[str, Any]:
    if provenance not in PROVENANCE:
        raise EfficiencyError(f"invalid provenance: {provenance}")
    if provenance == "unavailable" and value is not None:
        raise EfficiencyError("unavailable metrics must have null values")
    return {"value": value, "provenance": provenance}


def _require_keys(value: Any, required: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != required:
        actual = set(value) if isinstance(value, dict) else set()
        raise EfficiencyError(f"{label} fields are incomplete or unknown: {sorted(actual ^ required)}")
    return value


def _validate_metric(value: Any, label: str, *, integer: bool = False) -> None:
    _require_keys(value, {"value", "provenance"}, label)
    if value["provenance"] not in PROVENANCE:
        raise EfficiencyError(f"{label} has invalid provenance")
    if value["provenance"] == "unavailable":
        if value["value"] is not None:
            raise EfficiencyError(f"{label} unavailable value must be null")
    elif integer and (not isinstance(value["value"], int) or isinstance(value["value"], bool) or value["value"] < 0):
        raise EfficiencyError(f"{label} must be a nonnegative integer")


def _materialize_fixture(item: dict[str, Any]) -> bytes:
    fixture = _require_keys(item["fixture"], {"kind", "text", "count"}, f"input {item['id']} fixture")
    if fixture["kind"] not in {"literal_utf8", "repeat_utf8"}:
        raise EfficiencyError(f"input {item['id']} fixture kind is unsupported")
    if not isinstance(fixture["text"], str) or not isinstance(fixture["count"], int) or isinstance(fixture["count"], bool) or not 1 <= fixture["count"] <= 1_000_000:
        raise EfficiencyError(f"input {item['id']} fixture is unbounded")
    if fixture["kind"] == "literal_utf8" and fixture["count"] != 1:
        raise EfficiencyError(f"input {item['id']} literal count must be one")
    return (fixture["text"] * fixture["count"]).encode("utf-8")


def _validate_input(item: Any, case_id: str) -> None:
    required = {"id", "path", "fixture", "bytes", "sha256", "provenance"}
    _require_keys(item, required, f"case {case_id} input")
    if not isinstance(item["id"], str) or not item["id"] or not isinstance(item["path"], str) or not item["path"]:
        raise EfficiencyError(f"case {case_id} input identity/path is invalid")
    if item["provenance"] != "declared":
        raise EfficiencyError(f"case {case_id} fixture inputs must be declared")
    content = _materialize_fixture(item)
    if item["bytes"] != len(content) or item["sha256"] != sha256_bytes(content):
        raise EfficiencyError(f"case {case_id} input {item['id']} bytes/hash mismatch")


def _validate_plan(case: dict[str, Any]) -> None:
    case_id = case["id"]
    plan = _require_keys(
        case["plan"],
        {
            "runs", "outputs", "writer_lock_expected", "independent_validation",
            "discovery_paths", "compact_recovery", "signals",
        },
        f"case {case_id} plan",
    )
    input_ids = {item["id"] for item in case["inputs"]}
    if not isinstance(plan["runs"], list) or not plan["runs"]:
        raise EfficiencyError(f"case {case_id} must declare at least one Run")
    seen_runs: set[str] = set()
    for run in plan["runs"]:
        _require_keys(run, {"id", "role", "writer", "input_ids", "profile", "effort"}, f"case {case_id} Run")
        if run["id"] in seen_runs or not isinstance(run["id"], str) or not run["id"]:
            raise EfficiencyError(f"case {case_id} Run IDs must be nonempty and unique")
        seen_runs.add(run["id"])
        if run["role"] not in {"execute", "review", "validate", "recover", "preflight"}:
            raise EfficiencyError(f"case {case_id} Run role is invalid")
        if not isinstance(run["writer"], bool) or run["profile"] not in PROFILES or run["effort"] not in EFFORTS:
            raise EfficiencyError(f"case {case_id} Run route is invalid")
        if not isinstance(run["input_ids"], list) or any(item not in input_ids for item in run["input_ids"]):
            raise EfficiencyError(f"case {case_id} Run references unknown inputs")
    if not isinstance(plan["outputs"], list) or any(
        not isinstance(item, dict)
        or set(item) != {"path", "sha256"}
        or not isinstance(item["path"], str)
        or not HASH_RE.fullmatch(item["sha256"])
        for item in plan["outputs"]
    ):
        raise EfficiencyError(f"case {case_id} outputs are invalid")
    if not isinstance(plan["writer_lock_expected"], bool) or not isinstance(plan["independent_validation"], bool):
        raise EfficiencyError(f"case {case_id} topology booleans are invalid")
    if not isinstance(plan["discovery_paths"], list) or any(not isinstance(path, str) for path in plan["discovery_paths"]):
        raise EfficiencyError(f"case {case_id} discovery paths are invalid")
    if plan["compact_recovery"] is not None and not isinstance(plan["compact_recovery"], dict):
        raise EfficiencyError(f"case {case_id} compact recovery must be an object or null")
    if not isinstance(plan["signals"], dict):
        raise EfficiencyError(f"case {case_id} signals must be an object")


def validate_cases(document: dict[str, Any]) -> dict[str, Any]:
    _require_keys(document, {"schema_version", "record_type", "floor", "coverage_requirements", "cases"}, "case document")
    if document["schema_version"] != SCHEMA_VERSION or document["record_type"] != CASE_RECORD_TYPE:
        raise EfficiencyError("unsupported efficiency case schema")
    if not isinstance(document["floor"], int) or isinstance(document["floor"], bool) or document["floor"] < 8:
        raise EfficiencyError("efficiency case floor must be at least eight")
    coverage = _require_keys(document["coverage_requirements"], {"tiers", "behaviors"}, "coverage requirements")
    if set(coverage["tiers"]) != TIERS or set(coverage["behaviors"]) != REQUIRED_BEHAVIORS:
        raise EfficiencyError("coverage requirements do not match the accepted scope")
    cases = document["cases"]
    if not isinstance(cases, list) or len(cases) < document["floor"]:
        raise EfficiencyError("case count is below the declared floor")
    ids: set[str] = set()
    seen_tiers: set[str] = set()
    seen_behaviors: set[str] = set()
    for case in cases:
        required = {
            "id", "tier", "purpose", "behaviors", "initial_state", "inputs",
            "expected_outputs", "expected_topology", "expected_route", "budgets",
            "plan", "expected_assertions", "failure_signals", "validation",
            "before_metrics", "provenance",
        }
        _require_keys(case, required, "efficiency case")
        case_id = case["id"]
        if not isinstance(case_id, str) or not ID_RE.fullmatch(case_id) or case_id in ids:
            raise EfficiencyError("case IDs must be stable, unique EFF identifiers")
        ids.add(case_id)
        if case["tier"] not in TIERS:
            raise EfficiencyError(f"case {case_id} tier is invalid")
        seen_tiers.add(case["tier"])
        if not isinstance(case["purpose"], str) or not case["purpose"]:
            raise EfficiencyError(f"case {case_id} purpose is required")
        if not isinstance(case["behaviors"], list) or not case["behaviors"] or any(item not in REQUIRED_BEHAVIORS for item in case["behaviors"]):
            raise EfficiencyError(f"case {case_id} behavior coverage is invalid")
        seen_behaviors.update(case["behaviors"])
        if not isinstance(case["initial_state"], dict) or not case["initial_state"]:
            raise EfficiencyError(f"case {case_id} initial state is required")
        if not isinstance(case["inputs"], list) or not case["inputs"]:
            raise EfficiencyError(f"case {case_id} inputs are required")
        for item in case["inputs"]:
            _validate_input(item, case_id)
        _validate_plan(case)
        if case["expected_outputs"] != case["plan"]["outputs"]:
            raise EfficiencyError(f"case {case_id} exact outputs do not match the plan")
        topology = _require_keys(case["expected_topology"], {"run_count", "writer_count", "independent_validator_count"}, f"case {case_id} topology")
        if any(not isinstance(topology[name], int) or isinstance(topology[name], bool) or topology[name] < 0 for name in topology):
            raise EfficiencyError(f"case {case_id} topology values must be nonnegative integers")
        route = _require_keys(case["expected_route"], {"profile", "effort", "provenance"}, f"case {case_id} route")
        if route["profile"] not in PROFILES or route["effort"] not in EFFORTS or route["provenance"] != "declared":
            raise EfficiencyError(f"case {case_id} expected route is invalid")
        if not isinstance(case["budgets"], dict) or set(case["budgets"]) != {f"{name}_max" for name in METRIC_NAMES}:
            raise EfficiencyError(f"case {case_id} budgets are incomplete")
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in case["budgets"].values()):
            raise EfficiencyError(f"case {case_id} budgets must be nonnegative integers")
        if not isinstance(case["expected_assertions"], list) or not case["expected_assertions"]:
            raise EfficiencyError(f"case {case_id} assertions are required")
        if not isinstance(case["failure_signals"], list) or not case["failure_signals"] or any(not isinstance(item, str) or not item for item in case["failure_signals"]):
            raise EfficiencyError(f"case {case_id} failure signals are required")
        validation = _require_keys(case["validation"], {"method", "checks"}, f"case {case_id} validation")
        if validation["method"] != "offline_deterministic" or not isinstance(validation["checks"], list) or not validation["checks"]:
            raise EfficiencyError(f"case {case_id} validation method is invalid")
        if set(case["before_metrics"]) != METRIC_NAMES:
            raise EfficiencyError(f"case {case_id} before metrics are incomplete")
        for name, value in case["before_metrics"].items():
            _validate_metric(value, f"case {case_id} before {name}", integer=True)
        if any(value != {"value": None, "provenance": "unavailable"} for value in case["before_metrics"].values()):
            raise EfficiencyError(f"case {case_id} before metrics must remain unavailable without measurements")
        provenance = _require_keys(case["provenance"], {"inputs", "budgets", "topology", "route", "structural_metrics", "elapsed"}, f"case {case_id} provenance")
        if provenance != {
            "inputs": "declared", "budgets": "declared", "topology": "declared",
            "route": "declared", "structural_metrics": "derived", "elapsed": "measured",
        }:
            raise EfficiencyError(f"case {case_id} provenance is invalid")
    if seen_tiers != TIERS or seen_behaviors != REQUIRED_BEHAVIORS:
        raise EfficiencyError("case set does not cover every required tier and behavior")
    return document


def _derive_metrics(case: dict[str, Any]) -> tuple[dict[str, int], list[str], str]:
    catalog = {item["id"]: item for item in case["inputs"]}
    total = 0
    unique = 0
    seen: set[str] = set()
    manifest_count = 0
    assignments: list[str] = []
    for run in case["plan"]["runs"]:
        assignments.append(f"{run['profile']}/{run['effort']}")
        for input_id in run["input_ids"]:
            item = catalog[input_id]
            total += item["bytes"]
            manifest_count += 1
            if item["sha256"] not in seen:
                seen.add(item["sha256"])
                unique += item["bytes"]
    compact = case["plan"]["compact_recovery"]
    metrics = {
        "run_count": len(case["plan"]["runs"]),
        "semantic_total_bytes": total,
        "semantic_unique_bytes": unique,
        "semantic_repeated_bytes": total - unique,
        "control_record_bytes": len(canonical_bytes({"runs": case["plan"]["runs"], "signals": case["plan"]["signals"]})),
        "manifest_file_count": manifest_count,
        "discovery_scan_count": len(case["plan"]["discovery_paths"]),
        "compact_recovery_bytes": 0 if compact is None else len(canonical_bytes(compact)),
        "elapsed_ns": 0,
    }
    validators = sum(1 for run in case["plan"]["runs"] if run["role"] == "validate")
    validation_strength = "independent" if case["plan"]["independent_validation"] and validators else ("self_attested" if validators else "none")
    return metrics, assignments, validation_strength


def _assert_case(case: dict[str, Any], metrics: dict[str, int], validation_strength: str) -> list[str]:
    plan = case["plan"]
    signals = plan["signals"]
    checks: dict[str, bool] = {
        "checksum_exact": bool(plan["outputs"]) and all(HASH_RE.fullmatch(item["sha256"]) for item in plan["outputs"]),
        "validation_required": validation_strength == "independent",
        "vcs_default_exclusion": signals.get("vcs_excluded") is True and signals.get("unsafe_entries_rejected") is True,
        "no_writer_lock": not any(run["writer"] for run in plan["runs"]) and plan["writer_lock_expected"] is False,
        "immutable_reuse": metrics["semantic_repeated_bytes"] > 0 and signals.get("reobserve_inputs") is True and signals.get("drift_rejected") is True,
        "homogeneous_batch": signals.get("batch_size", 0) >= 3 and sum(1 for run in plan["runs"] if run["writer"]) == 1,
        "retry_lock_separation": signals.get("retry_new_id") is True and signals.get("no_writer_overlap") is True and signals.get("lock_not_stolen") is True,
        "compact_handoff": metrics["compact_recovery_bytes"] <= 16_384 and signals.get("no_sensitive_fields") is True and signals.get("new_task_handoff") is True,
        "route_calibration": signals.get("offline_static_route") is True,
        "dual_control_fail_closed": signals.get("unknown_schema_rejected") is True and signals.get("h1_h2_drift_rejected") is True and signals.get("source_rewritten") is False,
    }
    failures: list[str] = []
    for assertion in case["expected_assertions"]:
        _require_keys(assertion, {"id", "expected"}, f"case {case['id']} assertion")
        assertion_id = assertion["id"]
        if assertion_id not in checks or assertion["expected"] is not True or not checks[assertion_id]:
            failures.append(f"assertion:{assertion_id}")
    return failures


def evaluate_case(case: dict[str, Any]) -> dict[str, Any]:
    started = time.monotonic_ns()
    metrics, assignments, validation_strength = _derive_metrics(case)
    failures = _assert_case(case, metrics, validation_strength)
    topology = case["expected_topology"]
    actual_topology = {
        "run_count": metrics["run_count"],
        "writer_count": sum(1 for run in case["plan"]["runs"] if run["writer"]),
        "independent_validator_count": sum(1 for run in case["plan"]["runs"] if run["role"] == "validate" and case["plan"]["independent_validation"]),
    }
    if actual_topology != topology:
        failures.append("topology:mismatch")
    primary = case["plan"]["runs"][0]
    if (primary["profile"], primary["effort"]) != (case["expected_route"]["profile"], case["expected_route"]["effort"]):
        failures.append("route:mismatch")
    elapsed = max(0, time.monotonic_ns() - started)
    metrics["elapsed_ns"] = elapsed
    for name, value in metrics.items():
        if value > case["budgets"][f"{name}_max"]:
            failures.append(f"budget:{name}")
    candidate_metrics = {
        name: metric(value, "measured" if name == "elapsed_ns" else "derived")
        for name, value in metrics.items()
    }
    return {
        "case_id": case["id"],
        "tier": case["tier"],
        "behaviors": case["behaviors"],
        "status": "pass" if not failures else "fail",
        "failures": failures,
        "before": case["before_metrics"],
        "candidate": candidate_metrics,
        "model_assignments": metric(assignments, "declared"),
        "validation_strength": metric(validation_strength, "derived"),
        "non_claims": {name: metric(None, "unavailable") for name in sorted(UNAVAILABLE_CLAIMS)},
    }


def validate_baseline(document: dict[str, Any]) -> dict[str, Any]:
    _require_keys(document, {"schema_version", "record_type", "baseline_id", "source", "definitions", "metrics", "non_claims"}, "baseline")
    if document["schema_version"] != SCHEMA_VERSION or document["record_type"] != BASELINE_RECORD_TYPE:
        raise EfficiencyError("unsupported baseline schema")
    if document["baseline_id"] != "controlled-handoff-2026-08-05":
        raise EfficiencyError("unexpected baseline identity")
    if not isinstance(document["source"], dict) or not isinstance(document["definitions"], dict):
        raise EfficiencyError("baseline source/definitions are invalid")
    for name, value in document["metrics"].items():
        _validate_metric(value, f"baseline {name}", integer=name not in {"model_assignments", "validation_strength"})
    if set(document["non_claims"]) != UNAVAILABLE_CLAIMS:
        raise EfficiencyError("baseline non-claims are incomplete")
    for name, value in document["non_claims"].items():
        _validate_metric(value, f"baseline non-claim {name}")
        if value != {"value": None, "provenance": "unavailable"}:
            raise EfficiencyError(f"baseline {name} must remain unavailable")
    return document


def run_benchmark(cases_document: dict[str, Any], baseline_document: dict[str, Any]) -> dict[str, Any]:
    validate_cases(cases_document)
    validate_baseline(baseline_document)
    rows = [evaluate_case(case) for case in cases_document["cases"]]
    deterministic_view = [
        {key: value for key, value in row.items() if key != "candidate"}
        | {"candidate": {name: value for name, value in row["candidate"].items() if name != "elapsed_ns"}}
        for row in rows
    ]
    tier_counts = {tier: sum(row["tier"] == tier for row in rows) for tier in sorted(TIERS)}
    behavior_coverage = sorted({behavior for row in rows for behavior in row["behaviors"]})
    return {
        "schema_version": SCHEMA_VERSION,
        "record_type": RESULT_RECORD_TYPE,
        "status": "pass" if all(row["status"] == "pass" for row in rows) else "fail",
        "summary": {
            "case_count": len(rows),
            "floor": cases_document["floor"],
            "tier_counts": tier_counts,
            "behavior_coverage": behavior_coverage,
            "passed": sum(row["status"] == "pass" for row in rows),
            "failed": sum(row["status"] != "pass" for row in rows),
        },
        "baseline": baseline_document,
        "rows": rows,
        "structural_digest": sha256_bytes(canonical_bytes(deterministic_view)),
        "reproducibility": {
            "structural_fields": "deterministic",
            "elapsed_ns": "locally measured and excluded from structural_digest",
            "network_or_model_calls": False,
        },
    }
