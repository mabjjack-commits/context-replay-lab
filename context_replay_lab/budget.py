"""Offline context packing with explicit costs and separate evidence checks."""

import json
import sys
from array import array
from dataclasses import dataclass
from fractions import Fraction
from typing import Optional

from .engine import evidence
from .protocol import digest, identifier, require, string_ids, text, unique_object

SCHEMA = "context-replay-lab/budget-v1"
REPORT = "context-replay-lab/budget-report-v1"
STRATEGIES = ("recent", "density", "exact")
MAX_BYTES = 512 * 1024
MAX_MESSAGES = 1024
MAX_VALUE = 1_000_000
EXACT_UNITS = 128
EXACT_LIMIT = 8192


@dataclass(frozen=True)
class Unit:
    ids: tuple
    group: Optional[str]
    choice: Optional[str]
    cost: int
    priority: int
    must_keep: bool
    superseded_by: tuple


@dataclass(frozen=True)
class Labels:
    required: set
    avoid: set


def bounded_number(token):
    require(len(token) <= 7 and token.isdigit(), "expected a nonnegative budget integer")
    return int(token)


def load(path):
    if str(path) == "-":
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    else:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES, "budget input exceeds 512 KiB")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                      parse_int=bounded_number, parse_float=bounded_number,
                      parse_constant=bounded_number)


def valid_amount(value):
    return type(value) is int and 0 <= value <= MAX_VALUE


def prepare(case):
    """Build indivisible units in order of last occurrence, oldest first."""
    fields = {"schema", "limit", "messages"}
    require(isinstance(case, dict) and fields <= set(case) <= fields | {"check"}
            and case["schema"] == SCHEMA and valid_amount(case["limit"]),
            "invalid budget case or limit")
    messages = case["messages"]
    require(isinstance(messages, list) and 1 <= len(messages) <= MAX_MESSAGES,
            f"expected 1 to {MAX_MESSAGES} budget messages")
    seen, groups, retired = set(), {}, {}
    required = {"id", "cost", "priority"}
    allowed = required | {"text", "group", "choice", "must_keep", "supersedes"}
    for pos, m in enumerate(messages, 1):
        where = f"budget message {pos}"
        require(isinstance(m, dict) and required <= set(m) <= allowed,
                f"{where} invalid fields")
        require(identifier(m["id"]) and m["id"] not in seen, f"{where} invalid or duplicate ID")
        require(valid_amount(m["cost"]) and m["cost"] > 0 and valid_amount(m["priority"]),
                f"{where} invalid cost or priority")
        require(type(m.get("must_keep", False)) is bool
                and all(k not in m or identifier(m[k]) for k in ("group", "choice")),
                f"{where} invalid must_keep, group or choice")
        if "text" in m:
            require(text(m["text"]) and len(m["text"]) <= 2048, f"{where} invalid text")
        targets = string_ids(m.get("supersedes", []), f"{where} supersedes")
        require(targets <= seen, f"{where} supersedes must reference earlier messages")
        for target in targets:
            retired.setdefault(target, []).append(m["id"])
        seen.add(m["id"])
        # A group name never collides with a standalone message ID.
        key = ("group", m["group"]) if "group" in m else ("id", m["id"])
        members = groups.pop(key, [])
        members.append(m)
        groups[key] = members

    units = []
    for members in groups.values():
        first = members[0]
        require(all(m.get("choice") == first.get("choice") for m in members),
                "members of a group must share the same choice")
        ids = tuple(m["id"] for m in members)
        updates = {new for mid in ids for new in retired.get(mid, ())}
        require(updates.isdisjoint(ids), "a group cannot supersede itself")
        units.append(Unit(ids, first.get("group"), first.get("choice"),
                          sum(m["cost"] for m in members), sum(m["priority"] for m in members),
                          any(m.get("must_keep") for m in members), tuple(sorted(updates))))

    labels = None
    if "check" in case:
        check = case["check"]
        require(isinstance(check, dict) and set(check) == {"required", "avoid"},
                "expected required and avoid in budget check")
        labels = Labels(string_ids(check["required"], "required"), string_ids(check["avoid"], "avoid"))
        require(labels.required.isdisjoint(labels.avoid) and (labels.required | labels.avoid) <= seen,
                "unknown or contradictory budget labels")
    return units, labels


def _exact(units, candidates, capacity):
    """Multiple-choice knapsack with a counterfactual for each feasible unit."""
    buckets = {}
    for i in candidates:
        # A standalone option has an integer key, distinct from all string choices.
        buckets.setdefault(units[i].choice or i, []).append(i)

    # Prefixes need just the best priority at or below each capacity. An
    # option can extend the previous bucket only, never another alternative.
    prefixes = [array("q", [0]) * (capacity + 1)]
    for options in buckets.values():
        previous = prefixes[-1]
        current = previous[:]
        for i in options:
            u = units[i]
            for c in range(u.cost, capacity + 1):
                current[c] = max(current[c], previous[c - u.cost] + u.priority)
        prefixes.append(current)

    # For each exact suffix spend retain (priority, recency bit mask). To
    # force i, combine that suffix with i and the best affordable prefix.
    best = {0: (0, 0)}
    forced = {}
    for index, options in reversed(list(enumerate(buckets.values()))):
        previous = best
        best = previous.copy()
        for i in options:
            u = units[i]
            forced[i] = 0
            for spent, (priority, mask) in previous.items():
                cost = spent + u.cost
                if cost <= capacity:
                    value = priority + u.priority
                    forced[i] = max(forced[i], value + prefixes[index][capacity - cost])
                    state = (value, mask | (1 << i))
                    if state > best.get(cost, (-1, 0)):
                        best[cost] = state
    optimum, _, mask = max((value, -cost, bits) for cost, (value, bits) in best.items())
    chosen = {i for i in candidates if mask & (1 << i)}
    return chosen, {i: optimum - value for i, value in forced.items() if i not in chosen}


