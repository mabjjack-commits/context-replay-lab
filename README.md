# Context Replay Lab

Find the first point where an agent loses a fact. Replay a synthetic conversation
against a window policy, a retriever, or your own instrumented agent. Compare
the same checkpoints after you change the system.

Python 3.9+ · standard library · offline by default · [中文说明](#中文说明)

## Try a regression in one minute

From a checkout, no install is needed.

```sh
python3 -m context_replay_lab run --window 2 --top-k 1
```

Three rows from the built-in simulation show why the stages are separate.

| Probe | History | Retrieval | Available | Answer |
|---|---|---|---|---|
| early-delay | fail | pass | pass | unknown |
| follow-time | fail | fail | fail | unknown |
| citation | fail | pass | pass | unknown |

The short window dropped the delivery route. Lexical search recovered it.
The follow-up “When does that one start?” needs the agenda, topic selection
and times. Searching for those words does poorly. The simulation never calls
a model, so **all 12 answers remain unknown**.

```sh
python3 -m context_replay_lab run --window 100 --format json > before.report.json
python3 -m context_replay_lab run --window 2 --format json > after.report.json
python3 -m context_replay_lab compare before.report.json after.report.json --metric history
```

The last command intentionally exits **1** with five history regressions.
Try `--allow 5` to accept five, or `--format json` for machine-readable changes.
Without `--metric`, all four metrics count. Improvements never cancel regressions.
Reports must match in schema, suite fingerprint (including labels) and probe IDs.

* A pass becoming fail or unknown counts as a regression. Unknown becoming fail
  also counts. The unit is a **probe and metric pair**. Other changes are listed.
* For an absolute gate, use `run --require-pass available --window 4 --top-k 2`.
  Repeat `--require-pass` for more metrics. Unknown also fails this gate.
* Exit codes are 0 for successful processing within limits, 1 for a breached
  gate and 2 for invalid arguments, data or file errors. With no gate, `run`
  reports failures without exiting 1.

Both `compare` and `view` reject inconsistent reports with exit code 2 and
empty stdout. For example, a zero window cannot deliver a nonempty history.
Two reports for the same probe must agree on the required evidence count
when both have evidence observations. Checks run before metric filtering or
regression allowances. They can catch contradictions in counts and policies
but cannot authenticate a trace or verify unreported behavior.

Optional installation with `python3 -m pip install .` adds the `context-replay`
command. Building may fetch setuptools. The source commands above work in a
fresh virtual environment even without pip.

## Replay a trajectory with real feedback

Use **trajectory** for a question like “repeat the code you chose.” Each reply
becomes an assistant message in the next turn of that session. Plain `run`
and `export` still test independent prefixes. They never append probe responses.

### Reproduce a stale correction

```sh
python3 -m context_replay_lab trajectory demo --adapter first --require-pass answer --format json > first.report.json
python3 -m context_replay_lab trajectory demo --adapter stale --format json > stale.report.json
python3 -m context_replay_lab view first.report.json stale.report.json > lots.report.html
python3 -m context_replay_lab compare first.report.json stale.report.json
```

The last command intentionally exits 1. Seven turns alternate between two depots.
The `first` and `last` selectors choose different valid lots. Both must repeat
their own choices. The deliberately faulty `stale` selector retrieves an earlier
reply at `north-edit` and ignores replacement notice `n2`. Retrieval and answer
regress together. At `north-confirm` it repeats its **actual wrong reply** and
passes that local consistency check. The correction failure still counts.
Use `--window 0` to reproduce dropped history or `--require-pass history` to
fail a build on any missing input. The selectors are small deterministic rules
for the depot vocabulary, with no model calls.

### Connect your own client one turn at a time

A trusted controller keeps the labeled suite and JSONL replies private.
Only pass the single request returned by `next` to the adapter. For a first
request, omit `--replies`. Then repeat with the accumulated prefix until
`{"done": true}`. Each invocation reads a finite file or stdin through EOF.

```sh
python3 -m context_replay_lab trajectory next
python3 -m context_replay_lab trajectory demo --adapter last --format jsonl > lots.jsonl
head -n 2 lots.jsonl | python3 -m context_replay_lab trajectory next --replies -
python3 -m context_replay_lab trajectory score --replies lots.jsonl --require-pass answer
```

The third command reconstructs turn 3. Only north's history appears, including
the selected `LIME-3` from turn 1. The example uses demo replies to make this
easy to try. In your controller replace them with outputs from your system.

| Request field | Meaning |
|---|---|
| `protocol`, `turn`, `session` | Wire version, one-based global turn, synthetic routing key |
| `messages` | Ordered prior messages for this session only, each with `id`, `role`, `text` |
| `question` | Current question, separate from history |
| `request_id` | Fingerprint of this request, window setting and previous same-session reply chain |

Return one JSON object per line in global turn order. Copy the actual turn
and request ID from the request. A Python controller can build a reply with
`{"turn": r["turn"], "request_id": r["request_id"], "answer": output}`.
Append each reply exactly once. Optional `retrieved` lists unique, earlier
IDs in this session, including IDs outside the delivered window if your
system has memory. Missing or null means unobserved. An empty list records
zero hits. No other fields are accepted. A blank answer is invalid here.

* **Closed loop** means each new answer is generated from the current request
  before asking for the next one. The demo does this internally. A controller
  using `next` can do the same. A changed answer invalidates subsequent
  same-session request IDs, even if the answer has fallen outside the window.
* **Offline scoring** with `score` reconstructs requests from a complete
  transcript. It rejects missing, extra, duplicate, stale, out-of-order or
  cross-session records. It cannot attest how a client actually ran.
  History measures what the harness supplies. Retrieval is self-reported.
  No metric proves grounding or detects private memory inside an adapter.
* Send each session to isolated adapter state. The global turn reveals timing,
  but no foreign messages, answer key, probe name, grades or future text are
  sent in a request. Keep the suite, controller, transcript and reports out
  of the adapter's filesystem and prompts. This CLI neither launches arbitrary
  executables nor provides a process sandbox.
* The trajectory report schema is `context-replay-lab/trajectory-report-v1`.
  `compare` and `view` require matching modes and suites. The suite digest
  includes the labels. A separate transcript digest identifies the reply
  path even when outcome counts match. Digests detect drift and can reveal
  guesses about low-entropy data. Use synthetic data exclusively.

### Author a trajectory

Start with `python3 -m context_replay_lab trajectory suite > timeline.json`.
Use the same `--suite timeline.json` and `--window N` for every step, including
scoring. Omit the window to deliver the full current session. A numeric window
keeps the last N messages before the question. Each answered turn K appends
the user question as `turn-K-q` and the assistant reply as `turn-K-a`.
The `turn-` prefix is reserved. Standard probe fields are described under
[Write a scenario](#write-a-scenario). For a dynamic check, replace `answers`
with `"copy": "turn-1-a"` and include that ID in `required`. It must name an
earlier generated answer in the same session. Exact matching uses the normal
case folding and trimming rules.

Trajectory limits are 256 KiB of suite JSON, 256 events including up to 64
probes, 64 IDs per label list, 64 accepted alternatives, 4,096 characters per
message, question or answer and 64 KiB per JSONL reply including the newline.
Windows range from 0 to 320 messages. Keep raw JSONL private. Reports contain
IDs, policy information, digests and metrics only.

## Open an offline report

Render a JSON run on its own or put two runs side by side. The viewer accepts
the v1 JSON reports emitted by version 0.1.0 too. Use a full JSON report
from `run`, `trajectory demo` or `trajectory score`. A `compare` change list
does not contain the original results.

```sh
python3 -m context_replay_lab run --window 100 --top-k 1 --format json > wide.report.json
python3 -m context_replay_lab run --window 2 --top-k 2 --format json > narrow.report.json
python3 -m context_replay_lab view wide.report.json narrow.report.json > review.report.html
python3 -m context_replay_lab view narrow.report.json > single.report.html
```

Open **review.report.html** directly in a browser. The first argument is the
baseline, the second is the candidate. The page shows eight regressions and
one other status change across 48 probe and metric pairs in this example.
The simulations leave all answer checks unobserved.

1. Select **Retrieval** and **Blocked IDs**, then search for `m14`.
2. Expand **citation**. The shorter history lost the ledger entry `m13`.
   Retrieval still found it, along with the conflicting label `m14`.
3. **Available** passes because the evidence is present. **Retrieval** fails
   because the search also returned a blocked source. The answer is unknown.

Filters match within one metric. The whole probe stays visible for context,
with matching cells outlined. Outcome filters use the candidate. Search matches
probe names and missing or blocked IDs from either run, ignoring case. Summary
cards always cover the entire run. Use Tab and Enter or Space to inspect a row.
Without JavaScript, all probe details remain accessible through native disclosure
controls. The page embeds its own CSS and script and needs no server or CDN.

One input may be `-` for stdin. The viewer writes UTF-8 HTML to stdout. Use
a different destination from the input files because shell redirection truncates
files first. Rendering exits 0 even when it finds regressions. Keep `compare`
for CI gates. Malformed or mismatched reports exit 2 without producing a page.

Each input is limited to 4 MiB, 1,000 probes, 20,000 combined missing and blocked
ID occurrences and nonnegative integer counts below 2⁶³. The viewer rejects
extra fields, invalid IDs and inconsistent summaries. It embeds no raw JSON,
prompts, answers, local paths or trace text. Probe and evidence IDs, counts,
policy settings and the suite fingerprint **are visible**. Filters only change
the display. Never treat hiding a row as redaction.

## What is measured?

Every checkpoint names all required message IDs. Each metric is evaluated
independently. Reports give counts, per-probe statuses, missing IDs and
blocked IDs. JSON also includes observed and required-hit counts.

| Metric | Pass condition | Unknown when |
|---|---|---|
| history | Retained input contains every required ID and no other session's message | History missing |
| retrieval | Retrieved IDs cover every required ID, with no foreign or explicitly avoided IDs | Retrieval missing |
| available | Union of history and retrieval covers all requirements without cross-session access | Either list missing |
| answer | Whole answer matches an accepted string after trimming outer whitespace and Unicode case folding | Answer missing |

Old turns may belong in a transcript. The retrieval check can penalize
resurfacing a superseded value even when the new one is also present.
`available` measures evidence coverage and session isolation only. It does
not check stale distractors, ordering or whether a model actually used a fact.
If `required` is empty, an observed empty list passes. This allows negative
checks such as a callsign that exists only in a different session.

The built-in suite tests immediate and delayed recall, two linked workshop
questions, a correction before and after the edit, a pass at 17:59 and at its
exclusive 18:00 cutoff, isolation including a same-key collision in two
sessions, and an exact source citation after pruning. The clock is fictional.
Change the delay with `--gap 1000` (0–10000 filler messages, default 32).

The reference simulator keeps the last `--window` same-session messages
(default 4, counting messages, not tokens). Optional `--top-k K` ranks the
whole same-session prefix by the number of distinct shared case-folded
`\w+` terms, breaking ties by recency and skipping zero overlap. It can
retrieve a retained turn. Omit the flag for unknown retrieval or set it to
zero for an observed empty list.

## Connect a system without a plugin

```sh
python3 -m context_replay_lab export > requests.jsonl
python3 examples/adapter.py < requests.jsonl > traces.jsonl
python3 -m context_replay_lab run --observations traces.jsonl > results.report.md
```

[The example](examples/adapter.py) is a tiny session-aware callsign lookup.
It answers three probes and leaves nine unobserved. Substitute any executable
that reads and emits one JSON object per line. Use `--observations -` for stdin.
Use the same `--gap` or `--suite` at export and scoring time.

1. Each request contains `probe`, `request_id`, `session`, `question` and
   `messages` in chronological order. It includes **all sessions** up to this
   question so a harness can exercise isolation. Route each message by session
   before calling a model. Keep IDs as metadata. For citation tests, make
   message IDs visible to the answering system.
2. Reset state for each request and replay its prefix. Probe questions and
   generated answers never become subsequent turns. Keep the probe ID out
   of prompts. The exported request omits scoring labels and future turns.
3. Echo `probe` and `request_id` unchanged. Record the IDs actually retained
   and retrieved, plus the final answer. For example, an adapter can emit
   this Python object using the current request `r`.

```python
{"probe": r["probe"], "request_id": r["request_id"],
 "history": ["m14", "m15"], "retrieved": ["m13"], "answer": "42 g [m13]"}
```

That example is for the citation probe only. If instrumentation is unavailable,
omit the field or send `null`. An empty list is observed and an empty answer
is a failed attempt. Entire missing records are unknown. Sparse, unordered
results are accepted. Unknown probes, stale request fingerprints, duplicate
records or IDs, unseen messages and unexpected fields are errors.

## Write a scenario

`python3 -m context_replay_lab suite > cases.json` writes the labeled suite.
Edit it or start with a small UTF-8 JSON array like this one.

```json
[
  {"id":"m1","session":"a","role":"user","text":"The kiln mark is K-4."},
  {"id":"m2","session":"a","role":"user","text":"Correction, use K-9."},
  {"probe":"mark","session":"a","question":"Current kiln mark? Code only.",
   "required":["m2"],"avoid":["m1"],"answers":["K-9"]}
]
```

Run `python3 -m context_replay_lab run --suite cases.json --window 1 --top-k 1`.
Messages have a unique ID and a role of `user`, `assistant` or `system`.
Probes have unique names. IDs, probe names and sessions start with an ASCII
letter or digit and allow letters, digits, dots and hyphens up to 64 characters.
Labels must reference earlier messages in the same session. `required` and
`avoid` must be disjoint. Use multiple accepted answers for exact variants.

For a harder example, try the [Chinese handoff suite](examples/handoff.json).
The north gallery corrects a destination while keeping the original packaging.
The first message is a stale retrieval for a destination-only question but
essential when the next question asks for both fields. A separate gallery
keeps its own instructions even after the first gallery cancels delivery.

```sh
python3 -m context_replay_lab run --suite examples/handoff.json --window 1 --format json |
  python3 -m context_replay_lab view - > handoff.report.html
```

The lexical baseline does not segment Chinese words. Use the export interface
to test a language-aware retriever.

## Limits and privacy

This is a deterministic harness for controlled synthetic tests. It does not
grade free-form semantics, prove causal grounding, validate the truth of
self-reported traces or provide a model leaderboard. Record your model version,
sampling settings and adapter revision alongside reports. Fingerprints detect
input drift, not tampering. A prefix export repeats history at every probe, so
large custom suites may generate large files. Use trusted, bounded input.

The CLI makes no network calls and never loads external adapter code. Requests contain
full message text and traces can contain answers. Use synthetic data only.
Reports omit raw questions and answers but can expose IDs. Review artifacts
before sharing and keep any external adapter's data handling in mind.

Run the test suite with `python3 -m unittest discover -s tests -v`.
The GitHub workflow uses a standard Ubuntu runner with read-only repository
permissions and no API keys. The optional [browser checks](tests/browser_check.py)
use Playwright in a separate development environment with Chromium installed.
Run `python3 tests/browser_check.py` or add `--channel msedge` to use Edge.
These checks open a temporary local report offline and exercise keyboard
controls, small screens, filtering, network isolation and the script-free view.
Playwright is only needed for this optional check. [MIT license](LICENSE).

## 中文说明

这是一个离线的智能体上下文回归测试工具。进入仓库运行
`python3 -m context_replay_lab run --window 2 --top-k 1`，可查看历史保留、
检索覆盖、合并后证据和最终答案四项结果。内置模拟不调用模型，答案一栏全部为未知。
用 `export` 导出合成请求，用自己的程序生成 JSONL 观测，再通过
`run --observations traces.jsonl` 评分。用 `compare` 比较同一套场景的两次
JSON 报告，超出回归阈值时退出码为 1。若报告中的策略与观测矛盾，或同一题在两份
报告中可推算出的必需证据数量不同，`compare` 和 `view` 都会以退出码 2 拒绝处理。
通过一致性检查不能证明外部系统实际上使用了哪些证据。使用
`python3 -m context_replay_lab view before.report.json after.report.json > review.report.html`
可在浏览器离线对比，按指标、结果和证据编号筛选。HTML 含编号和统计，不含问题或回答原文。
[中文交接示例](examples/handoff.json)演示了旧消息里部分信息失效、其余信息仍需保留的情况。
独立模式 `export` 导出的请求含所有会话的原文，请只用合成数据。

需要测试上一轮真实回复怎样影响下一轮时，运行
`python3 -m context_replay_lab trajectory demo --adapter stale`。两个仓库交错选货，
旧记录导致更正失败，下一轮仍可能准确复述这个错误选择。
`trajectory next` 每次只输出当前会话的一个请求。由可信控制器保存回包，
再把新请求送给隔离的适配器，就能完成闭环。`trajectory score` 只按已提供的完整
回包重建时间线，不能证明模型真正使用了哪些证据。回包、标注和原文请勿共享。
