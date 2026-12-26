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

Optional installation with `python3 -m pip install .` adds the `context-replay`
command. Building may fetch setuptools. The source commands above work in a
fresh virtual environment even without pip.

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

## Limits and privacy

This is a deterministic harness for controlled synthetic tests. It does not
grade free-form semantics, prove causal grounding, validate the truth of
self-reported traces or provide a model leaderboard. Record your model version,
sampling settings and adapter revision alongside reports. Fingerprints detect
input drift, not tampering. A prefix export repeats history at every probe, so
large custom suites may generate large files. Use trusted, bounded input.

The CLI makes no network calls and runs no adapter code. Requests contain
full message text and traces can contain answers. Use synthetic data only.
Reports omit raw questions and answers but can expose IDs. Review artifacts
before sharing and keep any external adapter's data handling in mind.

Run the test suite with `python3 -m unittest discover -s tests -v`.
The GitHub workflow uses a standard Ubuntu runner with read-only repository
permissions and no API keys. [MIT license](LICENSE).

## 中文说明

这是一个离线的智能体上下文回归测试工具。进入仓库运行
`python3 -m context_replay_lab run --window 2 --top-k 1`，可查看历史保留、
检索覆盖、合并后证据和最终答案四项结果。内置模拟不调用模型，答案一栏全部为未知。
用 `export` 导出合成请求，用自己的程序生成 JSONL 观测，再通过
`run --observations traces.jsonl` 评分。用 `compare` 比较同一套场景的两次
JSON 报告，超出回归阈值时退出码为 1。导出文件含所有会话的原文，请只用合成数据。
