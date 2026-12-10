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

## Overall verdict

`warn` — the deterministic core (parser, classifier, stability, fork scan,
run-plan builder) is implemented and fully green on tests, and the fork audit
is live-API evidence. The one unproven link is *executing* PIT itself: no JVM
exists in this environment, so `pit_run` stops at an honest, executable plan.
First real run should be the pilot target from the audit: **tuannx/quickperf**
(small, Maven-native, known thread-safety bugs) on a machine with a JDK.
