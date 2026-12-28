# pit-flaky-mcp

An MCP server built **on top of PIT (pitest)** that predicts flaky tests and
surfaces latent test bugs, by replacing PIT's single-run verdicts with
deterministic classification over **K repeated runs** — the strategic
re-running strategy of Shi, Bell & Marinov (ISSTA 2019), who measured ~4 points
of mutation-score variance and ~9% unknown mutant–test pairs from flaky tests,
and cut unknown/flaky mutants by 79.4% with re-runs.

No LLM in the loop: every label is a pure function of measured run outcomes
(`DESIGN.md` rules R1–R9). It is the **mutation axis** of a three-axis
latent-test-bug finder: iDFlakies (order axis) × Fray (concurrency axis) ×
pit-flaky-mcp (mutation axis).

## Files

| File | What |
|---|---|
| `FORK-AUDIT.md` | Live-API audit of all 31 tuannx forks: 15 PIT-eligible, 16 not, with reasons |
| `DESIGN.md` | Tool specs, the deterministic prediction model, three-axis composition |
| `src/core.py` | All tool logic as pure functions (stdlib only) |
| `src/server.py` | MCP stdio server (JSON-RPC) exposing the tools |
| `tests/test_core.py` | v0.1 unit tests (parser, classifier, fork_scan) |
| `tests/test_v02.py` | v0.2 unit tests (pit_run, stability, ranking, hardening, e2e scenario) |
| `tests/test_v03.py` | v0.3 hard tests (determinism hashes, edge cases) |
| `tests/test_mcp_smoke.py` | v0.3 MCP stdio protocol smoke test |
| `tests/test_v04.py` | v0.4 parallel-layer tests (determinism, failure isolation, worker cap) |
| `scripts/self_dogfood.py` | Runs the repo's own suite K times through the stability classifier; `--parallel` / `--compare` modes in v0.4 |
| `tests/test_v05.py` | v0.5 pytest-axis tests (JUnit parser, T1–T9 classifier, hash-pinned hunt, real-pytest fixture hunt) |
| `scripts/pytest_hunt_dogfood.py` | v0.5 dogfood: hunts the repo's own suite and the seeded fixture at K, seq vs parallel |
| `fixtures/flaky/` | Seeded fixture suite: one stable pass, one stable fail, one counter-parity flaky, one state-dependent test |
| `fixtures/fake_junit_runner.py` | Fake JUnit-producing runner so the hunt pipeline is testable without pytest |
| `dogfood/` | Recorded dogfood evidence (self K=5 JSON, parallel K=5 JSON, pytest-hunt K=3 JSON, quickperf PIT attempt, **real PIT K=2 reports + classifier output in `dogfood/real-pit/`**) |
| `fixtures/sample-pit-report.xml` | Sample PIT XML report used by the parser tests |
| `UPSTREAM-CONTRIBUTION-DRAFT.md` | **Unpublished draft** pitest feature proposal — do not post without Tony's approval |

## Run

```bash
python3 src/server.py            # MCP over stdio
python3 -m unittest discover -s tests -v   # all tests
```

## v0.1 (scaffold)

Tools: `pit_report_parse` (PIT XML → structured records + status counts),
`flaky_predict` (K-run classifier: `KILLED_CONFIRMED`, `SURVIVED_CONFIRMED`,
`FLAKY_SUSPECT`, `UNKNOWN`; signals = status instability, control-run failure,
coverage non-determinism, timeouts), `fork_scan` (eligibility from fork
metadata). Plus the fork audit and design docs.

Tests: `python3 -m unittest discover -s tests` — **14 tests, all passing**
(one parser bug found & fixed during the run: `numberOfTestsRun` is an XML
attribute, not an element).

## v0.2 (upgrade pass, 2026-12-10)

All five tools are now real deterministic functions, each unit-tested:

