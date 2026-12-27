"""Command line entry point. All output goes to stdout, errors to stderr."""

import argparse
import json
import sys
from pathlib import Path

from . import budget, trajectory
from .engine import METRICS, run
from .protocol import checkpoints, decode, observations
from .report import compare, markdown
from .scenarios import BUDGET_CASES, budget_case, budget_replay_example, builtin


class StoreOnce(argparse.Action):
    """Reject overrides after argparse resolves abbreviations and equals syntax."""

    def __call__(self, parser, namespace, values, option_string=None):
        seen = vars(namespace).setdefault("_single_use", set())
        if self.dest in seen:
            raise argparse.ArgumentError(self, "may be supplied only once")
        seen.add(self.dest)
        setattr(namespace, self.dest, self.const if self.nargs == 0 else values)


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("expected a non-negative integer")
    return number


def parser():
    root = argparse.ArgumentParser(prog="context-replay", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    for name, help_text in [
        ("suite", "print the labeled built-in suite for editing"),
        ("export", "emit unlabeled JSONL requests for an adapter"),
        ("run", "simulate context policies or score external observations"),
    ]:
        command = commands.add_parser(name, help=help_text)
        source = command.add_mutually_exclusive_group()
        # Older argparse versions can treat an explicit integer equal to
        # the default as omitted when checking mutual exclusion.
        source.add_argument("--gap", action=StoreOnce, type=nonnegative,
                            help="built-in filler messages (default 32, max 10000)")
        if name != "suite":
            source.add_argument("--suite", action=StoreOnce, type=Path,
                                help="use a labeled JSON suite")
        if name == "run":
            command.add_argument("--window", action=StoreOnce, type=nonnegative,
                                 help="last N messages (default 4)")
            command.add_argument("--top-k", action=StoreOnce, type=nonnegative,
                                 help="retrieve at most K messages")
            command.add_argument("--observations", action=StoreOnce, type=Path,
                                 help="score JSONL file or - for stdin")
            command.add_argument("--format", action=StoreOnce, choices=["json", "md"], default="md")
            command.add_argument("--require-pass", choices=METRICS, action="append", default=[],
                                 help="fail on any fail or unknown in this metric (repeatable)")
    sequential = commands.add_parser("trajectory", help="replay generated replies in session order")
    actions = sequential.add_subparsers(dest="action", required=True)
    actions.add_parser("suite", help="print the labeled depot timeline")
    for name, meaning in (("demo", "run an offline selector"),
                          ("next", "emit only the next unlabeled request"),
                          ("score", "validate and grade a complete JSONL transcript")):
        action = actions.add_parser(name, help=meaning)
        action.add_argument("--suite", action=StoreOnce, type=Path,
                            help="custom labeled trajectory JSON")
        action.add_argument("--window", action=StoreOnce, type=nonnegative,
                            help="last N session messages (default all)")
        if name == "demo":
            action.add_argument("--adapter", action=StoreOnce, choices=trajectory.ADAPTERS,
                                default="first")
        else:
            action.add_argument("--replies", action=StoreOnce, type=Path, required=name == "score",
                                help="ordered JSONL replies or - for stdin")
        if name != "next":
            formats = ["md", "json", "jsonl"] if name == "demo" else ["md", "json"]
            action.add_argument("--format", action=StoreOnce, choices=formats, default="md")
            action.add_argument("--require-pass", choices=METRICS, action="append", default=[],
                                help="fail on any fail or unknown in this metric")
    packing = commands.add_parser("budget", help="compare retention strategies at a fixed cost")
    actions = packing.add_subparsers(dest="action", required=True)
    example = actions.add_parser("example", help="print a synthetic budget case")
    example.add_argument("case", choices=BUDGET_CASES, nargs="?", default="conflict")
    plan = actions.add_parser("run", help="compare all strategies or a selected subset")
    source = plan.add_mutually_exclusive_group()
    source.add_argument("--case", action=StoreOnce, choices=BUDGET_CASES, default="conflict")
    source.add_argument("--input", action=StoreOnce, type=Path, help="budget JSON file or - for stdin")
    plan.add_argument("--limit", action=StoreOnce, type=nonnegative, help="override the supplied budget")
    plan.add_argument("--strategy", action="append", choices=budget.STRATEGIES,
                      help="repeat to run several strategies (default all)")
    plan.add_argument("--format", action=StoreOnce, choices=["json", "md"], default="md")
    plan.add_argument("--require-evidence", action=StoreOnce, nargs=0, const=True, default=False,
                      help="exit 1 for any missing, blocked or unobserved evidence check")
    plan.add_argument("--max-gap", action=StoreOnce, type=nonnegative,
                      help="exit 1 when a heuristic loses more priority than allowed against exact")
    fixture = actions.add_parser("replay-example", help="print the replay suite or its cost policy")
    fixture.add_argument("part", choices=("suite", "policy"))
    replay = actions.add_parser("replay", help="score budgeted histories at replay probes")
    replay.add_argument("--suite", action=StoreOnce, type=Path, help="independent replay suite")
    replay.add_argument("--policy", action=StoreOnce, type=Path, help="cost metadata by message ID")
    replay.add_argument("--limit", action=StoreOnce, type=nonnegative, help="override every probe limit")
    replay.add_argument("--strategy", action="append", choices=budget.STRATEGIES,
                        help="repeat to compare strategies (default all)")
    replay.add_argument("--format", action=StoreOnce, choices=["json", "md", "observations"],
                        default="md", help="observations exports one strategy as history JSONL")
    replay.add_argument("--require-evidence", action=StoreOnce, nargs=0, const=True, default=False,
                        help="exit 1 if any probe misses required or retains avoided evidence")
    view = commands.add_parser("view", help="render one or two JSON reports as offline HTML")
    view.add_argument("report", type=Path, help="single report or baseline (- for stdin)")
    view.add_argument("candidate", type=Path, nargs="?", help="optional second report (- for stdin)")
    diff = commands.add_parser("compare", help="exit 1 if regressions exceed the allowance")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--metric", choices=METRICS, action="append", help="limit scope (repeatable)")
    diff.add_argument("--allow", action=StoreOnce, type=nonnegative, default=0,
                      help="allowed probe-metric regressions")
    diff.add_argument("--format", action=StoreOnce, choices=["json", "text"], default="text")
    return root


def read(path):
    return decode(path.read_text(encoding="utf-8"))


def pretty(data):
    print(json.dumps(data, indent=2, ensure_ascii=True))


def diff(args):
    metrics = tuple(dict.fromkeys(args.metric or METRICS))
    changes = compare(read(args.before), read(args.after), metrics)
    count = sum(c["regression"] for c in changes)
    if args.format == "json":
        pretty({"changes": changes, "regressions": count, "allowed": args.allow})
    else:
        for c in changes:
            tag = "REGRESSION" if c["regression"] else "change"
            print(f"{tag} {c['probe']} {c['metric']} {c['from']} -> {c['to']}")
        print(f"{count} regressions, {args.allow} allowed")
    return int(count > args.allow)


def emit_report(args, report):
    if args.format == "json":
        pretty(report)
    else:
        print(markdown(report))
    return int(any(report["summary"][key]["pass"] != len(report["results"])
                   for key in args.require_pass))


def sequential(args, root):
    if args.action == "suite":
        pretty(trajectory.builtin())
        return 0
    events = trajectory.load_suite(args.suite)
    if args.action == "demo":
        if args.format == "jsonl" and args.require_pass:
            root.error("apply gates to a report, not a reply stream")
        if args.format == "jsonl":
            for record in trajectory.replay(events, window=args.window, adapter=args.adapter,
                                            output="jsonl"):
                print(json.dumps(record))
            return 0
        report = trajectory.replay(events, window=args.window, adapter=args.adapter)
    else:
        replies = trajectory.load_replies(args.replies)
        if args.action == "next":
            print(json.dumps(trajectory.replay(events, window=args.window,
                                               replies=replies, output="next")))
            return 0
        report = trajectory.replay(events, window=args.window, replies=replies)
    return emit_report(args, report)


def replay_budget(args, root):
    from . import budget_replay

    if bool(args.suite) != bool(args.policy):
        root.error("supply both --suite and --policy or neither")
    if args.suite == args.policy == Path("-"):
        root.error("only one input may use stdin")
    export = args.format == "observations"
    if export and (args.require_evidence or len(args.strategy or []) != 1):
        root.error("observations requires a single --strategy and no evidence gate")
    if args.suite:
        events, policy = budget.load(args.suite), budget.load(args.policy)
    else:
        events, policy = budget_replay_example()
    report = budget_replay.run(events, policy, limit=args.limit, observations=export,
                               strategies=args.strategy or budget.STRATEGIES)
    if export:
        for record in report:
            print(json.dumps(record))
        return 0
    if args.format == "json":
        pretty(report)
    else:
        print(budget_replay.markdown(report))
    return int(args.require_evidence and any(r["fail"] for r in report["summary"].values()))


def pack(args, root):
    if args.action == "replay-example":
        events, policy = budget_replay_example()
        pretty(events if args.part == "suite" else policy)
        return 0
    if args.action == "replay":
        return replay_budget(args, root)
    if args.action == "example":
        pretty(budget_case(args.case))
        return 0
    strategies = args.strategy or budget.STRATEGIES
    if args.max_gap is not None and ("exact" not in strategies or len(set(strategies)) < 2):
        root.error("--max-gap requires exact and a heuristic")
    case = budget.load(args.input) if args.input else budget_case(args.case)
    report = budget.run(case, limit=args.limit, strategies=strategies)
    if args.format == "json":
        pretty(report)
    else:
        print(budget.markdown(report))
    return int(any((args.require_evidence and row["evidence"]["status"] != "pass")
                   or (args.max_gap is not None and row["gap"] > args.max_gap)
                   for row in report["results"]))


def execute(args, root):
    if args.command == "budget":
        return pack(args, root)
    if args.command == "trajectory":
        return sequential(args, root)
    if args.command == "view":
        from .viewer import load_report, render

        if args.report == args.candidate == Path("-"):
            root.error("only one report may use stdin")
        first = load_report(args.report)
        second = load_report(args.candidate) if args.candidate else None
        sys.stdout.buffer.write(render(first, second).encode("utf-8"))
        return 0
    if args.command == "compare":
        return diff(args)
    gap = 32 if args.gap is None else args.gap
    if gap > 10000:
        root.error("--gap exceeds 10000")
    if args.command == "suite":
        pretty(builtin(gap))
        return 0
    events = read(args.suite) if args.suite else builtin(gap)
    if args.command == "export":
        # Check the whole suite before emitting anything to an adapter.
        for _ in checkpoints(events):
            pass
        for check in checkpoints(events):
            print(json.dumps(check.request))
        return 0
    records = None
    if args.observations is not None:
        if args.window is not None or args.top_k is not None:
            root.error("simulation flags cannot be combined with --observations")
        if str(args.observations) == "-":
            records = observations(sys.stdin)
        else:
            with args.observations.open(encoding="utf-8") as stream:
                records = observations(stream)
    report = run(events, records, 4 if args.window is None else args.window, args.top_k)
    return emit_report(args, report)


def main(argv=None):
    root = parser()
    try:
        return execute(root.parse_args(argv), root)
    except (ValueError, OSError, RecursionError) as exc:
        root.error(str(exc))
