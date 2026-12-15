# Dogfood evidence — REAL PIT execution on tuannx/quickperf via GitHub Actions (2026-12-15)

Closes the gate in issue #1. Supersedes the *execution* verdict of
`dogfood/quickperf-pit-attempt.md` (2026-12-10, sandbox VM, `MINION_DIED`);
that file stays as the historical record of the blocked attempt.

## Claim

PIT 1.17.4 completes real runs on an unsandboxed machine (GitHub-hosted
`ubuntu-latest` runner), and its real `mutations.xml` output is parsed by
this repo's `pit_report_parse` (`core.parse_pit_report`) and classified by
`flaky_predict` at K=2 with deterministic counts.

## Evidence

- Workflow: `.github/workflows/pit-real-run.yml` (`workflow_dispatch`),
  pinned: Temurin JDK **17**, PIT **1.17.4**
  (`org.pitest:pitest-maven:1.17.4:mutationCoverage`, XML output,
  `timestampedReports=false`, threads=1).
- Successful run: https://github.com/tuannx/pit-flaky-mcp/actions/runs/49495575383
  (all steps green, job in 45s). Artifact `pit-real-run` = control log +
  run1/run2 `pit.log` + `mutations.xml`.
- Earlier failed run (kept for the record):
  https://github.com/tuannx/pit-flaky-mcp/actions/runs/49495063360 —
  failed in the *control* leg, before PIT: building from inside `core/`
  makes the parent pom's `license-maven-plugin` fail to find
  `update-licence-header.txt` (it lives at the quickperf repo root).
  Fixed by running all Maven steps from the repo root with `-pl core`
  (PR #3). Not a PIT failure.
- Target: clone of `tuannx/quickperf` at run time, module `core`,
  targetClasses `org.quickperf.time.*`, targetTests `org.quickperf.time.*`;
  clone-local change only: `.mvn/extensions.xml` disabled (unresolvable
  SNAPSHOT extension), same as the 2026-12-10 attempt.

### Control run — REAL, green (runner log)

```
Tests run: 32 - FormatExecutionTimeTest
Tests run: 4  - FormatExecutionTimeAndAppendNsTest
Tests run: 3  - ExecutionTimeComparisonTest
Tests run: 1  - MaxExecutionTimeVerifierTest
Tests run: 40, Failures: 0, Errors: 0, Skipped: 0
BUILD SUCCESS
```

### PIT runs — REAL, both complete

| Run | PIT summary (log) | mutations in XML | KILLED | SURVIVED | NO_COVERAGE |
|-----|-------------------|------------------|--------|----------|-------------|
| run1 | Generated 136 mutations, Killed 98 (72%), BUILD SUCCESS | 136 | 98 | 10 | 28 |
| run2 | Generated 136 mutations, Killed 98 (72%), BUILD SUCCESS | 136 | 98 | 10 | 28 |

No `MINION_DIED` on the runner: the coverage minion communicates with its
parent normally outside the sandbox VM — confirming the 2026-12-10 reading
that the block was the VM's process channel, not PIT or this code.

Committed reports (this directory):

- `real-pit/run1/mutations.xml` — SHA-256 `2d73de2deee27b3f1510c0d82ea0eaa6ec92812a02806f2003801a7a8cdff88b`
- `real-pit/run2/mutations.xml` — SHA-256 `04c35edd53fdbcba1763794af51a7c1131980af0df6b436ebfb07087865ab35d`

(The two files differ byte-wise — PIT reports embed per-run details —
while every status count is identical across runs.)

### Parser + classifier on the real reports (repo's own code, K=2)

Pipeline: `parse_pit_report` ×2 → `pair_outcomes_from_reports` →
`flaky_predict`. Full output: `real-pit/classifier-output.json`.

- Paired mutants (class+method+line+mutator keys): **124**
  (136 mutations per report; duplicate keys collapse last-wins in
  pairing, per the parser's documented semantics).
- Counts by label:
  - `KILLED_CONFIRMED` (STABLE_KILL): **90**
  - `SURVIVED_CONFIRMED` (STABLE_SURVIVAL): **6**
  - `UNKNOWN` (NEVER_COVERED): **28**
  - `FLAKY_SUSPECT`: **0**
- `pipeline_verdict`: **`pass`** (no FLAKY_SUSPECT, no BASELINE_FLAKY;
  control leg recorded separately above: 40/40 green).

Repo test suite at this commit: `python3 -m unittest discover -s tests`
→ 97 tests, OK (2 skipped).

## Gate

Issue #1 gate: *a real PIT run completes on an unsandboxed machine and
its mutations.xml is parsed by `pit_report_parse` and classified by
`flaky_predict` at K>=2, with numbers recorded in `dogfood/`* —

**Verdict: `pass`** — PIT completed twice (K=2), both real reports are
committed here, parser + classifier counts are recorded above, and the
README verdict is updated from this evidence. `pit_run` the tool still
returns `executed: false` by design (it is a pure plan builder); the
execution it plans is now recorded here as real.