| Tool | What it does | Verdict |
|---|---|---|
| `pit_run` | Builds the full run plan for a Maven/Gradle target: control command + K identical PIT commands, preconditions, timeout. **Plan only — `executed: false`, honestly marked: this VM has no JVM/Maven, so no PIT run is claimed.** | `warn` (real function, execution unverified by design) |
| `pit_report_parse` | Hardened: rejects non-PIT roots, empty reports OK, missing fields default safely | `pass` |
| `flaky_predict` | The R1–R9 classifier, unchanged semantics, now covered by the e2e scenario below | `pass` |
| `mutant_stability_check` | Per-mutant stability score = modal-outcome frequency / K (deterministic tie-break), plus the classifier's label/reason | `pass` |
| `fork_scan` | Now also **ranks** (eligible → test-path count → name) and can load the real `FORK-AUDIT.md` table (`load_fork_audit`: parses all 15 eligible rows; test asserts servicetalk/quickperf/iDFlakies/dataverse/embabel-agent/Payara/CoreNLP/lettuce/ghidra are present) | `pass` |

**End-to-end synthetic scenario** (`tests/test_v02.py::TestEndToEndScenario`):
a fabricated K=4 dataset with one pair per class — confirmed kill, confirmed
survivor, flaky suspect via unstable kill status, flaky suspect via coverage
instability, baseline-flaky contamination via control-run failure (asserted
exactly as `UNKNOWN / BASELINE_FLAKY`, pipeline verdict `block`, per DESIGN.md
R2 — not relabelled), and unknown via timeout. All labels asserted correct.

Tests: `python3 -m unittest discover -s tests` — **28 tests total (14 v0.1 +
14 v0.2), all passing.**

## v0.3 (hard tests + self-dogfood, 2026-12-10)

**Test kĩ — 59 tests, all passing** (`tests/test_v03.py`,
`tests/test_mcp_smoke.py` added; command: `python3 -m unittest discover -s tests`):

- **Determinism, hash-pinned:** the full pipeline (parse fixture → pair →
  classify → stability → fork_scan over the real FORK-AUDIT → run plan)
  produces byte-identical canonical JSON across 10 in-process repetitions
  and across 3 subprocesses with different hash seeds. Pinned SHA-256 of
  the parse+classify+scan pipeline over the fixture:
  `5fbe8fd64c774c764fdc253eaa7275212de434850a7aab60128ee692f32937b7`
  (updated from `1dde4ce3...` after `parse_pit_report` added
  `method_description`/`index`/`block` and `mutant_id` appended
  `@index:block` to avoid collisions on real Java/Kotlin PIT reports).
- **Edge cases:** empty/blank/non-XML input raises `ValueError`; single
  `<mutation>` root parses; non-numeric `lineNumber`/`numberOfTestsRun`
  degrade to `None`; duplicate mutations are preserved by the parser and
  last-wins in report pairing; K=0/K=1 → `UNKNOWN / INSUFFICIENT_RUNS`;
  all-`TIMED_OUT` → `UNKNOWN / TIMEOUT_UNCONFIRMED`; all-`ERROR` and
  kill+error mixes → `UNKNOWN / UNCLASSIFIED_PATTERN` (R9); missing
  `control_runs` is honestly recorded as 0 control runs; three-way
  stability tie resolves by the fixed priority order (score 0.3333).
- **MCP protocol smoke:** the real server is spawned over stdio;
  `initialize`, `tools/list`, and one call per tool are exercised.
  Tool names match DESIGN.md exactly (`pit_run`, `pit_report_parse`,
  `flaky_predict`, `mutant_stability_check`, `fork_scan`); unknown tool →
  `isError`, unknown method → JSON-RPC `-32601`.
- **CI:** `.github/workflows/ci.yml` runs the full suite plus a K=3
  self-dogfood on Python 3.10 and 3.12.

**Self-dogfood (the tool on itself)** — `scripts/self_dogfood.py 5`:
the repo's own 59-test suite was run **K=5 times (295 executions)** and
every test's outcomes were fed through `mutant_stability_check`.
Result (`dogfood/self-dogfood-k5.json`): **0 unstable tests, 0 tests
failing any run, minimum stability score 1.0 → verdict `pass`.**

