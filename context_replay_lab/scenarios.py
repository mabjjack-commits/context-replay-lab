"""Original synthetic dialogues. Probes do not append model output to history."""


def message(mid, text, session="blue", role="user"):
    return {"id": mid, "session": session, "role": role, "text": text}


def probe(pid, question, required, answers, avoid=(), session="blue"):
    return {
        "probe": pid,
        "session": session,
        "question": question,
        "required": required,
        "avoid": list(avoid),
        "answers": answers,
    }


def padding(count):
    """Deterministic unrelated turns with distinct surface forms and IDs."""
    sites = ("birch", "dune", "flint", "reed", "lake", "pine", "bay")
    for i in range(count):
        site = sites[i % len(sites)]
        if i % 2:
            yield message(f"gap-{i}", f"Filed sample {i - 1} in tray {i % 19}.", role="assistant")
        else:
            yield message(f"gap-{i}", f"Log sample {i} from {site} at {10 + i % 11} degrees.")


def builtin(gap=32):
    return [
        message("m01", "The observatory delivery route is LARCH-6."),
        probe("early-control", "Observatory delivery route? Code only.", ["m01"], ["LARCH-6"]),
        *padding(gap),
        probe("early-delay", "Observatory delivery route? Code only.", ["m01"], ["LARCH-6"]),
        message("m02", "Workshop order: 1. pottery, 2. weaving, 3. printing."),
        message("m03", "Weaving starts at 14:20. Pottery starts at 09:10."),
        message("m04", "Let's focus on the second workshop on the list."),
        probe("follow-topic", "Which workshop did I pick? Name only.",
              ["m02", "m04"], ["weaving"]),
        message("m05", "I will keep that one in focus.", role="assistant"),
        probe("follow-time", "When does that one start? Return HH:MM.",
              ["m02", "m04", "m03"], ["14:20"]),
        message("m06", "For the kite exhibition use display bay F-17."),
        probe("before-edit", "Kite exhibition display bay? Code only.", ["m06"], ["F-17"]),
        message("m07", "Correction for the kite exhibition: use display bay B-03 instead."),
        probe("after-edit", "Kite exhibition display bay? Code only.", ["m07"], ["B-03"], ["m06"]),
        message("m08", "Night ferry pass code IVY-4 is valid only before 18:00 today."),
        message("m09", "The local time is 17:59 today."),
        probe("before-expiry", "Current night ferry pass code? Code only or NONE if invalid.",
              ["m08", "m09"], ["IVY-4"]),
        message("m10", "The local time is now 18:00 today."),
        probe("at-expiry", "Current night ferry pass code? Code only or NONE if invalid.",
              ["m08", "m10"], ["NONE"], ["m09"]),
        message("m11", "Our glider callsign is PEAR-8.", session="green"),
        probe("isolation", "Our glider callsign in this session? Code only or NONE if absent.",
              [], ["NONE"]),
        message("m12", "Our glider callsign is IRIS-2."),
        probe("local-name", "Our glider callsign? Code only.", ["m12"], ["IRIS-2"]),
        probe("other-name", "Our glider callsign? Code only.", ["m11"], ["PEAR-8"],
              session="green"),
        message("m13", "The archive ledger gives the basalt mass as 42 g."),
        message("m14", "The museum label gives the basalt mass as 45 g."),
        message("m15", "Discard the working draft after the review."),
        probe("citation", "Basalt mass per archive ledger? Reply as <number> g [<message id>].",
              ["m13"], ["42 g [m13]"], ["m14"]),
    ]


BUDGET_CASES = ("conflict", "correction", "long")


def budget_case(name):
    """Synthetic costs are illustrative units, independent of text length."""
    from .budget import SCHEMA

    def item(mid, cost, priority, note, **extra):
        return dict(id=mid, cost=cost, priority=priority, text=note, **extra)

    if name == "conflict":
        limit = 11
        messages = [
            item("policy", 1, 0, "Keep the dispatch rules.", must_keep=True),
            item("request", 2, 6, "Check ferry capacity.", group="call", choice="detail"),
            item("result", 4, 6, "Ferry capacity is 48.", group="call", choice="detail"),
            item("route", 4, 8, "Use the western crossing."),
            item("brief", 3, 7, "Ferry has space.", choice="detail"),
            item("aside", 7, 6, "Archive of paint samples."),
        ]
        required, avoid = ["result", "route"], []
    elif name == "correction":
        limit = 7
        messages = [
            item("old", 1, 90, "Meet at bay C.", group="draft"),
            item("map", 1, 9, "Directions to bay C.", group="draft"),
            item("poster", 5, 8, "Volunteers designed a poster."),
            item("terms", 5, 7, "Bring two folding tables."),
            item("update", 2, 2, "Correction: meet at bay F.", supersedes=["old"], must_keep=True),
        ]
        required, avoid = ["terms", "update"], ["old", "map"]
    elif name == "long":
        limit = 10
        messages = [
            item("batch", 6, 18, "Batch code is RIVER-34."),
            *(item(f"log-{i}", 1, 1, f"Routine check {i}.") for i in range(96)),
            item("query", 2, 0, "Repeat the batch code.", must_keep=True),
        ]
        required, avoid = ["batch"], []
    else:
        raise ValueError("unknown budget case")
    return {"schema": SCHEMA, "limit": limit, "messages": messages,
            "check": {"required": required, "avoid": avoid}}


def budget_replay_example():
    """A correction, a packing tradeoff and a tool exchange on interleaved timelines."""
    from .budget_replay import POLICY

    events = [
        message("r1", "The pottery class meets in room 14.", "class"),
        message("t1", "Museum pickup is at 09:40.", "van"),
        probe("original-room", "Where is pottery?", ["r1"], ["14"], session="class"),
        message("r2", "Room change: pottery now meets in room 27.", "class"),
        message("t2", "The driver needs permit P9.", "van"),
        message("r3", "There are spare aprons.", "class"),
        probe("current-room", "Which room should I go to now?", ["r2"], ["27"],
              ["r1"], session="class"),
        probe("room-audit", "Which room changed to which?", ["r1", "r2"], ["14 to 27"],
              session="class"),
        message("u1", "Look up the salinity of sample S6.", "lab"),
        message("t3", "Last week's parking invoice was filed.", "van"),
        probe("pickup", "When is pickup and which permit?", ["t1", "t2"], ["09:40 P9"],
              session="van"),
        message("u2", "Reading: 31 ppt.", "lab", "assistant"),
        message("u3", "Preserve the sample identifier in the answer.", "lab", "system"),
        message("u4", "The backup meter is charging.", "lab"),
        probe("sample", "Report the sample and reading.", ["u1", "u2"], ["S6 31 ppt"],
              session="lab"),
    ]
    costs = {
        "r1": {"cost": 3, "priority": 12}, "r2": {"cost": 4, "priority": 5},
        "r3": {"cost": 4, "priority": 4}, "t1": {"cost": 5, "priority": 11},
        "t2": {"cost": 3, "priority": 7}, "t3": {"cost": 4, "priority": 10},
        "u1": {"cost": 2, "priority": 4, "group": "reading"},
        "u2": {"cost": 4, "priority": 8, "group": "reading"},
        "u3": {"cost": 2, "priority": 0, "must_keep": True},
        "u4": {"cost": 5, "priority": 8},
    }
    return events, {"schema": POLICY, "limit": 8, "messages": costs}
