"""Plan independent session prefixes, then check retained evidence offline."""

from collections import defaultdict

from . import budget
from .engine import evidence
from .protocol import checkpoints, digest, identifier, require, string_ids

POLICY = "context-replay-lab/budget-policy-v1"
REPORT = "context-replay-lab/budget-replay-v1"
MAX_PROBES = 32
MAX_EXACT_WORK = 4 * budget.EXACT_UNITS * (budget.EXACT_LIMIT + 1)
FIELDS = {"cost", "priority", "group", "choice", "must_keep", "supersedes"}


def _metadata(events, settings):
    """Replace identifiers with session-local ordinals. Never copy replay text."""
    streams = defaultdict(list)
    groups, choices, ids = defaultdict(dict), defaultdict(dict), defaultdict(dict)
    epochs, opened = defaultdict(int), {}
    prefixes = []
    for event in events:
        session = event["session"]
        stream = streams[session]
        if "probe" in event:
            require(stream, "budget replay needs prior messages in the probe session")
            prefixes.append((tuple(ids[session]), stream.copy()))
            epochs[session] += 1
            continue
        mid = event["id"]
        meta = settings[mid]
        require(isinstance(meta, dict) and set(meta) <= FIELDS, "invalid budget metadata fields")
        local = {k: meta[k] for k in ("cost", "priority", "must_keep") if k in meta}
        for field, names in (("group", groups[session]), ("choice", choices[session])):
            if field in meta:
                key = meta[field]
                require(identifier(key), f"invalid budget {field}")
                local[field] = names.setdefault(key, f"{field[0]}{len(names)}")
        # A later member would retroactively change a unit at a previous probe.
        if "group" in local:
            epoch = epochs[session]
            require(opened.setdefault((session, local["group"]), epoch) == epoch,
                    "a group cannot span a probe in its own session")
        if "supersedes" in meta:
            targets = string_ids(meta["supersedes"], "supersedes")
            require(targets <= ids[session].keys(), "supersedes needs earlier same-session IDs")
            local["supersedes"] = [ids[session][key] for key in meta["supersedes"]]
        local["id"] = ids[session][mid] = f"m{len(stream)}"
        stream.append(local)
    return streams.values(), prefixes


def _prepare(events, policy, limit, strategies):
    require(isinstance(events, list) and len(events) <= budget.MAX_MESSAGES + MAX_PROBES
            and all(isinstance(e, dict) for e in events), "invalid or oversized replay suite")
    count = sum("probe" in e for e in events)
    require(1 <= count <= MAX_PROBES and len(events) - count <= budget.MAX_MESSAGES,
            f"expected 1–{MAX_PROBES} probes and at most {budget.MAX_MESSAGES} messages")
    require(isinstance(policy, dict) and set(policy) == {"schema", "limit", "messages"}
            and policy["schema"] == POLICY and budget.valid_amount(policy["limit"])
            and isinstance(policy["messages"], dict), "invalid budget replay policy")
    limit = policy["limit"] if limit is None else limit
    require(budget.valid_amount(limit), "invalid replay budget limit")
    checks = list(checkpoints(events))
    settings = policy["messages"]
    require(settings.keys() == {e["id"] for e in events if "probe" not in e},
            "budget metadata must match every message ID exactly")
    streams, prefixes = _metadata(events, settings)

    def units(messages):
        case = {"schema": budget.SCHEMA, "limit": limit, "messages": messages}
        return tuple(budget.prepare(case)[0])

    for stream in streams:
        units(stream)  # Validate even unqueried sessions and messages after the last probe.
    prepared = [(names, units(prefix)) for names, prefix in prefixes]
    if "exact" in strategies:
        work = sum(len(items) * (limit + 1) for _, items in prepared)
        require(work <= MAX_EXACT_WORK, "exact replay work limit exceeded")
    return checks, prepared, limit


def _plan(units, limit, strategy):
    """The selector boundary contains only anonymous, immutable planner units."""
    selected, _ = budget._select(units, limit, strategy)
    chosen = [units[i] for i in selected]
    positions = sorted(int(mid[1:]) for u in chosen for mid in u.ids)
    return positions, sum(u.cost for u in chosen), sum(u.priority for u in chosen)


def run(events, policy, *, limit=None, strategies=budget.STRATEGIES, observations=False):
    require(isinstance(strategies, (tuple, list)) and strategies
            and all(s in budget.STRATEGIES for s in strategies), "invalid replay strategies")
    strategies = tuple(s for s in budget.STRATEGIES if s in strategies)
    require(not observations or len(strategies) == 1, "observations needs one strategy")
    checks, prepared, limit = _prepare(events, policy, limit, strategies)
    plans = []
    for number, (names, units) in enumerate(prepared, 1):
        row = {}
        for strategy in strategies:
            try:
                positions, spent, priority = _plan(units, limit, strategy)
            except ValueError as exc:
                raise ValueError(f"probe {number} ({strategy}): {exc}") from exc
            row[strategy] = {"kept": [names[i] for i in positions], "spent": spent,
                             "priority": priority}
        plans.append(row)

    # No checkpoint, answer key, request digest or previous score enters _plan.
    if observations:
        return [{"probe": check.name, "request_id": check.request["request_id"],
                 "history": row[strategies[0]]["kept"]} for check, row in zip(checks, plans)]
    summary = {s: dict.fromkeys(("pass", "fail", "hits", "required", "blocked"), 0)
               for s in strategies}
    results = []
    for check, plans_by_strategy in zip(checks, plans):
        for strategy, plan in plans_by_strategy.items():
            score = evidence(check, set(plan["kept"]), check.avoid)
            plan["evidence"] = score
            counts = summary[strategy]
            counts[score["status"]] += 1
            counts["hits"] += score["hits"]
            counts["required"] += len(check.required)
            counts["blocked"] += len(score["blocked"])
        results.append({"probe": check.name, "plans": plans_by_strategy})
    return {"schema": REPORT, "suite": digest(events), "policy": digest(dict(policy, limit=limit)),
            "limit": limit, "summary": summary, "results": results}


def markdown(report):
    lines = ["# Budget replay", "", f"Limit {report['limit']} per probe · supplied costs",
             "Evidence checks retained IDs only. No model ran.", "",
             f"Suite `{report['suite']}`", "", f"Policy `{report['policy']}`", "",
             "| Strategy | Pass | Fail | Required hits | Blocked IDs |",
             "|---|---:|---:|---:|---:|"]
    for strategy, totals in report["summary"].items():
        lines.append(f"| {strategy} | {totals['pass']} | {totals['fail']} | "
                     f"{totals['hits']}/{totals['required']} | {totals['blocked']} |")
    lines.extend(["", "| Probe | Strategy | Spent | Priority | Kept | Missing | Blocked | Evidence |",
                  "|---|---|---:|---:|---|---|---|---|"])
    for row in report["results"]:
        for strategy, plan in row["plans"].items():
            score = plan["evidence"]
            cells = [row["probe"], strategy, str(plan["spent"]), str(plan["priority"])]
            cells.extend(", ".join(ids) or "—" for ids in
                         (plan["kept"], score["missing"], score["blocked"]))
            lines.append("| " + " | ".join(cells + [score["status"]]) + " |")
    return "\n".join(lines)
