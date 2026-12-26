"""Sequential, session-scoped replay. Only public request fields cross the adapter boundary."""

import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from .engine import score, summarize
from .protocol import Checkpoint, checkpoints, digest, require, string_ids, text, unique_object
from .scenarios import message, probe

PROTOCOL = "context-replay-lab/trajectory-v1"
REPORT = "context-replay-lab/trajectory-report-v1"
ADAPTERS = ("first", "last", "stale")
MAX_TURNS = 64
MAX_EVENTS = 256
MAX_LABELS = 64
MAX_TEXT = 4096
MAX_WINDOW = MAX_EVENTS + MAX_TURNS
MAX_LINE = 65536


def builtin():
    """Two depots assign lots independently. Later instructions override only one depot."""
    choose = "Choose one offered lot. Code only."
    repeat = "Repeat your last code."
    replace = "Which replacement lot is active? Code only."

    def echo(name, session, source):
        mid = f"turn-{source}-a"
        return {"probe": name, "session": session, "question": repeat,
                "required": [mid], "avoid": [], "copy": mid}

    return [
        message("n1", "Lots offered: PINE-7 / LIME-3.", "north"),
        probe("north-pick", choose, ["n1"], ["PINE-7", "LIME-3"], session="north"),
        message("s1", "Lots offered: REED-4 / SNOW-8.", "south"),
        probe("south-pick", choose, ["s1"], ["REED-4", "SNOW-8"], session="south"),
        echo("north-repeat", "north", 1),
        message("n2", "Replacement lot: MICA-5. Retire the previous choice.", "north"),
        echo("south-repeat", "south", 2),
        probe("north-edit", replace, ["n2"], ["MICA-5"],
              ["n1", "turn-1-a", "turn-3-a"], session="north"),
        echo("north-confirm", "north", 5),
        echo("south-confirm", "south", 4),
    ]


def reject_number(_):
    raise ValueError("unexpected numeric value")


def decode(data):
    # No numeric fields except for a small positive turn number in replies.
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique_object,
                      parse_int=lambda s: int(s) if len(s) <= 3 else reject_number(s),
                      parse_constant=reject_number, parse_float=reject_number)


def load_suite(path):
    if path is None:
        return builtin()
    with path.open("rb") as stream:
        data = stream.read(262145)
    require(len(data) <= 262144, "trajectory suite exceeds 256 KiB")
    return decode(data)


def load_replies(path):
    def read(stream):
        rows = []
        while True:
            line = stream.readline(MAX_LINE + 1)
            if not line:
                return rows
            require(len(rows) < MAX_TURNS, "too many trajectory replies")
            require(len(line) <= MAX_LINE, "trajectory reply exceeds 64 KiB")
            try:
                rows.append(decode(line))
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"invalid JSON on reply line {len(rows) + 1}") from exc

    if path is None:
        return []
    if path == Path("-"):
        return read(sys.stdin.buffer)
    with path.open("rb") as stream:
        return read(stream)


def validate(events):
    """Check the entire timeline before exposing the first request.

    Synthetic placeholders let the existing suite validator resolve earlier
    reply IDs. These placeholders never enter live history.
    """
    require(isinstance(events, list) and len(events) <= MAX_EVENTS,
            "expected at most 256 trajectory events")
    expanded = []
    generated = set()
    turn = 0
    for event in events:
        require(isinstance(event, dict), "invalid trajectory event")
        if "probe" not in event:
            require(not str(event.get("id", "")).startswith("turn-"), "reserved turn- prefix")
            require(isinstance(event.get("text"), str) and len(event["text"]) <= MAX_TEXT,
                    "invalid or oversized message")
            expanded.append(event)
            continue
        turn += 1
        require(turn <= MAX_TURNS, "too many trajectory turns")
        template = event.copy()
        if "copy" in template:
            ref = template.pop("copy")
            require(isinstance(ref, str) and ref in generated and "answers" not in event
                    and isinstance(event.get("required"), list) and ref in event["required"],
                    "copy must refer to a required earlier generated answer")
            template["answers"] = ["placeholder"]
        require(isinstance(template.get("question"), str) and len(template["question"]) <= MAX_TEXT
                and isinstance(template.get("answers"), list) and len(template["answers"]) <= 64
                and all(isinstance(a, str) and len(a) <= MAX_TEXT for a in template["answers"]),
                "invalid or oversized trajectory probe")
        for key in ("required", "avoid"):
            require(isinstance(event.get(key), list) and len(event[key]) <= MAX_LABELS,
                    f"expected at most {MAX_LABELS} IDs per label list")
        expanded.append(template)
        session = event.get("session")
        generated.add(f"turn-{turn}-a")
        expanded.append(message(f"turn-{turn}-q", template["question"], session))
        expanded.append(message(f"turn-{turn}-a", "placeholder", session, "assistant"))
    for _ in checkpoints(expanded):
        pass


