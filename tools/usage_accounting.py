"""Normalize explicit operation usage without counting inclusive children twice."""
from decimal import Decimal, InvalidOperation

FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")


def amount(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result >= 0 else None
    except InvalidOperation:
        return None


def normalized(record):
    """Canonical totals include cached input and reasoning output exactly once."""
    usage = record.get("usage") or {}
    if not isinstance(usage, dict):
        usage = {}
    values = {k: usage.get(k) if type(usage.get(k)) is int and usage[k] >= 0 else None for k in FIELDS}
    for total, part, mode in (("input_tokens", "cached_input_tokens", "inputAccounting"),
                              ("output_tokens", "reasoning_output_tokens", "outputAccounting")):
        semantics = record.get(mode)
        if semantics not in ("inclusive", "partitioned") or values[total] is None:
            values[total] = None
        elif semantics == "partitioned":
            values[total] = values[total] + values[part] if values[part] is not None else None
        elif values[part] is not None and values[part] > values[total]:
            values[total] = None
    return values


def aggregate(events):
    """Aggregate one operation's explicit event partition, preserving unknowns.

    Each event has a unique id. `covers` lists other event ids already included
    by an inclusive aggregate. Selected records must have disjoint coverage.
    Retries/failed/child events remain chargeable; status never filters usage.
    """
    if not isinstance(events, list):
        raise ValueError("events must be an array")
    records, unknown = {}, []
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("id"), str) or not event["id"]:
            unknown.append("event_identity")
            continue
        identity = event["id"]
        if identity in records and records[identity] != event:
            unknown.append("conflicting_event:" + identity)
        records[identity] = event
    coverage = {}
    for identity, event in records.items():
        covers = event.get("covers")
        if not isinstance(covers, list) or any(not isinstance(i, str) for i in covers):
            unknown.append("coverage:" + identity)
            covers = []
        if len(covers) != len(set(covers)) or identity in covers:
            unknown.append("coverage:" + identity)
        coverage[identity] = set(covers)
        if not set(covers).issubset(records):
            unknown.append("missing_covered_events:" + identity)
    # Covers is transitive: an aggregate also includes a covered aggregate's
    # descendants. Cycles or intersecting independent aggregates are ambiguous.
    def closure(identity, trail):
        if identity in trail:
            unknown.append("coverage_cycle:" + identity)
            return set()
        result = {identity}
        for child in coverage.get(identity, set()):
            result.update(closure(child, trail | {identity}))
        return result
    expanded = {identity: closure(identity, set()) for identity in records}
    selected = [identity for identity in records if not any(
        identity in expanded[other] for other in records if other != identity)]
    occupied = set()
    for identity in selected:
        if occupied & expanded[identity]:
            unknown.append("overlapping_coverage:" + identity)
        occupied.update(expanded[identity])
    if set(records) != occupied:
        unknown.append("incomplete_partition")
    values = [normalized(records[i]) for i in selected]
    usage = {k: sum(v[k] for v in values) if values and all(v[k] is not None for v in values) and not unknown else None for k in FIELDS}
    structural_unknown = bool(unknown)
    costs = {}
    for kind in ("actual", "estimated"):
        entries = []
        for identity in selected:
            cost = records[identity].get("cost")
            entry = cost.get(kind) if isinstance(cost, dict) else None
            entries.append(entry if isinstance(entry, dict) else {})
        currencies = {e.get("currency") for e in entries if isinstance(e.get("currency"), str) and e["currency"]}
        amounts = [amount(e.get("amount")) for e in entries]
        complete = bool(entries) and not structural_unknown and len(currencies) == 1 and all(
            e.get("currency") in currencies and a is not None for e, a in zip(entries, amounts))
        if not complete:
            unknown.append(kind + "_cost")
        costs[kind] = {"amount": str(sum(amounts)) if complete else None,
                       "currency": next(iter(currencies)) if complete else None}
    return {"schema": "operation-usage/v1", "usage": usage, "cost": costs,
            "event_count": len(records), "charged_events": sorted(selected),
            "retry_events": sum(e.get("kind") == "retry" for e in records.values()),
            "child_events": sum(e.get("kind") == "child" for e in records.values()),
            "unknown": sorted(set(unknown + [k for k, v in usage.items() if v is None]))}
