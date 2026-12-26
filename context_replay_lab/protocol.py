"""Strict JSON protocol shared by the exporter, scorer and comparator."""

import hashlib
import json
import re
from dataclasses import dataclass

ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,63}")
DIGEST = re.compile(r"[a-f0-9]{64}")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON key")
    return result


def decode(data):
    return json.loads(data, object_pairs_hook=unique_object)


def digest(data):
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def identifier(value):
    return isinstance(value, str) and ID.fullmatch(value)


def text(value):
    return isinstance(value, str) and value.strip() and not re.search(r"[\ud800-\udfff]", value)


def string_ids(values, label):
    require(isinstance(values, list) and all(map(identifier, values)),
            f"{label} must be a list of IDs")
    require(len(values) == len(set(values)), f"{label} contains duplicate IDs")
    return set(values)


@dataclass(frozen=True)
class Checkpoint:
    request: dict
    required: set
    avoid: set
    answers: list

    @property
    def name(self):
        return self.request["probe"]

    def validate_ids(self, values, label):
        ids = string_ids(values, f"{self.name} {label}")
        seen = {m["id"] for m in self.request["messages"]}
        require(ids <= seen, f"{self.name} {label} references unseen messages")
        return ids


def checkpoints(events):
    """Yield independent prefix snapshots, rejecting forward or foreign labels."""
    require(isinstance(events, list), "suite must be a JSON array")
    messages = {}
    probes = set()
    for index, event in enumerate(events):
        where = f"event {index + 1}"
        require(isinstance(event, dict) and identifier(event.get("session")),
                f"{where} needs a valid session")
        if "probe" not in event:
            require(set(event) == {"id", "session", "role", "text"},
                    f"{where} invalid message fields")
            mid = event["id"]
            require(identifier(mid) and mid not in messages, f"{where} invalid or duplicate id")
            require(event["role"] in ("user", "assistant", "system") and text(event["text"]),
                    f"{where} invalid role or text")
            messages[mid] = event
            continue

        require(set(event) == {"probe", "session", "question", "required", "avoid", "answers"},
                f"{where} invalid probe fields")
        name = event["probe"]
        require(identifier(name) and name not in probes, f"{where} invalid or duplicate probe")
        probes.add(name)
        answers = event["answers"]
        require(text(event["question"]) and isinstance(answers, list) and answers
                and all(map(text, answers)), f"{name} invalid question or answers")
        required = string_ids(event["required"], f"{name} required")
        avoid = string_ids(event["avoid"], f"{name} avoid")
        require(not required & avoid, f"{name} contradictory labels")
        for mid in required | avoid:
            require(mid in messages and messages[mid]["session"] == event["session"],
                    f"{name} labels must refer to earlier messages in this session")
        request = {
            "probe": name, "session": event["session"], "question": event["question"],
            "messages": list(messages.values()),
        }
        request["request_id"] = digest(request)
        yield Checkpoint(request, required, avoid, answers)
    require(probes, "suite has no probes")


def observations(stream):
    """JSONL may be sparse or unordered. Missing observations remain unknown."""
    records = {}
    for line, raw in enumerate(stream, 1):
        if not raw.strip():
            continue
        try:
            row = decode(raw)
        except ValueError as exc:
            raise ValueError(f"invalid JSON on observation line {line}") from exc
        require(isinstance(row, dict) and identifier(row.get("probe"))
                and "request_id" in row and set(row) <= {
                    "probe", "request_id", "history", "retrieved", "answer"
                }, f"invalid fields on observation line {line}")
        require(row["probe"] not in records, f"duplicate observation on line {line}")
        records[row["probe"]] = row
    return records