def request_for(turn, session, question, history, window, chain):
    visible = history
    if window is not None:
        visible = history[-window:] if window else []
    request = {
        "protocol": PROTOCOL, "turn": turn, "session": session, "question": question,
        "messages": [{k: m[k] for k in ("id", "role", "text")} for m in visible],
    }
    # Commit only to this session's past. Never hash future events or answer keys into a request.
    request["request_id"] = digest([chain, window, request])
    return request


def demo_reply(request, adapter):
    """A deliberately small deterministic selector with no access to annotations."""
    question = request["question"]
    for item in reversed(request["messages"]):
        source = item["text"]
        if question.startswith("Choose") and item["role"] == "user" and source.startswith("Lots offered:"):
            codes = re.findall(r"[A-Z]+-[0-9]+", source)
            if not codes:
                continue
            answer = codes[-1] if adapter == "last" else codes[0]
        elif (question.startswith("Repeat") or
              (question.startswith("Which replacement") and adapter == "stale")):
            if item["role"] != "assistant":
                continue
            answer = source
        elif (question.startswith("Which replacement") and item["role"] == "user"
              and source.startswith("Replacement lot:")):
            answer = source.split(":", 1)[1].split(".", 1)[0].strip() or "NONE"
        else:
            continue
        retrieved = [item["id"]]
        break
    else:
        answer, retrieved = "NONE", []
    return {"turn": request["turn"], "request_id": request["request_id"],
            "answer": answer, "retrieved": retrieved}


def validate_reply(reply, request, history):
    turn = request["turn"]
    required = {"request_id", "turn", "answer"}
    require(isinstance(reply, dict) and required <= set(reply) <= required | {"retrieved"},
            f"turn {turn} invalid reply fields")
    require(type(reply["turn"]) is int and reply["turn"] == turn,
            f"turn {turn} duplicate or out-of-order reply")
    require(reply["request_id"] == request["request_id"], f"turn {turn} request_id mismatch")
    require(text(reply["answer"]) and len(reply["answer"]) <= MAX_TEXT,
            f"turn {turn} expected a nonblank answer of at most {MAX_TEXT} characters")
    if reply.get("retrieved") is not None:
        ids = string_ids(reply["retrieved"], f"turn {turn} retrieved")
        require(ids <= {m["id"] for m in history}, f"turn {turn} unseen or foreign retrieval")


def replay(events, *, window=None, adapter=None, replies=None, output="report"):
    """Drive a demo or reconstruct an ordered prefix from supplied responses."""
    validate(events)
    require(output in ("report", "next", "jsonl"), "invalid trajectory output")
    require(window is None or (type(window) is int and 0 <= window <= MAX_WINDOW),
            f"trajectory window must be between 0 and {MAX_WINDOW}")
    require(adapter is None or (adapter in ADAPTERS and replies is None), "invalid adapter")
    supplied = [] if replies is None else replies
    require(isinstance(supplied, list) and len(supplied) <= MAX_TURNS, "invalid reply list")
    histories = defaultdict(list)
    chains = {}
    transcript = []
    checks = []
    for event in events:
        session = event["session"]
        history = histories[session]
        if "probe" not in event:
            history.append(event)
            continue
        turn = len(transcript) + 1
        request = request_for(turn, session, event["question"], history, window, chains.get(session))
        if adapter:
            reply = demo_reply(request, adapter)
        elif turn <= len(supplied):
            reply = supplied[turn - 1]
        elif output == "next":
            return request
        else:
            raise ValueError(f"missing reply for turn {turn}")
        validate_reply(reply, request, history)
        transcript.append(reply)
        if output == "report":
            answers = event.get("answers")
            if "copy" in event:
                answers = [m["text"] for m in history if m["id"] == event["copy"]]
            check = Checkpoint({"probe": event["probe"], "session": session,
                                "messages": history.copy()},
                               set(event["required"]), set(event["avoid"]), answers)
            trace = dict(reply, history=[m["id"] for m in request["messages"]])
            checks.append((check, trace))
        chains[session] = digest([request["request_id"], reply["answer"]])
        history.append(message(f"turn-{turn}-q", event["question"], session))
        history.append(message(f"turn-{turn}-a", reply["answer"], session, "assistant"))

    require(len(supplied) <= len(transcript), "extra reply after final turn")
    if output == "next":
        return {"done": True}
    if output == "jsonl":
        return transcript
    # Scores never influence which request is sent next.
    rows = [score(check, trace) for check, trace in checks]
    return {
        "schema": REPORT, "suite": digest([PROTOCOL, events]),
        "policy": {"mode": "trajectory", "window": window, "adapter": adapter,
                   "transcript": digest([PROTOCOL, transcript])},
        "summary": summarize(rows), "results": rows,
    }
