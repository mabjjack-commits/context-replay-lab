"""Deterministic reference policies and evidence-aware scoring."""

import re
from collections import Counter

from .protocol import checkpoints, digest, require

METRICS = ("history", "retrieval", "available", "answer")
STATES = ("pass", "fail", "unknown")
SCHEMA = "context-replay-lab/v1"


def terms(text):
    return set(re.findall(r"\w+", text.casefold()))


def simulate(request, window, top_k):
    """Keep recent same-session messages and optionally search the complete session."""
    messages = [m for m in request["messages"] if m["session"] == request["session"]]
    trace = {"history": [m["id"] for m in messages[-window:]] if window else []}
    if top_k is not None:
        query = terms(request["question"])
        ranked = sorted(
            ((len(query & terms(m["text"])), i, m["id"]) for i, m in enumerate(messages)),
            reverse=True,
        )
        trace["retrieved"] = [mid for score, _, mid in ranked[:top_k] if score]
    return trace


def evidence(check, observed, blocked):
    if observed is None:
        return {"status": "unknown"}
    missing = sorted(check.required - observed)
    violations = sorted(observed & blocked)
    return {
        "status": "fail" if missing or violations else "pass",
        "missing": missing,
        "blocked": violations,
        "hits": len(check.required) - len(missing),
        "observed": len(observed),
    }


def normalize(answer):
    return answer.strip().casefold()


def score(check, trace):
    foreign = {m["id"] for m in check.request["messages"]
               if m["session"] != check.request["session"]}

    def ids(key):
        if trace.get(key) is not None:
            return check.validate_ids(trace[key], key)
        return None

    history, retrieved = ids("history"), ids("retrieved")
    available = None if history is None or retrieved is None else history | retrieved
    answer = trace.get("answer")
    status = "unknown"
    if answer is not None:
        require(isinstance(answer, str), f"{check.name} answer must be a string or null")
        status = "pass" if normalize(answer) in map(normalize, check.answers) else "fail"
    return {
        "probe": check.name,
        "history": evidence(check, history, foreign),
        "retrieval": evidence(check, retrieved, foreign | check.avoid),
        "available": evidence(check, available, foreign),
        "answer": {"status": status},
    }


def summarize(rows):
    summary = {}
    for metric in METRICS:
        counts = Counter(row[metric]["status"] for row in rows)
        summary[metric] = {status: counts[status] for status in STATES}
    return summary


def run(events, records=None, window=4, top_k=None):
    rows = []
    if records is None:
        policy = {"mode": "simulation", "window": window, "top_k": top_k}
    else:
        policy = {"mode": "external", "observations": len(records)}
    for check in checkpoints(events):
        if records is None:
            trace = simulate(check.request, window, top_k)
        else:
            trace = records.get(check.name, {})
            if trace:
                require(trace["request_id"] == check.request["request_id"],
                        f"{check.name} request_id mismatch, export the suite again")
        rows.append(score(check, trace))
    if records is not None:
        require(not records.keys() - {row["probe"] for row in rows}, "unknown probe in observations")
    return {
        "schema": SCHEMA, "suite": digest(events), "policy": policy,
        "summary": summarize(rows), "results": rows,
    }
