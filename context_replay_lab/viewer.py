"""Produce a single offline document. No trace text or JSON reaches JavaScript."""

import base64
import hashlib
import json
import sys
from html import escape
from importlib.resources import files

from .engine import METRICS, STATES
from .protocol import require, unique_object
from .report import compare, indexed, trajectory_description

MAX_BYTES = 4 * 1024 * 1024
MAX_PROBES = 1000
MAX_ISSUES = 20000


def bounded_integer(token):
    # Bound conversion work even on Python versions without an int digit limit.
    require(len(token) <= 19 and 0 <= int(token) < 2**63, "invalid report count")
    return int(token)


def invalid_number(_):
    raise ValueError("expected finite integer counts")


def load_report(path):
    if str(path) == "-":
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    else:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES, "view supports up to 4 MiB per report")
    report = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                        parse_int=bounded_integer, parse_float=invalid_number,
                        parse_constant=invalid_number)
    require(isinstance(report, dict), "expected a JSON report object")
    return report


def checked(report):
    require(isinstance(report, dict) and set(report) == {
        "schema", "suite", "policy", "summary", "results"
    }, "expected a v1 run report with no extra fields")
    require(isinstance(report["results"], list) and len(report["results"]) <= MAX_PROBES,
            f"expected an array of at most {MAX_PROBES} probes")
    rows = indexed(report)
    issues = sum(len(row[key].get(kind, ())) for row in rows.values()
                 for key in METRICS[:-1] for kind in ("blocked", "missing"))
    require(issues <= MAX_ISSUES, f"view supports up to {MAX_ISSUES} evidence issues per report")
    policy = report["policy"]
    if policy["mode"] == "simulation":
        require(all(row["answer"]["status"] == "unknown" and
                    row["history"]["status"] != "unknown" and
                    row["history"]["observed"] <= policy["window"] and
                    (row["retrieval"]["status"] == "unknown") == (policy["top_k"] is None) and
                    row["retrieval"].get("observed", 0) <= (policy["top_k"] or 0)
                    for row in rows.values()), "inconsistent simulation telemetry")
    elif policy["mode"] == "external":
        observed = sum(any(row[key]["status"] != "unknown" for key in METRICS)
                       for row in rows.values())
        require(observed <= policy["observations"], "inconsistent observation count")
    return rows


def describe(policy):
    if policy["mode"] == "trajectory":
        return trajectory_description(policy)
    if policy["mode"] == "external":
        return f'External · {policy["observations"]} records'
    top = policy["top_k"]
    search = "no retrieval trace" if top is None else f"top {top}"
    return f'Simulation · window {policy["window"]} · {search}'


def tile(metric, current, prior):
    counts = current["summary"][metric]
    total = len(current["results"])
    passed = counts["pass"]
    previous = ""
    if prior:
        old = prior["summary"][metric]
        value = old["pass"] if old["unknown"] < total else "—"
        previous = f'<small>{value} → </small>'
    caption = " ".join(f'<span class="{s}">{counts[s]} {s}</span>' for s in STATES[1:])
    numbers = f'{previous}{passed}<small> / {total} passed</small>'
    accessible = f"{passed} passed, {counts['fail']} failed, {counts['unknown']} unknown"
    if counts["unknown"] == total:
        if prior and prior["summary"][metric]["unknown"] == total:
            previous = ""
        numbers = f'{previous}<small class="unobserved">Unobserved</small>'

    return f"""<section class="tile">
      <h3>{metric.title()}</h3>
      <div class="numbers">{numbers}</div>
      <progress aria-label="{metric.title()}" aria-valuetext="{accessible}"
                max="{total}" value="{passed}"></progress>
      <div class="counts">{caption}</div>
    </section>"""


def evidence(cell):
    if cell["status"] == "unknown":
        return "Unobserved"
    if "hits" not in cell:
        return "Accepted answer" if cell["status"] == "pass" else "Answer mismatch"
    need = cell["hits"] + len(cell["missing"])
    coverage = f'{cell["hits"]}/{need} required' if need else "No required IDs"
    parts = [f'{coverage} · {cell["observed"]} observed']
    for kind in ("missing", "blocked"):
        if cell[kind]:
            ids = " ".join(f"<code>{escape(mid)}</code>" for mid in cell[kind])
            parts.append(f'<div class="issue"><strong>{kind.title()}</strong> {ids}</div>')
    return "".join(parts)


