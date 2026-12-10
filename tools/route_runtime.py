#!/usr/bin/env python3
"""Choose a declared authorized route; never dispatch or infer host authority."""
import argparse
import copy
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path


PHASES = {"initial", "delegate", "retry", "quota", "resume"}
CONTROLS = ("model", "effort", "provider", "harness")


def within_spend(constraints, route):
    if "maxSpend" not in constraints:
        return True
    unit = constraints.get("spendUnit")
    if not isinstance(unit, str) or not unit or route.get("spendUnit") != unit:
        return False
    try:
        values = [Decimal(str(v)) for v in (constraints["maxSpend"], constraints.get("spent"), route.get("estimatedCharge"))]
    except InvalidOperation:
        return False
    return all(v.is_finite() and v >= 0 for v in values) and values[1] + values[2] <= values[0]


def continuation_errors(request, previous):
    if not isinstance(previous, dict) or previous.get("schema") != "runtime-route/v1" or previous.get("state") not in {"selected", "verified"}:
        return ["previous_handoff"]
    errors = []
    for key in ("sourceRevision", "authorityRevision", "nextCheck"):
        if request.get(key) != previous.get(key):
            errors.append("changed_" + key)
    old, new = previous.get("constraints"), request["constraints"]
    if not isinstance(old, dict):
        return errors + ["previous_constraints"]
    for key in ("spendPools", "dataClasses"):
        values = old.get(key)
        if not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values):
            return errors + ["previous_constraints"]
    if not set(new["spendPools"]).issubset(old["spendPools"]):
        errors.append("widened_spend_pools")
    if new["dataClasses"] != old.get("dataClasses"):
        errors.append("changed_data_boundary")
    for key in set(old) | set(new):
        if key not in {"spendPools", "maxSpend", "spent"} and old.get(key) != new.get(key):
            errors.append("changed_constraint:" + key)
    if "maxSpend" in old:
        try:
            before, after, used_before, used_after = [Decimal(str(v)) for v in (
                old["maxSpend"], new.get("maxSpend"), old.get("spent"), new.get("spent"))]
            if not all(v.is_finite() for v in (before, after, used_before, used_after)) or after > before or used_after < used_before:
                errors.append("widened_spend_ceiling")
        except InvalidOperation:
            errors.append("unknown_continuation_spend")
    return errors


def select_route(request, observed=None, previous=None):
    """Return a deterministic decision and unchanged constraints for a native adapter.

    Route preference is owner supplied, not a claimed cross-provider cost ranking.
    Missing capability/authority observations fail closed, including on resume.
    """
    if not isinstance(request, dict) or (observed is not None and not isinstance(observed, dict)):
        raise ValueError("request and observed runtime must be objects")
    if request.get("phase") not in PHASES:
        raise ValueError("phase must be initial, delegate, retry, quota or resume")
    constraints = request.get("constraints")
    if not isinstance(constraints, dict):
        raise ValueError("constraints must be an object")
    for key in ("spendPools", "dataClasses"):
        values = constraints.get(key)
        if not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values):
            raise ValueError(key + " must be an array of nonempty strings")
    if not isinstance(request.get("sourceRevision"), str) or not request["sourceRevision"]:
        raise ValueError("sourceRevision must identify the immutable execution input")
    revision = request.get("authorityRevision")
    if revision is not None and (not isinstance(revision, str) or not revision):
        raise ValueError("authorityRevision must be a nonempty string")
    receipt = {"schema": "runtime-route/v1", "phase": request["phase"],
               "authorityRevision": revision, "sourceRevision": request["sourceRevision"], "nextCheck": request.get("nextCheck"),
               "constraints": copy.deepcopy(constraints), "requested": None,
               "observed": copy.deepcopy(observed), "rejected": [], "unknown": []}
    if not revision or request.get("currentRevision") != revision:
        receipt["unknown"].append("current_authority")
    if not isinstance(receipt["nextCheck"], str) or not receipt["nextCheck"]:
        receipt["unknown"].append("next_check")
    if request["phase"] != "initial":
        receipt["unknown"].extend(continuation_errors(request, previous))
    routes = request.get("routes", [])
    if not isinstance(routes, list):
        raise ValueError("routes must be an array")
    ids = [route.get("id") for route in routes if isinstance(route, dict)]
    if len(ids) != len(routes) or any(not isinstance(i, str) or not i for i in ids) or len(ids) != len(set(ids)):
        raise ValueError("routes require unique nonempty ids")
    eligible = []
    for route in routes:
        reasons = []
        if route.get("authorized") is not True or route.get("authorityRevision") != revision:
            reasons.append("authorization")
        if route.get("available") is not True:
            reasons.append("availability")
        if any(not isinstance(route.get(k), str) or not route[k] for k in CONTROLS):
            reasons.append("requested_controls")
        support = route.get("supported")
        if not isinstance(support, dict) or any(support.get(k) is not True for k in CONTROLS):
            reasons.append("unsupported_or_unknown_controls")
        if not within_spend(constraints, route):
            reasons.append("spend_ceiling_or_unknown_charge")
        if route.get("spendPool") not in constraints.get("spendPools", []):
            reasons.append("spend_pool")
        if not isinstance(route.get("dataClasses"), list) or any(not isinstance(v, str) for v in route["dataClasses"]) or not set(constraints["dataClasses"]).issubset(route["dataClasses"]):
            reasons.append("data_boundary")
        if type(route.get("priority")) is not int or route["priority"] < 0:
            reasons.append("priority")
        if reasons:
            receipt["rejected"].append({"id": route["id"], "reasons": reasons})
        else:
            eligible.append(route)
    if eligible and not receipt["unknown"]:
        chosen = min(eligible, key=lambda r: (r["priority"], r["id"]))
        receipt["requested"] = copy.deepcopy(chosen)
    receipt["state"] = "selected" if receipt["requested"] else "blocked"
    if observed is None:
        receipt["unknown"].append("observed_runtime")
        if request["phase"] != "initial" and receipt["requested"]:
            receipt["state"] = "halted"
    else:
        receipt["unknown"].extend("observed_" + k for k in CONTROLS if not observed.get(k))
        receipt["runtimeMatches"] = bool(receipt["requested"]) and all(
            observed.get(k) == receipt["requested"][k] for k in CONTROLS)
        if receipt["requested"]:
            receipt["state"] = "verified" if receipt["runtimeMatches"] else "halted"
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--observed", type=Path)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    try:
        request = json.loads(args.request.read_text())
        observed = json.loads(args.observed.read_text()) if args.observed else None
        previous = json.loads(args.previous.read_text()) if args.previous else None
        result = select_route(request, observed, previous)
    except (ValueError, TypeError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result["state"] in {"selected", "verified"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
