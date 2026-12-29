"""Render safe diagnostics and compare matched probe-level outcomes."""

from .engine import METRICS, SCHEMA, STATES, summarize
from .protocol import DIGEST, identifier, require, string_ids
from .trajectory import ADAPTERS, MAX_EVENTS, MAX_LABELS, MAX_TURNS, MAX_WINDOW, REPORT


def trajectory_description(policy):
    limit = "all" if policy["window"] is None else policy["window"]
    if policy["adapter"]:
        source = f"closed-loop demo {policy['adapter']}"
    else:
        source = "supplied replies, reconstructed history"
    return f"Trajectory · {source} · window {limit} · trace {policy['transcript'][:12]}"


def markdown(report):
    policy = report["policy"]
    if policy["mode"] == "simulation":
        top = policy["top_k"]
        description = (f"Simulation with window {policy['window']} and "
                       f"top-k {top if top is not None else 'unobserved'}. No model was run.")
    elif policy["mode"] == "trajectory":
        description = trajectory_description(policy)
    else:
        description = f"External observations for {policy['observations']} probes."
    lines = [
        "# Context Replay Lab", "", description, "", f"Suite `{report['suite']}`", "",
        "| Metric | Pass | Fail | Unknown |", "|---|---:|---:|---:|",
    ]
    for metric, counts in report["summary"].items():
        lines.append(f"| {metric} | {counts['pass']} | {counts['fail']} | {counts['unknown']} |")
    lines.extend(["", "| Probe | History | Retrieval | Available | Answer | Evidence issues |",
                  "|---|---|---|---|---|---|"])
    for row in report["results"]:
        issues = []
        for metric in METRICS[:-1]:
            for kind in ("missing", "blocked"):
                ids = row[metric].get(kind, [])
                if ids:
                    issues.append(f"{metric} {kind} {', '.join(ids)}")
        cells = [row["probe"]] + [row[m]["status"] for m in METRICS] + [" / ".join(issues)]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def validate_cell(cell, metric):
    require(isinstance(cell, dict) and cell.get("status") in STATES, "invalid metric status")
    if metric == "answer" or cell["status"] == "unknown":
        require(set(cell) == {"status"}, "unexpected metric details")
        return
    require(set(cell) == {"status", "missing", "blocked", "hits", "observed"},
            "missing evidence details")
    missing = string_ids(cell["missing"], "missing")
    blocked = string_ids(cell["blocked"], "blocked")
    require(all(type(cell[k]) is int and cell[k] >= 0 for k in ("hits", "observed"))
            and cell["observed"] >= cell["hits"] + len(blocked)
            and not missing & blocked and bool(missing or blocked) == (cell["status"] == "fail"),
            "inconsistent evidence details")


def validate_policy(policy, size):
    require(isinstance(policy, dict), "invalid policy")
    if policy.get("mode") == "simulation":
        require(set(policy) == {"mode", "window", "top_k"}
                and type(policy["window"]) is int and policy["window"] >= 0
                and (policy["top_k"] is None or
                     (type(policy["top_k"]) is int and policy["top_k"] >= 0)),
                "invalid simulation policy")
    else:
        require(policy.get("mode") == "external" and set(policy) == {"mode", "observations"}
                and type(policy["observations"]) is int and 0 <= policy["observations"] <= size,
                "invalid external policy")


def validate_labels(*rows):
    """A probe has one required set. No channel may flag a required ID as blocked."""
    observed = [row[k] for row in rows for k in METRICS[:-1] if row[k]["status"] != "unknown"]
    if observed:
        required = observed[0]["hits"] + len(observed[0]["missing"])
        missing = set().union(*(cell["missing"] for cell in observed))
        blocked = set().union(*(cell["blocked"] for cell in observed))
        require(all(cell["hits"] + len(cell["missing"]) == required for cell in observed)
                and len(missing) <= required and missing.isdisjoint(blocked),
                "inconsistent required evidence")


def validate_union(row):
    validate_labels(row)
    history, retrieval, available = (row[key] for key in METRICS[:-1])
    complete = history["status"] != "unknown" and retrieval["status"] != "unknown"
    require((available["status"] != "unknown") == complete, "inconsistent coverage status")
    if not complete:
        return
    foreign = set(available["blocked"])
    require(set(available["missing"]) == set(history["missing"]) & set(retrieval["missing"])
            and set(history["blocked"]) <= foreign
            and foreign <= set(history["blocked"] + retrieval["blocked"]),
            "inconsistent coverage details")

    # Required hits and foreign IDs already have known overlap. Only the
    # remaining IDs (including stale, same-session distractors) can vary.
    def remaining(cell):
        return cell["observed"] - cell["hits"] - len(foreign.intersection(cell["blocked"]))

    h, r, union = map(remaining, (history, retrieval, available))
    require(max(h, r) <= union <= h + r, "inconsistent coverage counts")


