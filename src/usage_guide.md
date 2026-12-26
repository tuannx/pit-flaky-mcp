# pit-flaky-mcp usage guide

This MCP server classifies flaky tests and latent test bugs from **K repeated runs**. Every label is a pure function of measured outcomes. There is no LLM in the classification path.

The same text is returned by:

- `initialize` → `result.instructions`
- resource `pit-flaky://usage-guide` (`resources/list`, `resources/read`)
- prompt `usage_guide` (`prompts/list`, `prompts/get`)

Read this guide before calling tools. Do not invent adapters, execution claims, or language support that this server does not have.

## What this server is

`pit-flaky-mcp` is a stdio JSON-RPC MCP server with six tools:

| Tool | Role |
|---|---|
| `fork_scan` | Rank candidate repos for PIT eligibility from metadata |
| `pit_run` | Build a Maven/Gradle PIT run **plan**. Returns `executed: false`. Does not run PIT. |
| `pit_report_parse` | Parse PIT XML into mutation records and status counts |
| `flaky_predict` | Classify mutant–test pairs over K runs (rules R1–R9) |
| `mutant_stability_check` | Per-mutant stability score plus the same R1–R9 label |
| `pytest_flaky_hunt` | Run a suite K times, read JUnit XML, classify tests (rules T1–T9) |

Two axes:

1. **Mutation axis** — PIT (pitest) on JVM bytecode, then K-run classification of mutant outcomes.
2. **Pytest / JUnit axis** — repeat a test suite K times and classify per-test outcomes. This finds flaky tests. It is not mutation testing.

No LLM judges any result. Same input always yields the same labels.

## Language limits

State these limits to the caller. Do not stretch them.

- **PIT (pitest) mutates JVM bytecode only.** It works for **Java and Kotlin** through **Maven or Gradle**. It does **not** work for Python, Rust, TypeScript, Go, or C.
- **The R1–R9 classifier is language-agnostic** because it only looks at per-mutant outcomes across K runs (`KILLED`, `SURVIVED`, `TIMED_OUT`, `NO_COVERAGE`, `ERROR`, plus optional control-run `PASS`/`FAIL`).
- **`pit_report_parse` accepts only PIT XML** whose root is `<mutations>` (a lone `<mutation>` element is also accepted as a degenerate PIT report). Any other root is rejected.
- **`pit_run` only builds Maven/Gradle pitest commands.** There is **no adapter today** for other mutation tools such as Stryker, mutmut, or cargo-mutants.
- **`pytest_flaky_hunt` (v0.5)** runs a suite K times and reads JUnit XML. Through `command_template` it accepts **any runner that writes JUnit XML**. It finds flaky tests. **It is not mutation testing.**

`fork_scan` marks a repo PIT-eligible only when its build metadata contains Maven or Gradle. Python, Rust, TypeScript, Go, C, and repos with no JVM build are not PIT-eligible.

## When to pick which axis

Pick the **mutation axis** when all of the following hold:

- The target is Java or Kotlin with Maven or Gradle.
- You can obtain PIT `mutations.xml` reports (the caller runs PIT; this server only plans and classifies).
- You care about mutation-score trustworthiness, weak tests (`SURVIVED_CONFIRMED`), instability under mutation (`FLAKY_SUSPECT`), or baseline flakiness that contaminates mutation results (`UNKNOWN` / `BASELINE_FLAKY`).

Pick the **pytest / JUnit axis** when:

- You want to know which tests in a suite are flaky, stably failing, or stably passing.
- The runner can write JUnit XML (`pytest --junitxml`, Surefire, or any other JUnit-producing command via `command_template`).
- The project is Python, or any language whose tests you can repeat and record as JUnit XML.

Do **not** send Python, Rust, TypeScript, Go, or C projects through `pit_run` / `pit_report_parse`. Use `pytest_flaky_hunt` (or another JUnit-producing runner) for flaky-test hunting on those projects. Do not treat a hunt result as a mutation score.

You may run both axes on a JVM project: hunt the suite for baseline flakiness, then classify K PIT reports. A failing or unstable control run makes mutant verdicts untrustworthy (`BASELINE_FLAKY`).

## Shared rules

