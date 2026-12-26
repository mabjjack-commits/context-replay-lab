"""Command line entry point. All output goes to stdout, errors to stderr."""

import argparse
import json
import sys
from pathlib import Path

from . import trajectory
from .engine import METRICS, run
from .protocol import checkpoints, decode, observations
from .report import compare, markdown
from .scenarios import builtin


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
        source.add_argument("--gap", type=nonnegative, default=32,
                            help="built-in filler messages (default 32, max 10000)")
        if name != "suite":
            source.add_argument("--suite", type=Path, help="use a labeled JSON suite")
        if name == "run":
            command.add_argument("--window", type=nonnegative, help="last N messages (default 4)")
            command.add_argument("--top-k", type=nonnegative, help="retrieve at most K messages")
            command.add_argument("--observations", type=Path, help="score JSONL file or - for stdin")
            command.add_argument("--format", choices=["json", "md"], default="md")
            command.add_argument("--require-pass", choices=METRICS, action="append", default=[],
                                 help="fail on any fail or unknown in this metric (repeatable)")
    sequential = commands.add_parser("trajectory", help="replay generated replies in session order")
    actions = sequential.add_subparsers(dest="action", required=True)
    actions.add_parser("suite", help="print the labeled depot timeline")
    for name, meaning in (("demo", "run an offline selector"),
                          ("next", "emit only the next unlabeled request"),
                          ("score", "validate and grade a complete JSONL transcript")):
        action = actions.add_parser(name, help=meaning)
        action.add_argument("--suite", type=Path, help="custom labeled trajectory JSON")
        action.add_argument("--window", type=nonnegative, help="last N session messages (default all)")
        if name == "demo":
            action.add_argument("--adapter", choices=trajectory.ADAPTERS, default="first")
        else:
            action.add_argument("--replies", type=Path, required=name == "score",
                                help="ordered JSONL replies or - for stdin")
        if name != "next":
            formats = ["md", "json", "jsonl"] if name == "demo" else ["md", "json"]
            action.add_argument("--format", choices=formats, default="md")
            action.add_argument("--require-pass", choices=METRICS, action="append", default=[],
                                help="fail on any fail or unknown in this metric")
    view = commands.add_parser("view", help="render one or two JSON reports as offline HTML")
    view.add_argument("report", type=Path, help="single report or baseline (- for stdin)")
    view.add_argument("candidate", type=Path, nargs="?", help="optional second report (- for stdin)")
    diff = commands.add_parser("compare", help="exit 1 if regressions exceed the allowance")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--metric", choices=METRICS, action="append", help="limit scope (repeatable)")
    diff.add_argument("--allow", type=nonnegative, default=0, help="allowed probe-metric regressions")
    diff.add_argument("--format", choices=["json", "text"], default="text")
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


def execute(args, root):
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
    if args.gap > 10000:
        root.error("--gap exceeds 10000")
    if args.command == "suite":
        pretty(builtin(args.gap))
        return 0
    events = read(args.suite) if args.suite else builtin(args.gap)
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