def probe_row(name, current, prior, changes):
    cells, details = [], []
    for key in METRICS:
        cell = current[key]
        state = cell["status"]
        change = changes.get((name, key))
        kind = "same"
        if change:
            kind = "regression" if change["regression"] else "changed"
        label = key.title()
        previous = ""
        baseline = ""
        if prior:
            previous = f'<span class="prior">{prior[key]["status"].title()} → </span>'
            baseline = f'<div><b>Before</b>{evidence(prior[key])}</div>'
        status = f'<span class="pill {state}">{state.title()}</span>'
        issues = " ".join(k for k in ("missing", "blocked") if cell.get(k))
        flag = "" if kind == "same" else f'<span class="flag">{kind.title()}</span>'
        cells.append(f"""<span class="cell {kind} {issues}" data-key="{key}" data-state="{state}">
          <span class="label">{label}</span>
          <span class="sr-only filter-label">Matches filters</span>
          <span>{previous}{status}</span>{flag}</span>""")
        caption = "After" if prior else "Result"
        details.append(f"""<div class="evidence"><strong>{label}</strong>{baseline}
          <div><b>{caption}</b>{evidence(cell)}</div></div>""")
    return f"""<details class="probe">
      <summary><span class="name">{escape(name)}</span>{''.join(cells)}</summary>
      <div class="diagnostics">{''.join(details)}</div>
    </details>"""


def controls(paired):
    options = "".join(f'<option value="{key}">{key.title()}</option>' for key in METRICS)
    changes = ('<option value="regression">Regressions</option>'
               '<option value="changed">All status changes</option>') if paired else ""
    return f"""<div id="filters" hidden>
      <label>Metric<select id="metric"><option value="">All metrics</option>{options}</select></label>
      <label>Outcome<select id="outcome"><option value="">All outcomes</option>{changes}
        <option value="fail">Fail</option><option value="unknown">Unknown</option>
        <option value="pass">Pass</option>
        <option value="missing">Missing IDs</option>
        <option value="blocked">Blocked IDs</option></select></label>
      <label class="search">Probe or evidence ID<input type="search" id="query"
        placeholder="e.g. m13 or citation" maxlength="64" autocomplete="off" spellcheck="false"></label>
      <button id="reset" type="button">Reset</button>
      <button id="expand" type="button">Expand visible</button></div>"""


def integrity(source):
    return base64.b64encode(hashlib.sha256(source.encode("utf-8")).digest()).decode("ascii")


def render(first, second=None):
    before = checked(first)
    paired = second is not None
    rows = checked(second) if paired else before
    current, prior = (second, first) if paired else (first, None)
    changes = {(c["probe"], c["metric"]): c for c in compare(first, second)} if paired else {}
    count = len(rows)
    title = "Replay comparison" if paired else "Replay report"
    policy = escape(describe(current["policy"]))
    note = "Unknown means unobserved. A simulation never runs a model."
    if paired:
        policy = f'<b>Before</b> {escape(describe(first["policy"]))} <b>After</b> {policy}'
        regressions = sum(c["regression"] for c in changes.values())
        unit = "regression" if regressions == 1 else "regressions"
        delta = "change" if len(changes) == 1 else "changes"
        note = (f'<strong>{regressions} {unit}</strong> across {len(changes)} status {delta}'
                f' · {count * len(METRICS)} probe and metric pairs')
    if current["policy"]["mode"] == "trajectory":
        note += ("<br>History measures the replay window. Retrieval is adapter-reported. "
                 "A matching reply does not prove use of the evidence.")
    tiles = "".join(tile(key, current, prior) for key in METRICS)
    body = "".join(probe_row(name, row, before[name] if paired else None, changes)
                   for name, row in rows.items())
    labels = "".join(f"<span>{key.title()}</span>" for key in METRICS)
    assets = files("context_replay_lab")
    css = assets.joinpath("viewer.css").read_text(encoding="utf-8")
    js = assets.joinpath("viewer.js").read_text(encoding="utf-8")
    csp = ("default-src 'none'; base-uri 'none'; form-action 'none'; connect-src 'none'; "
           f"style-src 'sha256-{integrity(css)}'; script-src 'sha256-{integrity(js)}'")
    suite = escape(current["suite"])
    order = 'Before → After · Outcomes use the after state.' if paired else 'Current observations.'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Context Replay Lab</title><style>{css}</style></head>
<body><header><div class="wrap brand"><span>Context Replay Lab</span>
<small>Offline · v1 schema</small></div></header>
<main class="wrap {'paired' if paired else 'single'}">
<h1>{title}</h1><p class="policy">{policy}</p><p class="note">{note}</p>
<section aria-labelledby="totals" class="tiles">
<h2 id="totals" class="sr-only">Full run summary</h2>{tiles}</section>
<section aria-labelledby="probes"><h2 id="probes">Probes</h2>
<p>{order} Expand a probe to inspect evidence.</p>
{controls(paired)}
<div id="info" role="status">{count} probes · {count * len(METRICS)} metric results</div>
<p id="empty" hidden>No matching probes. Clear the search or reset filters.</p>
<div class="matrix"><div class="head" aria-hidden="true"><span>Probe ID</span>{labels}</div>
{body}</div></section>
<footer><h2>Reading the report</h2>
<p>Unknown means no observation. A failed check has an observed mismatch.
A regression is a pass lost to fail or unknown, or an unknown that becomes fail.</p>
<p>Missing IDs are required but absent. Blocked IDs are foreign to the session
or explicitly avoided in retrieval. Available checks the union for coverage and session isolation.
Answer checks an exact accepted variant. Simulations cannot assess answers.</p>
<p>Suite <code>{suite}</code></p></footer>
</main><script>{js}</script></body></html>
"""