**Real PIT pilot on tuannx/quickperf** — full evidence in
`dogfood/quickperf-pit-attempt.md`. A JDK 17 + Maven 3.9.9 toolchain was
assembled (artifacts curl-seeded into `~/.m2` because Java TLS to Maven
Central is blocked by this VM's egress middlebox; Maven run offline).
The control leg is real and green: quickperf `core`, `org.quickperf.time`
tests — **40 tests run, 0 failures, BUILD SUCCESS**. PIT 1.17.4 itself
was then attempted 3 times (package scope / single class / verbose):
every attempt completes PIT's pre-scan (mutation units created,
classpath resolved) and then dies at the coverage step —
`Coverage generation minion exited abnormally! (MINION_DIED)`, minion
side `EOFException` at `CoverageMinion.main` reading the parent channel.
No `mutations.xml` was produced, so **no PIT execution is claimed**:
this leg's verdict is `block` (VM sandbox interference with PIT's
parent↔minion channel), tracked as a GitHub issue on this repo. The
identical command on an unsandboxed machine is the recorded next step.

## v0.4 (parallel layer, 2026-12-10)

Every method in this ecosystem is K independent repeated runs, so
sequential execution is pure wasted wall-clock — but parallelism must
not break the determinism contract. v0.4 adds **parallel execution,
deterministic reduction**:

