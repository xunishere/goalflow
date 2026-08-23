"""Deterministic host-side routing simulation for integration acceptance tests.

This module deliberately does not claim to be a Pi or Codex host adapter.  It
exercises the contract a real host must implement around the GoalFlow CLI.
"""

from __future__ import annotations

from collections.abc import Callable
import datetime as datetime_module
import hashlib
from typing import Any


HOST_CANDIDATE_KEYS = {
    "target", "profiles", "resultProfiles", "weight", "active", "pending",
    "maxConcurrency", "enabled", "healthy", "circuitOpen", "cooldownUntil",
}
DECISION_KEYS = {
    "schema_version", "record_type", "request_id", "decision_time", "algorithm",
    "status", "reason", "eligible_candidate_count", "considered_candidate_ids",
    "selected_candidate_id",
}


class SimulatedHostRoutingError(RuntimeError):
    """The simulated host refused to create a native child."""


def _timestamp(value: Any) -> datetime_module.datetime:
    if not isinstance(value, str) or not value:
        raise SimulatedHostRoutingError("host routing timestamp is invalid")
    try:
        parsed = datetime_module.datetime.fromisoformat(
            value[:-1] + "+00:00" if value.endswith("Z") else value
        )
    except ValueError as exc:
        raise SimulatedHostRoutingError("host routing timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SimulatedHostRoutingError("host routing timestamp is invalid")
    return parsed.astimezone(datetime_module.timezone.utc)


def _capacity_request(
    host_snapshot: Any,
    *,
    request_id: str,
    decision_time: str,
    required_profile: str,
    result_profile: str,
) -> dict[str, Any]:
    if not isinstance(host_snapshot, list) or not host_snapshot:
        raise SimulatedHostRoutingError("host capacity snapshot is invalid")
    candidates: list[dict[str, Any]] = []
    targets: set[str] = set()
    for raw in host_snapshot:
        if not isinstance(raw, dict) or set(raw) != HOST_CANDIDATE_KEYS:
            raise SimulatedHostRoutingError("host candidate snapshot is invalid")
        target = raw["target"]
        if not isinstance(target, str) or not target or target in targets:
            raise SimulatedHostRoutingError("host candidate target is invalid")
        targets.add(target)
        candidates.append({
            "id": target,
            "profiles": raw["profiles"],
            "result_profiles": raw["resultProfiles"],
            "weight": raw["weight"],
            "active": raw["active"],
            "pending": raw["pending"],
            "max_concurrency": raw["maxConcurrency"],
            "enabled": raw["enabled"],
            "healthy": raw["healthy"],
            "circuit_open": raw["circuitOpen"],
            "cooldown_until": raw["cooldownUntil"],
        })
    return {
        "schema_version": 1,
        "record_type": "goalflow_route_request",
        "request_id": request_id,
        "decision_time": decision_time,
        "algorithm": {"name": "least_loaded", "choice_count": 2},
        "required": {"profile": required_profile, "result_profile": result_profile},
        "candidates": candidates,
    }


def _expected_decision(request: dict[str, Any]) -> dict[str, Any]:
    """Independently reproduce the deterministic least-loaded proposal contract."""
    decision_time = _timestamp(request["decision_time"])
    required = request["required"]
    request_id = request["request_id"]

    def tie(candidate: dict[str, Any]) -> tuple[str, str]:
        identity = candidate["id"]
        digest = hashlib.sha256(f"{request_id}:{identity}".encode("utf-8")).hexdigest()
        return digest, identity

    eligible: list[dict[str, Any]] = []
    try:
        for candidate in request["candidates"]:
            cooldown = candidate["cooldown_until"]
            cooldown_time = None if cooldown is None else _timestamp(cooldown)
            within_capacity = (
                candidate["max_concurrency"] is None
                or candidate["active"] + candidate["pending"] < candidate["max_concurrency"]
            )
            if (candidate["enabled"] and candidate["healthy"]
                    and not candidate["circuit_open"]
                    and required["profile"] in candidate["profiles"]
                    and required["result_profile"] in candidate["result_profiles"]
                    and within_capacity
                    and (cooldown_time is None or cooldown_time <= decision_time)):
                eligible.append(candidate)
    except (KeyError, TypeError) as exc:
        raise SimulatedHostRoutingError("host capacity snapshot is invalid") from exc
    eligible.sort(key=tie)
    algorithm = request["algorithm"]
    considered = (
        eligible
        if algorithm["name"] == "least_loaded"
        else eligible[:min(algorithm["choice_count"], len(eligible))]
    )
    selected = considered[0] if considered else None
    for candidate in considered[1:]:
        left = (candidate["active"] + candidate["pending"] + 1) * selected["weight"]
        right = (selected["active"] + selected["pending"] + 1) * candidate["weight"]
        if left < right or (left == right and tie(candidate) < tie(selected)):
            selected = candidate
    return {
        "schema_version": 1,
        "record_type": "goalflow_route_decision",
        "request_id": request_id,
        "decision_time": request["decision_time"],
        "algorithm": request["algorithm"],
        "status": "proposed" if selected else "blocked",
        "reason": None if selected else "NO_ELIGIBLE_CAPACITY",
        "eligible_candidate_count": len(eligible),
        "considered_candidate_ids": [candidate["id"] for candidate in considered],
        "selected_candidate_id": selected["id"] if selected else None,
    }


def _validated_selection(decision: Any, request: dict[str, Any]) -> str | None:
    if not isinstance(decision, dict) or set(decision) != DECISION_KEYS:
        raise SimulatedHostRoutingError("route decision schema is invalid")
    if decision != _expected_decision(request):
        raise SimulatedHostRoutingError("route decision does not match the capacity snapshot")
    return decision["selected_candidate_id"]


def route_then_spawn(
    host_snapshot: Any,
    *,
    request_id: str,
    decision_time: str,
    required_profile: str,
    result_profile: str,
    invoke_route: Callable[[dict[str, Any]], Any],
    reobserve: Callable[[], Any] | None = None,
    spawn: Callable[[str], Any],
) -> dict[str, Any]:
    """Exercise capacity adaptation, decision validation, then one simulated spawn."""
    request = _capacity_request(
        host_snapshot,
        request_id=request_id,
        decision_time=decision_time,
        required_profile=required_profile,
        result_profile=result_profile,
    )
    events: list[tuple[str, str]] = [("route", request_id)]
    try:
        decision = invoke_route(request)
    except Exception as exc:
        raise SimulatedHostRoutingError("route invocation failed") from exc
    selected = _validated_selection(decision, request)
    if selected is None:
        return {
            "request": request, "decision": decision,
            "events": events, "spawned_target": None,
        }
    events.append(("decision_validated", selected))
    if reobserve is None:
        raise SimulatedHostRoutingError("host admission re-observation is required")
    try:
        refreshed = _capacity_request(
            reobserve(),
            request_id=request_id,
            decision_time=decision_time,
            required_profile=required_profile,
            result_profile=result_profile,
        )
    except SimulatedHostRoutingError:
        raise
    except Exception as exc:
        raise SimulatedHostRoutingError("host admission re-observation failed") from exc
    original_by_id = {candidate["id"]: candidate for candidate in request["candidates"]}
    refreshed_by_id = {candidate["id"]: candidate for candidate in refreshed["candidates"]}
    if refreshed_by_id != original_by_id:
        raise SimulatedHostRoutingError("host admission state changed before spawn")
    spawn(selected)
    events.append(("spawn", selected))
    return {
        "request": request, "decision": decision,
        "events": events, "spawned_target": selected,
    }
