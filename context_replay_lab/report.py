"""Render safe diagnostics and compare matched probe-level outcomes."""

from .engine import METRICS, SCHEMA, STATES, summarize
from .protocol import DIGEST, identifier, require, string_ids
from .trajectory import ADAPTERS, MAX_TURNS, MAX_WINDOW, REPORT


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


def validate_union(row):
    history, retrieval, available = (row[key] for key in METRICS[:-1])
    observed = [cell for cell in (history, retrieval, available) if cell["status"] != "unknown"]
    require(len({cell["hits"] + len(cell["missing"]) for cell in observed}) <= 1,
            "inconsistent required counts")
    complete = history["status"] != "unknown" and retrieval["status"] != "unknown"
    require((available["status"] != "unknown") == complete, "inconsistent coverage status")
    if complete:
        require(set(available["missing"]) == set(history["missing"]) & set(retrieval["missing"])
                and set(history["blocked"]) <= set(available["blocked"])
                and set(available["blocked"]) <= set(history["blocked"] + retrieval["blocked"])
                and max(history["observed"], retrieval["observed"]) <= available["observed"]
                <= history["observed"] + retrieval["observed"], "inconsistent coverage details")


def indexed(report):
    require(isinstance(report, dict) and report.get("schema") in (SCHEMA, REPORT)
            and isinstance(report.get("suite"), str) and DIGEST.fullmatch(report["suite"])
            and isinstance(report.get("results"), list) and report["results"],
            "invalid report or unsupported schema")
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
        if report["schema"] == REPORT:
            require(row["history"]["status"] != "unknown" and row["answer"]["status"] != "unknown"
                    and (policy["window"] is None or row["history"]["observed"] <= policy["window"]),
                    "inconsistent trajectory report")
        result[row["probe"]] = row
    expected = summarize(report["results"])
    require(report.get("summary") == expected and all(
        type(report["summary"][metric][state]) is int for metric in METRICS for state in STATES
    ), "inconsistent summary")
    return result


def compare(before, after, metrics=METRICS):
    old, new = indexed(before), indexed(after)
    require(before["schema"] == after["schema"] and before["suite"] == after["suite"]
            and old.keys() == new.keys(),
            "different suites or probe sets")
    changes = []
    for name in sorted(old):
        for metric in metrics:
            a = old[name][metric]["status"]
            b = new[name][metric]["status"]
            if a != b:
                changes.append({"probe": name, "metric": metric, "from": a, "to": b,
                                "regression": a == "pass" or b == "fail"})
    return changes
