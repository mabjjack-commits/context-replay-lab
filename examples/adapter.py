"""JSONL example: a tiny session-scoped callsign lookup, no model or network."""

import json
import re
import sys

CALLSIGN = re.compile(r"\bcallsign is ([A-Z]+-\d+)\b", re.IGNORECASE)


def respond(request):
    # Each request includes the entire prefix. Rebuild state independently.
    messages = [m for m in request["messages"] if m["session"] == request["session"]]
    result = {
        "probe": request["probe"],
        "request_id": request["request_id"],
        "history": [m["id"] for m in messages[-2:]],
    }
    if "callsign" in request["question"].casefold():
        result.update(retrieved=[], answer="NONE")
        for m in reversed(messages):
            match = CALLSIGN.search(m["text"])
            if match:
                result.update(retrieved=[m["id"]], answer=match[1])
                break
    return result


if __name__ == "__main__":
    for line in sys.stdin:
        print(json.dumps(respond(json.loads(line))))