- **K ≥ 2** is required for any deterministic verdict. **K ≥ 3 is recommended.** `pit_run` and `pytest_flaky_hunt` reject `runs` / `k` below 2. The classifiers label K < 2 as `UNKNOWN` / `INSUFFICIENT_RUNS`.
- **Timeouts are never counted as kills** and never count as evidence of a pass or a fail. On the mutation axis, any `TIMED_OUT` that did not already match an earlier rule becomes `UNKNOWN` / `TIMEOUT_UNCONFIRMED` (R6). On the pytest axis, a timed-out run is discarded wholesale and every test is `UNKNOWN` / `RUN_TIMEOUT` (T2).
- Labels are **measurement claims**, not root-cause claims. `SURVIVED_CONFIRMED` is not automatically a bug (the mutant may be equivalent). `FLAKY` / `FLAKY_SUSPECT` means the outcome was unstable across K runs.
- Pipeline verdicts are `pass`, `warn`, or `block`.

## Mutation-axis call order

1. Optional: `fork_scan` with `{forks: [{repo, language, build, test_paths}]}` to see which JVM Maven/Gradle targets are PIT-eligible. Ranking is deterministic: eligible first, then more test paths, then repo name.
2. `pit_run` with `{repo_path, build: "maven"|"gradle", target_classes, target_tests?, runs?: K, timeout_seconds?}`. Default K is 3. The result is a **plan**:
   - `executed` is always `false`
   - `control_command` — unmutated test run
   - `pit_command` — one PIT invocation (repeat it K times with identical config)
   - `sequence` — `["control"]` plus K `"pit"` steps
   - `preconditions`, `timeout_seconds`, and a `parallel` strategy (recommended workers = min(K, CPU count); isolate per-run report dirs; merge in canonical run order)
   - Gradle plans require the `info.solidsoft.pitest` plugin in the target build
3. **The caller executes the plan** outside this server (JDK + Maven or Gradle + PIT). This server never claims a PIT run happened. After each PIT run, read that run's `mutations.xml`.
4. `pit_report_parse` with `{xml}` for each report. Output: `{mutations: [...], counts_by_status}`. Each mutation has class, method, line, mutator, status, detected, killing_test, number_of_tests_run.
5. Build classifier pairs. One pair per mutant–test observation:
   `{mutant_id, test, runs: [outcome, ...], control_runs: [PASS|FAIL, ...]}`.
   Outcomes: `KILLED | SURVIVED | TIMED_OUT | NO_COVERAGE | ERROR`.
   Pair identity used in recorded PIT pipelines is class + method + line + mutator. A mutant missing from a run's report counts as `NO_COVERAGE` for that run. Supply control-run outcomes when you have them; missing `control_runs` is recorded as 0 control runs.
6. `flaky_predict` with `{pairs}`. Output: per-pair `{label, reason, evidence}`, `counts_by_label`, and `pipeline_verdict`.
7. Optional: `mutant_stability_check` with `{mutant_id, runs, control_runs?, test?}` for one mutant. `stability_score` = modal-outcome frequency / K (ties broken by the fixed order KILLED, SURVIVED, TIMED_OUT, NO_COVERAGE, ERROR). Label and reason come from the same R1–R9 classifier.

`pit_run` does not execute Maven, Gradle, or PIT. If you need real reports, run the planned commands yourself and then parse them.

## Pytest / JUnit-axis call order

1. `pytest_flaky_hunt` with `{target, runs?: K, timeout_seconds?, max_workers?, python?, command_template?, extra_args?}`. Default K is 3. K must be ≥ 2.
2. Default runner: `[python, -m, pytest, target, --junitxml=results.xml, -q, -p, no:cacheprovider, *extra_args]`. `python` must be an interpreter that has pytest installed. pytest is a **target-runtime** tool, not a server dependency.
3. Advanced: `command_template` is an argv list with `{target}` and `{xml}` placeholders. Any runner that writes JUnit XML to `{xml}` in its working directory uses the same classifier.
4. The hunt runs K times (parallel, isolated per-run directories), parses each JUnit report, and classifies every test. Output: `results` (sorted by test id), `counts_by_label`, `pipeline_verdict`, per-run records, `k`, `workers`, `runner` (`pytest` or `custom`).
5. A process that exits non-zero still counts as a completed run when it wrote a parseable JUnit report (pytest exit 1 means tests failed). A timed-out run is not evidence.

## Mutation-axis labels (R1–R9)

Rules run **in this order**; first match wins. K is the number of mutant outcomes.