- **`core.run_parallel_jobs`** (stdlib `concurrent.futures` +
  `subprocess`): runs N independent jobs concurrently under a worker
  cap, with a per-job timeout and an isolated per-job output directory
  (also the job's default cwd, holding its `stdout.log`/`stderr.log`).
  Results are merged in a **fixed canonical order (sorted by job
  key)**, never in completion order. A job that times out (`TIMEOUT`),
  crashes (`FAILED`), or cannot start (`ERROR`) is recorded as failed
  for that job only; the others complete normally.
- **`core.collect_run_reports`**: reads each job's PIT report in
  canonical order; a failed run contributes an empty report, so its
  mutants enter the classifier as `NO_COVERAGE` for that run and the
  existing R1–R9 rules label them (e.g. a stably killed mutant with a
  lost run → `FLAKY_SUSPECT / COVERAGE_NONDETERMINISM` via R4). No
  classifier semantics changed.
- **`pit_run` plans** now carry a `parallel` strategy section:
  recommended workers = min(K, cpu_count), isolation = per-run report
  directories, merge = canonical order. Still a plan — `executed`
  remains `false`.
- **Parallel self-dogfood** (`scripts/self_dogfood.py --compare` /
  `--parallel`): the K suite executions run as concurrent subprocess
  jobs through the executor and feed the same `mutant_stability_check`.

**Measured speedup (this VM, honest numbers):** K=5 executions of the
full 70-test suite (350 executions), 5 jobs, 4 workers —
sequential **27.735 s** → parallel **13.848 s**, speedup **2.003×**.
Sequential and parallel classifications are **identical** (same
SHA-256 `b676aad300c652d622adb1cd260494718a214e9ae97dc474b21b5d463fd1e28f`
over the classification report; 0 unstable tests, min stability 1.0).
Full evidence: `dogfood/parallel-dogfood-k5.json`.

**Tests — 70 total, all passing** (`tests/test_v04.py` added):
parallel-vs-sequential executor output identical after stripping
measured fields; reports collected from parallel jobs reproduce the
pinned pipeline SHA-256 (`5fbe8fd6…`) exactly; failure isolation
(crash + hang among good jobs — good jobs still classified, failed runs
labelled by the existing rules); worker cap respected and parallelism
real (peak concurrency measured from job timestamps == cap of 2);
output hash constant across 5 repeated parallel runs whose jobs sleep
random durations (completion order varies, output does not).

## v0.5 (pytest axis, 2026-12-10)

The K-run classification is generalized from PIT mutation reports to
plain Python test suites — new MCP tool **`pytest_flaky_hunt`** (sixth
tool; server version 0.5.0):

- **Runner:** the target runs K times in parallel via the v0.4 executor
  (isolated per-run output dirs), each run producing a JUnit XML report
  (`pytest --junitxml`). pytest is a *target-runtime* tool, not a server
  dependency — `src/` remains stdlib-only, the hunt takes the path of an
  interpreter that has pytest, and any other runner that writes JUnit
  XML plugs into the same classifier via `command_template`.
- **Classifier (DESIGN.md T1–T9):** every test is labelled
  `STABLE_PASS` (passed all K runs), `STABLE_FAIL` (failed/errored all
  K), `FLAKY` (mixed outcomes), or `UNKNOWN` (a run timed out → the
  whole run is discarded, T2; a test missing from a run's report, T3;
  too few runs; never executed; partially skipped). A run whose process
  exits non-zero (pytest exit 1 = tests failed) still counts as a
  completed run when it produced a parseable report. Results are sorted
  by test id and the hunt output contains no timings, so it is
  byte-identical for identical outcomes regardless of completion order
  (hash-pinned in `tests/test_v05.py` over a fake JUnit runner).
- **Dogfood** (`scripts/pytest_hunt_dogfood.py`, evidence
  `dogfood/pytest-hunt-k3.json`, real pytest 9.2.0, K=3):
  - The repo's own 95-test suite hunted: **all 95 tests
    `STABLE_PASS`**; sequential and parallel hunts identical apart from
    the worker count (same classification SHA-256
    `b073d69f9c28c68991796a721ea200a4670e40ac03a99b6e719e9ad4ea233aa5`).
    Wall-clock: sequential **75.713 s** → parallel **17.464 s**
    (3 workers), speedup **4.335×**.
  - The seeded fixture (`fixtures/flaky/`: stable pass, stable fail,
    counter-parity flaky, state-dependent marker) hunted in both modes:
    **all four labels correct in both**. Sequential outcomes land in run
    order (`[PASS, FAIL, PASS]` / `[PASS, FAIL, FAIL]`); parallel
    outcomes are permuted (`[FAIL, PASS, PASS]` / `[FAIL, FAIL, PASS]`)
    because whichever run grabs the shared counter/marker first varies
    — the labels are invariant, which is exactly the claim. Fixture
    wall-clock: sequential 4.695 s → parallel 2.410 s (1.948×).

**Tests — 95 total, all passing** (`tests/test_v05.py` added; the two
real-pytest fixture tests skip when pytest is not installed for the
interpreter running the suite, and run in CI where it is): JUnit parser
(precedence, duplicates, malformed input), every T-rule, missing test
in one run, run timeout at both classifier and hunt level, pinned hunt
hash, parallel ≡ sequential hunt output.

## v0.6 (real PIT execution — issue #1 gate closed, 2026-12-15)

The one outstanding gap is closed. A `workflow_dispatch` GitHub Actions
workflow (`.github/workflows/pit-real-run.yml`, Temurin JDK 17, PIT
**1.17.4** pinned) ran the identical quickperf pilot on an unsandboxed
GitHub-hosted runner — full evidence in `dogfood/real-pit-quickperf.md`:

- Control run real and green again: **40/40, BUILD SUCCESS**.
- PIT completed **twice (K=2)**: each run generated **136 mutations,
  98 killed (72%)**, BUILD SUCCESS — no `MINION_DIED` outside the
  sandbox VM, confirming the 2026-12-10 block was the VM's
  parent↔minion channel, not PIT or this code.
- Both real `mutations.xml` reports are committed under
  `dogfood/real-pit/` and were fed through this repo's own
  `pit_report_parse` → `pair_outcomes_from_reports` → `flaky_predict`:
  124 paired mutants (pre-`@index:block` fix; 12 same-line collisions) →
  **90 `KILLED_CONFIRMED`, 6 `SURVIVED_CONFIRMED`, 28 `UNKNOWN`
  (NEVER_COVERED), 0 `FLAKY_SUSPECT`**; `pipeline_verdict: pass` (full
  output: `dogfood/real-pit/classifier-output.json`).
- One runner-only lesson recorded: quickperf must be built from its
  repo root (`-pl core`); building inside `core/` fails the parent
  pom's license-header check before PIT ever starts.

`pit_run` still returns `executed: false` — by design, it is a pure
plan builder; the execution it plans is now recorded as real in
`dogfood/`.

## Real JVM K=2 dogfood (2026-12-28)

Real PIT 1.17.4 K=2 runs were executed on macOS (unsandboxed) across 3 real
JVM repos — 2 Java and 1 Kotlin — and classified through `pit-flaky-mcp`
(`dogfood/real-jvm-k2/` + `dogfood/real-jvm-k2-summary.json`):

| Project | Stack | Scope | Control | Mutations / Pairs | Result |
|---|---|---|---|---|---|
| `quickperf` | Java/Maven (JDK 17) | `ExecutionTimeFormatter` | 30/30 | 58 / 58 (0 collisions) | 49 `KILLED_CONFIRMED`, 9 `SURVIVED_CONFIRMED` (4 `killingTest` diffs) |
| `HikariCP` | Java/Maven (JDK 17) | `FastList`, `UtilityElf` | 13/13 | 74 / 74 (0 collisions) | 31 `KILLED_CONFIRMED`, 12 `SURVIVED_CONFIRMED`, 31 `UNKNOWN` (8 diffs) |
| `embabel-agent-ai` | Kotlin/Maven (JDK 21) | `ThinkingDetector`, `JsonResponseText*` | 34/34 | 88 / 88 (0 collisions) | 65 `KILLED_CONFIRMED`, 23 `SURVIVED_CONFIRMED` (byte-identical) |

Findings fixed directly in `pit-flaky-mcp`:
- **Nested XML tags:** PIT 1.17.4 emits `<indexes><index>N</index></indexes>`
  and `<blocks><block>N</block></blocks>`. `parse_pit_report` now parses both
  nested and flat forms plus `method_description`, and
  `pair_outcomes_from_reports` appends `@index:block` to `mutant_id`
  (eliminating 11 collisions on `quickperf`, 3 on `HikariCP`, and 30 on Kotlin
  `embabel-agent-ai`).
- **Real-world Maven hints in `pit_run_plan`:** pass
  `-DsurefireArgLine='-Xmx256m'` when Surefire uses an unresolved
  `${surefireArgLine}` placeholder (`HikariCP`), and use
  `pitest-junit5-plugin >= 1.2.3` on JUnit 5 / Kotlin builds
  (`embabel-agent-ai`).

## Overall verdict

`pass` — every leg now has real evidence. v0.3 raised the in-VM legs to
`pass` (tests incl. determinism hashes and MCP protocol smoke;
self-dogfood K=5 clean; quickperf control run really executed, 40/40
green) and isolated the single gap with hard evidence: PIT's coverage
minion could not communicate with its parent inside the sandbox VM
(3/3 attempts, `MINION_DIED`). v0.4's parallel layer is `pass` on its
own evidence (70/70 tests; measured 2.003× dogfood speedup with
byte-identical classification). v0.5's pytest axis is `pass` on its own
evidence (95/95 tests; real-pytest dogfood hunts at K=3, all labels
correct, sequential ≡ parallel). v0.6 closes the real-PIT gap on GitHub
Actions (`dogfood/real-pit/`), and the 2026-12-28 macOS dogfood extends
it across Java and Kotlin (`dogfood/real-jvm-k2/`) with 0 `mutant_id`
collisions across all 220 real mutations (`tests/test_real_pit.py`).
The historical `warn`-era record stays in
`dogfood/quickperf-pit-attempt.md`.