def validate_telemetry(policy, rows):
    """Check what can be inferred from the report, without replaying private traces."""
    mode = policy["mode"]
    if mode == "external":
        # A record can omit every channel. Only informative rows give a lower bound.
        observed = sum(any(row[k]["status"] != "unknown" for k in METRICS) for row in rows)
        require(observed <= policy["observations"], "inconsistent observation count")
        return

    window = policy["window"]
    reason = f"inconsistent {mode} telemetry"
    for row in rows:
        history, retrieval, available, answer = (row[key] for key in METRICS)
        require(history["status"] != "unknown" and not history["blocked"]
                and not available.get("blocked"), reason)
        size = history["observed"]
        require(window is None or size <= window, reason)
        if window is None or size < window:
            # An untrimmed session includes all required and retrievable messages.
            require(not history["missing"] and available.get("observed", size) == size, reason)

        if mode == "simulation":
            top = policy["top_k"]
            require(answer["status"] == "unknown"
                    and (retrieval["status"] == "unknown") == (top is None)
                    and retrieval.get("observed", 0) <= (top or 0), reason)
            continue

        # Even the last turn can see at most all non-probe events plus
        # two generated messages for each earlier turn. Rows may be reordered.
        limit = MAX_EVENTS - len(rows) + 2 * (len(rows) - 1)
        require(answer["status"] != "unknown"
                and history["hits"] + len(history["missing"]) <= MAX_LABELS
                and len(retrieval.get("blocked", ())) <= MAX_LABELS
                and all(cell["observed"] + len(cell["missing"]) <= limit
                        for cell in (history, retrieval, available) if cell["status"] != "unknown"),
                reason)
        if policy["adapter"] is not None:
            # The demo selects zero or one visible message. Supplied replies
            # can omit retrieval or report memories outside the request window.
            require(retrieval["status"] != "unknown" and retrieval["observed"] <= 1
                    and available["observed"] == size, reason)


def indexed(report, *, issue_limit=None):
    require(isinstance(report, dict) and report.get("schema") in (SCHEMA, REPORT)
            and isinstance(report.get("suite"), str) and DIGEST.fullmatch(report["suite"])
            and isinstance(report.get("results"), list) and report["results"],
            "invalid report or unsupported schema")
    require(set(report) <= {"schema", "suite", "policy", "summary", "results"},
            "unexpected report fields")
    policy = report.get("policy")
    if report["schema"] == REPORT:
        require(isinstance(policy, dict)
                and set(policy) == {"mode", "window", "adapter", "transcript"}
                and isinstance(policy["transcript"], str) and DIGEST.fullmatch(policy["transcript"])
                and policy["mode"] == "trajectory" and policy["adapter"] in (None, *ADAPTERS)
                and (policy["window"] is None or
                     (type(policy["window"]) is int and 0 <= policy["window"] <= MAX_WINDOW))
                and len(report["results"]) <= MAX_TURNS, "invalid trajectory policy")
    else:
        validate_policy(policy, len(report["results"]))
    result = {}
    for row in report["results"]:
        require(isinstance(row, dict) and set(row) == {"probe", *METRICS}
                and identifier(row["probe"]) and row["probe"] not in result,
                "invalid or duplicate result row")
        for metric in METRICS:
            validate_cell(row[metric], metric)
        validate_union(row)
        result[row["probe"]] = row
    expected = summarize(report["results"])
    require(report.get("summary") == expected and all(
        type(report["summary"][metric][state]) is int for metric in METRICS for state in STATES
    ), "inconsistent summary")
    if issue_limit is not None:
        issues = sum(len(row[key].get(kind, ())) for row in result.values()
                     for key in METRICS[:-1] for kind in ("blocked", "missing"))
        require(issues <= issue_limit, f"expected at most {issue_limit} evidence issues per report")
    validate_telemetry(policy, report["results"])
    return result


def validate_simulation_history(first, second, short, wide):
    if first["mode"] != "simulation" or second["mode"] != "simulation":
        return
    if first["window"] > second["window"]:
        first, second = second, first
        short, wide = wide, short
    # Both histories are suffixes of the same session prefix. Each additional
    # message can cover at most one more required ID.
    require(short["observed"] == min(first["window"], wide["observed"])
            and set(wide["missing"]).issubset(short["missing"])
            and wide["hits"] - short["hits"] <= wide["observed"] - short["observed"],
            "inconsistent simulation histories")


def compare(before, after, metrics=METRICS):
    old, new = indexed(before), indexed(after)
    require(before["schema"] == after["schema"] and before["suite"] == after["suite"]
            and old.keys() == new.keys(),
            "different suites or probe sets")
    changes = []
    for name in sorted(old):
        validate_labels(old[name], new[name])
        validate_simulation_history(before["policy"], after["policy"],
                                    old[name]["history"], new[name]["history"])
        for metric in metrics:
            a = old[name][metric]["status"]
            b = new[name][metric]["status"]
            if a != b:
                changes.append({"probe": name, "metric": metric, "from": a, "to": b,
                                "regression": a == "pass" or b == "fail"})
    return changes
