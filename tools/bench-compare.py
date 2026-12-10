#!/usr/bin/env python3
from __future__ import annotations
import argparse, json, math
from decimal import Decimal, InvalidOperation
from pathlib import Path

def load(p): return json.loads(Path(p).read_text())

def tok(m):
    operation=m.get("operation_usage")
    u=(operation.get("usage") or {}) if isinstance(operation,dict) else (m.get("usage") or {})
    # Keep reasoning separate; client versions may account it differently in output_tokens.
    fields=("input_tokens","cached_input_tokens","output_tokens","reasoning_output_tokens")
    turns=None if isinstance(operation,dict) else m.get("per_turn_usage")
    def value(k):
        # Older metrics filled missing fields with zero. Their retained turn
        # records let us distinguish a measured zero from unavailable usage.
        if turns is not None and (not turns or any(not isinstance(t,dict) or type(t.get(k)) is not int for t in turns)):
            return None
        v=u.get(k)
        return v if type(v) is int and v>=0 else None
    return tuple(value(k) for k in fields)


def acceptance(m):
    worker=m.get("codex_exit_code")
    evaluation=m.get("eval_exit_code")
    if (type(worker) is int and worker!=0) or (type(evaluation) is int and evaluation!=0):
        return "FAIL"
    return "PASS" if (type(worker) is int and worker==0 and
                      isinstance(m.get("eval_command"),str) and m["eval_command"].strip() and
                      type(evaluation) is int and evaluation==0) else "UNVERIFIED"


def duration(value):
    if type(value) not in (int,float) or value<0:
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def timings(m):
    """Never infer a measured loop from legacy worker/evaluation durations."""
    worker=duration(m.get("wall_seconds"))
    evaluation=duration(m.get("eval_wall_seconds"))
    loop=duration(m.get("loop_wall_seconds"))
    if (worker is None or evaluation is None or loop is None or
            loop < worker + evaluation or acceptance(m)!="PASS"):
        loop=None
    return worker,evaluation,loop


def seconds(value):
    return f"{value:.1f}" if value is not None else "unavailable"


def display(v): return str(v) if v is not None else "unavailable"

def estimate_cost(tokens, rates):
    """API-equivalent estimate; input_tokens includes cached_input_tokens."""
    i,c,o,_=tokens
    if any(v is None for v in (i,c,o)) or c>i:
        return None
    return ((i-c)*rates[0]+c*rates[1]+o*rates[2])/Decimal(1_000_000)

def recorded_cost(m, kind):
    """Actual and estimated prices remain distinct and in their reported currency."""
    entry=((m.get("operation_usage") or {}).get("cost") or {}).get(kind) or {}
    value=entry.get("amount")
    currency=entry.get("currency")
    if value is None or not isinstance(currency,str) or not currency:
        return "unavailable"
    try:
        number=nonnegative_decimal(str(value))
    except argparse.ArgumentTypeError:
        return "unavailable"
    return f"{number} {currency}"


def nonnegative_decimal(value):
    try:
        number=Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("rate must be a nonnegative number") from exc
    if not number.is_finite() or number<0:
        raise argparse.ArgumentTypeError("rate must be a nonnegative number")
    return number

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("metrics",nargs="+")
    ap.add_argument("--input-per-million", type=nonnegative_decimal)
    ap.add_argument("--cached-input-per-million", type=nonnegative_decimal)
    ap.add_argument("--output-per-million", type=nonnegative_decimal)
    ns=ap.parse_args()
    prices=(ns.input_per_million,ns.cached_input_per_million,ns.output_per_million)
    if any(v is not None for v in prices) and any(v is None for v in prices):
        ap.error("supply all three rates for a cost estimate")
    ms=[load(p) for p in ns.metrics]
    price_col=" API-equivalent cost |" if prices[0] is not None else ""
    price_rule="---:|" if prices[0] is not None else ""
    print(f"| label | accept | worker s | input | cached | cache % | output | reasoning | turns | commands | changed files | peak root input | compactions | actual cost | recorded estimate |{price_col} eval s | passing-eval observed loop s |")
    print(f"|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|{price_rule}---:|---:|")
    for m in ms:
        i,c,o,r=tok(m); ratio=f"{100*c/i:.1f}%" if i is not None and c is not None and i>0 else "unavailable"
        accept=acceptance(m)
        worker,evaluation,loop=timings(m)
        q=m["counts"]; g=m["git"]
        root=m.get("root_responses") or {}
        peak=root.get("peak_input_tokens")
        compactions=root.get("compaction_count")
        price=estimate_cost((i,c,o,r),prices) if prices[0] is not None else None
        extra=f" {price:.4f} |" if price is not None else " unavailable |" if prices[0] is not None else ""
        print(f"| {m['label']} | {accept} | {seconds(worker)} | {display(i)} | {display(c)} | {ratio} | {display(o)} | {display(r)} | {q['turns']} | {q['commands']} | {g['changed_files']} | {display(peak)} | {display(compactions)} | {recorded_cost(m,"actual")} | {recorded_cost(m,"estimated")} |{extra} {seconds(evaluation)} | {seconds(loop)} |")
if __name__=="__main__": main()