def _select(units, limit, strategy):
    """Choose using only costs, priorities, chronology and hard constraints."""
    selected = {i for i, u in enumerate(units) if u.must_keep}
    require(not any(units[i].superseded_by for i in selected),
            "infeasible budget: a mandatory group was superseded")
    locks = [units[i].choice for i in selected if units[i].choice]
    used = set(locks)
    require(len(locks) == len(used), "infeasible budget: conflicting mandatory choices")
    minimum = sum(units[i].cost for i in selected)
    require(minimum <= limit, f"infeasible budget: mandatory cost {minimum} exceeds limit {limit}")
    free = limit - minimum
    candidates = [i for i, u in enumerate(units) if not u.must_keep and not u.superseded_by
                  and u.choice not in used and u.cost <= free]
    if strategy == "exact":
        require(len(units) <= EXACT_UNITS and limit <= EXACT_LIMIT,
                f"exact needs at most {EXACT_UNITS} units and limit {EXACT_LIMIT}"
                " or less. Request recent or density explicitly.")
        chosen, losses = _exact(units, candidates, free)
        return selected | chosen, losses

    if strategy == "recent":
        candidates.reverse()
    else:
        candidates.sort(key=lambda i: (Fraction(units[i].priority, units[i].cost), i), reverse=True)
    for i in candidates:
        unit = units[i]
        if unit.cost <= free and unit.choice not in used:
            selected.add(i)
            free -= unit.cost
            if unit.choice:
                used.add(unit.choice)
    return selected, {}


def _describe(units, selected, limit, strategy, losses):
    """Explain each decision relative to the final allocation."""
    locked = {units[i].choice for i in selected if units[i].choice}
    reserved = sum(u.cost for u in units if u.must_keep)
    decisions = []
    for i, u in enumerate(units):
        if i in selected:
            reason = "mandatory" if u.must_keep else "selected"
        elif u.superseded_by:
            reason = "superseded"
        elif u.choice in locked:
            reason = "alternative-kept"
        elif u.cost > limit - reserved:
            reason = "exceeds-free-budget"
        elif strategy == "exact":
            reason = "outside-optimum" if losses[i] else "tie-break"
        else:
            reason = "insufficient-remaining"
        decisions.append({"ids": list(u.ids), "group": u.group, "choice": u.choice,
                          "cost": u.cost, "priority": u.priority, "reason": reason,
                          "superseded_by": list(u.superseded_by), "forced_loss": losses.get(i)})
    return decisions


def run(case, *, limit=None, strategies=STRATEGIES):
    units, labels = prepare(case)
    limit = case["limit"] if limit is None else limit
    require(valid_amount(limit), f"limit must be an integer from 0 to {MAX_VALUE}")
    require(isinstance(strategies, (tuple, list)) and strategies
            and all(s in STRATEGIES for s in strategies), "expected budget strategies")
    results = []
    optimum = None
    for strategy in dict.fromkeys(strategies):
        selected, losses = _select(units, limit, strategy)
        kept = {mid for i in selected for mid in units[i].ids}
        spent = sum(units[i].cost for i in selected)
        priority = sum(units[i].priority for i in selected)
        if strategy == "exact":
            optimum = priority
        results.append({
            "strategy": strategy, "spent": spent, "remaining": limit - spent, "priority": priority,
            "kept": [m["id"] for m in case["messages"] if m["id"] in kept],
            "evidence": evidence(labels, kept, labels.avoid) if labels else {"status": "unknown"},
            "decisions": _describe(units, selected, limit, strategy, losses),
        })
    for row in results:
        row["gap"] = None if optimum is None else optimum - row["priority"]
    return {"schema": REPORT, "suite": digest(dict(case, limit=limit)),
            "limit": limit, "results": results}


def markdown(report):
    lines = ["# Context budget", "", f"Limit {report['limit']} · case `{report['suite']}`", "",
             "Costs and priorities are supplied. No tokenizer or model ran.",
             "Gap is priority lost against exact. Evidence checks retained IDs only.", "",
             "| Strategy | Spent | Free | Priority | Gap | Evidence |",
             "|---|---:|---:|---:|---:|---|"]
    for row in report["results"]:
        gap = row["gap"] if row["gap"] is not None else "—"
        lines.append(f"| {row['strategy']} | {row['spent']} | {row['remaining']} | "
                     f"{row['priority']} | {gap} | {row['evidence']['status']} |")
    for row in report["results"]:
        lines.extend(["", f"## {row['strategy']}", "", "Kept in order: " +
                      (", ".join(row["kept"]) or "none")])
        for kind in ("missing", "blocked"):
            if row["evidence"].get(kind):
                lines.append(f"- {kind.title()}: " + ", ".join(row["evidence"][kind]))
        lines.extend(["", "| IDs | Group | Choice | Cost | Priority | Decision |",
                      "|---|---|---|---:|---:|---|"])
        for item in row["decisions"]:
            reason = item["reason"]
            if item["superseded_by"]:
                reason += " by " + ", ".join(item["superseded_by"])
            if item["forced_loss"] is not None:
                reason += f" (forcing costs {item['forced_loss']} priority)"
            lines.append(f"| {', '.join(item['ids'])} | {item['group'] or '—'} | "
                         f"{item['choice'] or '—'} | {item['cost']} | {item['priority']} | {reason} |")
    return "\n".join(lines)