| Rule | Condition | Label | Reason |
|---|---|---|---|
| R1 | K < 2 | `UNKNOWN` | `INSUFFICIENT_RUNS` |
| R2 | any control run = `FAIL` | `UNKNOWN` | `BASELINE_FLAKY` |
| R3 | both `KILLED` and `SURVIVED` present | `FLAKY_SUSPECT` | `STATUS_INSTABILITY` |
| R4 | `NO_COVERAGE` mixed with covered outcomes | `FLAKY_SUSPECT` | `COVERAGE_NONDETERMINISM` |
| R5 | all runs `NO_COVERAGE` | `UNKNOWN` | `NEVER_COVERED` |
| R6 | any `TIMED_OUT` (and no rule above hit) | `UNKNOWN` | `TIMEOUT_UNCONFIRMED` |
| R7 | all runs `KILLED` | `KILLED_CONFIRMED` | `STABLE_KILL` |
| R8 | all runs `SURVIVED` | `SURVIVED_CONFIRMED` | `STABLE_SURVIVAL` |
| R9 | anything else (for example only `ERROR`) | `UNKNOWN` | `UNCLASSIFIED_PATTERN` |

Mutation-axis **pipeline verdict** (`flaky_predict`):

- any `BASELINE_FLAKY` → `block` (the suite's mutation score is not trustworthy)
- else any `FLAKY_SUSPECT` → `warn`
- else → `pass`

## Pytest / JUnit-axis labels (T1–T9)

Per-test outcomes from JUnit XML: `PASS | FAIL | ERROR | SKIPPED`. A test absent from a run's report is `MISSING`. Rules run **in this order**; first match wins.

| Rule | Condition | Label | Reason |
|---|---|---|---|
| T1 | fewer than 2 runs | `UNKNOWN` | `INSUFFICIENT_RUNS` |
| T2 | any run timed out | `UNKNOWN` | `RUN_TIMEOUT` |
| T3 | `MISSING` in any run | `UNKNOWN` | `MISSING_OUTCOME` |
| T4 | `PASS` in some runs and `FAIL`/`ERROR` in others | `FLAKY` | `OUTCOME_INSTABILITY` |
| T5 | `FAIL`/`ERROR` in every run | `STABLE_FAIL` | `FAILED_EVERY_RUN` |
| T6 | `PASS` in every run | `STABLE_PASS` | `PASSED_EVERY_RUN` |
| T7 | never passed; failed/errored whenever it ran (rest skipped) | `STABLE_FAIL` | `FAILED_WHENEVER_IT_RAN` |
| T8 | `SKIPPED` in every run | `UNKNOWN` | `NEVER_EXECUTED` |
| T9 | passed whenever it ran, skipped in some runs | `UNKNOWN` | `PARTIALLY_SKIPPED` |

Pytest-axis **pipeline verdict** (`pytest_flaky_hunt`):

- any `STABLE_FAIL` → `block`
- else any `FLAKY` or `UNKNOWN` → `warn`
- else → `pass`

## Tool inputs and outputs (quick reference)

**`fork_scan`**
- In: `{forks: [{repo, language, build, test_paths}]}`
- Out: `{results: [{repo, eligible, reason, test_paths, rank}], eligible_count, total}`

**`pit_run`**
- In: `{repo_path, build, target_classes, target_tests?, runs?, timeout_seconds?}`
- Out: plan with `executed: false`, commands, preconditions, parallel strategy. Never a claim that PIT ran.

**`pit_report_parse`**
- In: `{xml}` — PIT XML string
- Out: `{mutations, counts_by_status}`
- Errors: malformed XML, or a root that is not PIT (`<mutations>` / `<mutation>`)

**`flaky_predict`**
- In: `{pairs: [{mutant_id, test, runs, control_runs?}]}`
- Out: `{results, counts_by_label, pipeline_verdict}`

**`mutant_stability_check`**
- In: `{mutant_id, runs, control_runs?, test?}`
- Out: `{mutant_id, k, modal_outcome, stability_score, label, reason, evidence}`

**`pytest_flaky_hunt`**
- In: `{target, runs?, timeout_seconds?, max_workers?, python?, command_template?, extra_args?}`
- Out: `{target, runner, k, workers, runs, results, counts_by_label, pipeline_verdict}`

Unknown tool names return an MCP tool error (`isError: true`). Unknown JSON-RPC methods return `-32601`.

## How to report results

Quote the tool's labels, reason codes, and `pipeline_verdict`. Keep `pit_run`'s `executed: false` unless a separate execution step actually produced PIT reports. Do not convert timeouts into kills. Do not apply PIT tools to non-JVM languages. Do not describe `pytest_flaky_hunt` as mutation testing.
