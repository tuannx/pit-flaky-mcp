# pit-flaky-mcp — Design

An MCP server that sits **on top of PIT (pitest)** and turns repeated PIT runs into
deterministic verdicts about flaky tests and latent test bugs. No LLM anywhere in the
classification path: every label is a pure function of measured run data.

## Why (research anchor)

Shi, Bell & Marinov, ISSTA 2019 — *Mitigating the Effects of Flaky Tests on Mutation
Testing*: mutation testing assumes deterministic tests. With flaky tests present,
mutation scores varied ~4 points between repeated runs and ~9% of mutant–test pairs
had **unknown** status. Their fix — modify PIT to **strategically re-run** tests —
cut unknown/flaky mutants by **79.4%**. This tool operationalises that paper as an
MCP server: re-run, measure instability, classify deterministically.
(August Shi = `august782`, a maintainer of iDFlakies — the same research lineage as
Tony's order-dependency work; this tool is the mutation axis of that program.)

PIT problem classes the design must handle: equivalent mutants (out of scope for
flaky labels — a consistently surviving mutant is a *signal*, never auto-called a
bug), performance overhead on large codebases (→ scoped runs, per-module),
false positives from non-testable conditions, the weak baseline assumption
(PIT trusts a single green run → we add control runs), non-deterministic coverage,
timeouts (PIT may count a timeout as a kill → we never do), mutants in
trivial/generated code (→ caller-side scoping, reported as-is).

## Tools

### `pit_run` ✅ implemented in v0.2 as a deterministic run-plan builder (execution honestly marked `executed: false` — no JVM in this environment)
- In: `{repo_path, build: "maven"|"gradle", target_classes[], target_tests[], runs: K, timeout_seconds}`
- Out: `{run_id, per_run: [{pit_xml_path, exit_code, duration_s}], control_runs: [...]}`
- Behaviour: runs the control suite (no mutation) once per repetition, then PIT K
  times with identical config; stores every XML report. Deterministic config
  (fixed mutator set, fixed test order seed where the build allows).

### `pit_report_parse` ✅ implemented in scaffold
- In: `{xml: "<pit xml string>"}` or `{path}` in the server wrapper.
- Out: `{mutations: [{mutated_class, mutated_method, line, mutator, status,
  detected, killing_test, number_of_tests_run}], counts_by_status}`.
- Pure parser (stdlib `xml.etree`), no side effects.

### `flaky_predict` ✅ implemented in scaffold
- In: `{pairs: [{mutant_id, test, runs: [outcome,...], control_runs: [outcome,...]}]}`
  where a run outcome ∈ `KILLED | SURVIVED | TIMED_OUT | NO_COVERAGE | ERROR`,
  and a control outcome ∈ `PASS | FAIL`.
- Out: per pair `{label, reason, evidence: {k, kills, survives, timeouts, no_coverage, control_fails}}`
  plus aggregate counts. Pure function — same input, same output, always.

### `mutant_stability_check` ✅ implemented in v0.2 (per-mutant stability score = modal-outcome frequency / K, deterministic tie-break, label from the classifier)
- In: `{mutant_id, repo_path, K}` — re-runs PIT restricted to one mutant K times,
  feeds the outcomes to `flaky_predict`, returns the single-pair verdict.
  This is Shi et al.'s strategic re-running, exposed per-mutant.

### `pytest_flaky_hunt` ✅ implemented in v0.5 (the pytest axis: K-run flaky classification generalized from PIT reports to plain Python suites)
- In: `{target, runs (K), timeout_seconds?, python?, command_template?, extra_args?}`
- Runs the target K times in parallel via the v0.4 executor (isolated
  per-run output dirs), parses each run's JUnit XML, and classifies every
  test under rules T1–T9 (below). pytest is a target-runtime tool, not a
  server dependency — `src/` stays stdlib-only, and any runner that
  writes JUnit XML can be plugged in via `command_template`.

### `fork_scan` ✅ implemented in scaffold (data-driven)
- In: `{forks: [{repo, language, build, test_paths}]}` (shape of FORK-AUDIT data)
- Out: per fork `{eligible: bool, reason}` under the rule: JVM build file
  (Maven/Gradle) ⇒ eligible; otherwise not, with the one-line reason.

## The deterministic prediction model

For one mutant–test pair observed over **K** repeated PIT runs (K ≥ 2 required,
K ≥ 3 recommended), plus **control runs** of the same test with no mutation:

Signals:
- **(a) Status instability** — the pair is `KILLED` in some runs and `SURVIVED` in
  others. A deterministic test cannot do both against the same mutant.
- **(b) Baseline flakiness** — the test fails (or is unstable) in control runs with
  no mutation at all. Then *no* mutant verdict for that test is trustworthy.
- **(c) Non-deterministic coverage** — the mutant is covered (`KILLED`/`SURVIVED`)
  in some runs and `NO_COVERAGE` in others, with the same test order/config.
- **(d) Timeouts** — `TIMED_OUT` outcomes. A timeout is **never** evidence of a
  kill (it may be slowness, a hang, or an infinite loop in the mutant).

Rules, evaluated **in this exact order** (first match wins):

| # | Condition | Label | Reason code |
|---|---|---|---|
| R1 | K < 2 | `UNKNOWN` | `INSUFFICIENT_RUNS` |
| R2 | any control run = `FAIL` | `UNKNOWN` | `BASELINE_FLAKY` |
| R3 | both `KILLED` and `SURVIVED` present | `FLAKY_SUSPECT` | `STATUS_INSTABILITY` |
| R4 | `NO_COVERAGE` mixed with covered outcomes | `FLAKY_SUSPECT` | `COVERAGE_NONDETERMINISM` |
| R5 | all runs `NO_COVERAGE` | `UNKNOWN` | `NEVER_COVERED` |
| R6 | any `TIMED_OUT` (and no rule above hit) | `UNKNOWN` | `TIMEOUT_UNCONFIRMED` |
| R7 | all runs `KILLED` | `KILLED_CONFIRMED` | `STABLE_KILL` |
| R8 | all runs `SURVIVED` | `SURVIVED_CONFIRMED` | `STABLE_SURVIVAL` |
| R9 | anything else (e.g. only `ERROR`) | `UNKNOWN` | `UNCLASSIFIED_PATTERN` |

Labels: `KILLED_CONFIRMED`, `SURVIVED_CONFIRMED`, `FLAKY_SUSPECT`, `UNKNOWN`.
Note what the model refuses to do: a `SURVIVED_CONFIRMED` mutant is *not* labelled
a bug (it may be an equivalent mutant or a genuinely weak test — human/test-review
territory), and a `FLAKY_SUSPECT` is a *measurement* claim ("this pair is unstable
across K runs"), never a root-cause claim. Root cause is the job of the other axes:

## The pytest-axis model (v0.5)

The same K-run idea applied to a plain Python suite: each run produces
per-test outcomes `PASS | FAIL | ERROR | SKIPPED` (from its JUnit XML);
a test absent from a run's report is `MISSING` for that run. Rules are
evaluated **in order**, first match wins:

| # | Condition | Label | Reason |
|---|---|---|---|
| T1 | fewer than 2 runs | `UNKNOWN` | `INSUFFICIENT_RUNS` |
| T2 | any run timed out | `UNKNOWN` | `RUN_TIMEOUT` |
| T3 | `MISSING` in any run | `UNKNOWN` | `MISSING_OUTCOME` |
| T4 | `PASS` in some runs and `FAIL`/`ERROR` in others | `FLAKY` | `OUTCOME_INSTABILITY` |
| T5 | `FAIL`/`ERROR` in every run | `STABLE_FAIL` | `FAILED_EVERY_RUN` |
| T6 | `PASS` in every run | `STABLE_PASS` | `PASSED_EVERY_RUN` |
| T7 | never passed, failed/errored whenever it ran (rest skipped) | `STABLE_FAIL` | `FAILED_WHENEVER_IT_RAN` |
| T8 | `SKIPPED` in every run | `UNKNOWN` | `NEVER_EXECUTED` |
| T9 | passed whenever it ran, skipped in some runs | `UNKNOWN` | `PARTIALLY_SKIPPED` |

Labels: `STABLE_PASS`, `STABLE_FAIL`, `FLAKY`, `UNKNOWN`. The hunt's
pipeline verdict: any `STABLE_FAIL` → `block`; else any `FLAKY` or
`UNKNOWN` → `warn`; else `pass`. As on the PIT axis, a timed-out run is
never evidence: the whole run is discarded and T2 labels every test
`UNKNOWN`. Note the honest limit of outcome-only classification: an
order/state-dependent test whose outcome flips across runs is labelled
`FLAKY` — the label is a measurement claim, not a root-cause claim;
separating "flaky" from "order-dependent" is the order axis's job.

## Three-axis composition — one latent-test-bug finder

| Axis | Tool | What it varies | Catches |
|---|---|---|---|
| Order | **iDFlakies** | test execution order | order-dependent tests (shared state, pollution) |
| Concurrency | **Fray** | thread interleavings (deterministic scheduling) | concurrency flakiness, races in tests & code |
| Mutation | **pit-flaky-mcp** (this) | code under test (mutants) + repeated runs | tests too weak to kill mutants, instability exposed under mutation load, baseline flakiness contaminating mutation scores |

Workflow: `pit-flaky-mcp` flags `FLAKY_SUSPECT` pairs → hand the same test to
iDFlakies (does order explain it?) → if not, Fray (does interleaving explain it?)
→ if neither, the flakiness is intrinsic (async wait, time, randomness, external
state). `SURVIVED_CONFIRMED` mutants feed a separate queue: weak-test review.
Every hand-off carries the evidence record (run outcomes), so each axis' verdict
stays deterministic and auditable — `pass | warn | block` at the pipeline level:
all pairs confirmed → `pass`; any `FLAKY_SUSPECT` → `warn`; any `BASELINE_FLAKY`
contamination → `block` (the suite's mutation score is not trustworthy at all).

## PIT problem-class coverage

- Equivalent mutants → `SURVIVED_CONFIRMED`, explicitly not auto-judged.
- Weak baseline (single green run) → control runs + R2.
- Non-deterministic coverage → signal (c), R4.
- Timeouts → signal (d), R6; timeouts never count as kills here.
- Performance on large codebases → `pit_run` is scoped (target classes/tests,
  per-module on dataverse/maven/Payara per FORK-AUDIT).
- Mutants in trivial/generated code → caller's scoping; parser preserves mutator +
  location so downstream filters can exclude by package/path deterministically.

## Scaffold status

v0.1: `pit_report_parse`, `flaky_predict`, `fork_scan` + MCP stdio server —
14 tests passing. v0.2: all five tools implemented as real deterministic
functions (`pit_run` as a run-plan builder with `executed: false` honestly
marked — actually executing pitest needs a JVM/Maven environment, which this
VM does not have), parser hardened, `fork_scan` ranking + FORK-AUDIT loading,
end-to-end synthetic scenario test — 28 tests total, all passing.
v0.3: hard tests (determinism hash-pinned incl. across processes, edge
cases, MCP stdio protocol smoke) — 59 tests total, all passing; CI workflow;
self-dogfood K=5 clean (295 executions, 0 unstable). A JDK/Maven toolchain
was assembled and a real PIT 1.17.4 run on tuannx/quickperf was attempted:
control tests really executed (40/40 green) but PIT's coverage minion dies
in this VM (`MINION_DIED`, EOF on the parent↔minion channel, 3/3 attempts)
— see `dogfood/quickperf-pit-attempt.md`. `pit_run` still marks
`executed: false` for real runs until a real `mutations.xml` exists.
v0.4: parallel layer (`run_parallel_jobs`: worker cap, per-job timeout,
isolated output dirs, canonical-order merge, failure isolation) —
70 tests total, measured 2.003× self-dogfood speedup at K=5 with
byte-identical classification. v0.5: the pytest axis — `pytest_flaky_hunt`
plus the JUnit parser and T1–T9 classifier above; 95 tests total;
real-pytest dogfood at K=3 (repo suite: all 95 tests `STABLE_PASS`,
sequential 75.713 s → parallel 17.464 s; seeded fixture: all four
labels correct in both modes) — evidence `dogfood/pytest-hunt-k3.json`.
