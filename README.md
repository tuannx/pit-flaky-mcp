# pit-flaky-mcp

**Zero-dependency MCP server on top of [PIT (pitest)](https://pitest.org/) and `pytest` for deterministic flaky-test prediction.**

Replace single-run mutation verdicts with **K repeated runs** classified by pure rules — no LLM judge in the loop, no external Python dependencies, byte-identical output for identical inputs.

> Based on Shi, Bell & Marinov (ISSTA 2019): flaky tests cause ~4 points of mutation-score variance and ~9% unknown mutant–test pairs; strategic re-runs cut unknown/flaky mutants by 79.4%.

| Verdict | Meaning | CI Gate Action |
|---|---|---|
| `pass` | All covered pairs stable (`KILLED_CONFIRMED` / `SURVIVED_CONFIRMED`) or `UNKNOWN` | Safe to proceed |
| `warn` | One or more `FLAKY_SUSPECT` pairs (status or coverage changed across K runs) | Flag for review |
| `block` | One or more `BASELINE_FLAKY` pairs (control run failed) | Stop — untrustworthy mutation verdict |

---

## Agentic Quickstart (60 seconds)

### 1. Clone & verify

```bash
git clone https://github.com/tuannx/pit-flaky-mcp.git
cd pit-flaky-mcp
python3 -m unittest discover -s tests -v   # stdlib only, no pip install needed
```

### 2. Wire into your MCP client

Standard stdio MCP configuration (works with Claude Desktop, Cursor, Antigravity, Codex, and any MCP client):

```json
{
  "mcpServers": {
    "pit-flaky": {
      "command": "python3",
      "args": ["/ABS/PATH/TO/pit-flaky-mcp/src/server.py"]
    }
  }
}
```

### 3. Smoke-check over stdio

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"smoke","version":"0.1"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  | python3 src/server.py
```

---

## MCP Tool Surface (`v0.6.0`)

Every tool returns deterministic JSON. `pit_run` is explicitly **plan-only** (`executed: false`) — it never claims a shell run happened.

| Tool | Pure / Exec | Required Args | What it gives an agent |
|---|---|---|---|
| `pit_run` | Pure (plan) | `repo_path`, `build` (`maven`\|`gradle`), `target_classes` | Control command + K identical PIT commands, parallel isolation strategy, timeout, and Maven/Gradle preconditions (`executed: false`) |
| `pit_report_parse` | Pure | `xml` | Structured mutation records (incl. `method_description`, `index`, `block` from both nested `<indexes><index>` and flat `<index>` forms) + `counts_by_status` |
| `flaky_predict` | Pure | `pairs` | Labels every pair `KILLED_CONFIRMED` / `SURVIVED_CONFIRMED` / `FLAKY_SUSPECT` / `UNKNOWN` (`DESIGN.md` R1–R9) + `pipeline_verdict` (`pass`\|`warn`\|`block`) |
| `mutant_stability_check` | Pure | `mutant_id`, `runs` | Per-mutant `stability_score` (modal-outcome frequency / K), deterministic tie-break, and label/reason |
| `pytest_flaky_hunt` | Exec (K×) | `target` | Runs `target` K times in parallel in isolated dirs, parses JUnit XML, classifies every test `STABLE_PASS` / `STABLE_FAIL` / `FLAKY` / `UNKNOWN` (`DESIGN.md` T1–T9) |
| `fork_scan` | Pure | `forks` | Ranks repositories by PIT eligibility (JVM + Maven/Gradle, test-path count, name) |

---

## Copy-Paste Agent Workflows

### Workflow A — Java / Kotlin (PIT mutation axis)

1. **Plan:** call `pit_run` with `{ "repo_path": "/repo", "build": "maven", "target_classes": ["com.example.Foo"], "target_tests": ["com.example.FooTest"], "runs": 3 }`.
2. **Execute** the returned `control_command` once and `pit_command` K times into isolated per-run dirs (e.g. `run1/mutations.xml`, `run2/mutations.xml`, …).
3. **Parse** each `mutations.xml` via `pit_report_parse`.
4. **Pair & classify:** build pairs with `core.pair_outcomes_from_reports(reports)` (keys on `class+method+line+mutator+index+block` so Java/Kotlin same-line mutations never collide) and pass to `flaky_predict`.
5. **Act on `pipeline_verdict`:**
   - `block` → fix baseline flakiness before trusting any mutation score.
   - `warn` → inspect `FLAKY_SUSPECT` items (status instability / coverage nondeterminism).
   - `pass` → report confirmed kills, survivors, and `killingTest` drift between runs.

### Workflow B — Python / any JUnit XML runner (1-call flaky hunt)

```json
{
  "name": "pytest_flaky_hunt",
  "arguments": {
    "target": "tests/",
    "runs": 3,
    "python": "/path/to/venv/bin/python",
    "max_workers": 3,
    "timeout_seconds": 600
  }
}
```

`pytest` is a **target-runtime tool**, not a server dependency. Any other runner that writes JUnit XML plugs into the same deterministic classifier via `command_template` (with `{target}` and `{xml}` placeholders).

---

## Real-World JVM Gotchas (Verified)

Three issues surfaced when running real PIT 1.17.4 against external Java/Kotlin repos — already handled or surfaced in `pit_run` preconditions:

| Symptom | Cause | Fix |
|---|---|---|
| `mutant_id` collisions (missing pairs on Java & Kotlin) | PIT 1.17.4 emits nested `<indexes><index>N</index></indexes>` and `<blocks><block>N</block></blocks>`; Kotlin emits multiple mutations per line | **Fixed in `src/core.py`:** parses nested & flat tags + appends `@index:block` to `mutant_id` (0/220 collisions across real dogfood reports) |
| `ClassNotFoundException: ${surefireArgLine}` | Maven Surefire `argLine` holds an unresolved JaCoCo/placeholder property (`HikariCP`) | Pass `-DsurefireArgLine='-Xmx256m'` |
| `OutputDirectoryCreator not available` | Unaligned `junit-platform-engine` / `launcher` (`embabel-agent-ai`, Kotlin + JUnit 5) | Use `pitest-junit5-plugin >= 1.2.3` |
| License-header plugin fails in multi-module repos | Running Maven from a submodule cwd (`quickperf/core/`) | Run from repo root with `-pl <module>` |

---

## Language Support

| Layer | Languages | How |
|---|---|---|
| **Mutation + K-run flaky** | **Java**, **Kotlin** (Maven/Gradle; Scala/Groovy possible via JVM bytecode) | PIT (`pitest`) producing `mutations.xml` |
| **K-run flaky (no mutation)** | **Python** + any language/runner with JUnit XML output | `pytest_flaky_hunt` (or custom `command_template`) |

*Not supported directly by PIT:* Python/JS/TS/Rust/Go/C++ mutation (use ecosystem-native mutators such as `mutmut`, `Stryker`, or `cargo-mutants`).

---

## Verified Evidence (Dogfood)

### Real JVM K=2 Dogfood (2026-12-28, macOS, unsandboxed)

Full XML reports in [`dogfood/real-jvm-k2/`](dogfood/real-jvm-k2/) and summary in [`dogfood/real-jvm-k2-summary.json`](dogfood/real-jvm-k2-summary.json), guarded by [`tests/test_real_pit.py`](tests/test_real_pit.py):

| Project | Stack | Scope | Control | Mutations / Pairs | Result |
|---|---|---|---|---|---|
| `quickperf` | Java / Maven (JDK 17) | `ExecutionTimeFormatter` | 30/30 | 58 / 58 (0 collisions) | 49 `KILLED_CONFIRMED`, 9 `SURVIVED_CONFIRMED` (4 `killingTest` diffs) |
| `HikariCP` | Java / Maven (JDK 17) | `FastList`, `UtilityElf` | 13/13 | 74 / 74 (0 collisions) | 31 `KILLED_CONFIRMED`, 12 `SURVIVED_CONFIRMED`, 31 `UNKNOWN` (8 diffs) |
| `embabel-agent-ai` | Kotlin / Maven (JDK 21) | `ThinkingDetector`, `JsonResponseText*` | 34/34 | 88 / 88 (0 collisions) | 65 `KILLED_CONFIRMED`, 23 `SURVIVED_CONFIRMED` (byte-identical) |

### GitHub Actions Real PIT K=2 (2026-12-15, `v0.6`)

[`.github/workflows/pit-real-run.yml`](.github/workflows/pit-real-run.yml) (Temurin JDK 17, PIT 1.17.4) ran `quickperf` end-to-end: control **40/40**, PIT **136 mutations, 98 killed (72%)** × 2 runs — evidence in [`dogfood/real-pit-quickperf.md`](dogfood/real-pit-quickperf.md) and [`dogfood/real-pit/`](dogfood/real-pit/).

### Parallel & Python Axis Dogfood

- **Parallel executor (`v0.4`):** K=5 on this repo's 70-test suite — sequential **27.735 s** → parallel **13.848 s** (**2.003×**), byte-identical classification (`dogfood/parallel-dogfood-k5.json`).
- **pytest axis (`v0.5`):** K=3 on this repo's 95-test suite — **95/95 `STABLE_PASS`**, sequential **75.713 s** → parallel **17.464 s** (**4.335×**), plus seeded flaky fixture verified in both modes (`dogfood/pytest-hunt-k3.json`).
- **Determinism:** pinned fixture pipeline SHA-256 `5fbe8fd64c774c764fdc253eaa7275212de434850a7aab60128ee692f32937b7` (verified in-process and across subprocesses with different hash seeds).

---

## Architecture & Design Principles

`pit-flaky-mcp` is the **mutation axis** of a three-axis latent-test-bug finder:
**iDFlakies** (order axis) × **Fray** (concurrency axis) × **pit-flaky-mcp** (mutation axis).

For CI/PR visualization, keep the critical path **deterministic first**:
1. **Deterministic rules** (default): exact `label`, `rule_id`, `mutant_id` (`@index:block`), `killingTest` drift, and `pass`/`warn`/`block` gate.
2. **Embedded decision model** (optional next layer): pinned local scoring over historical repo features with auditable reasons.
3. **LLM narrative** (opt-in only): natural-language risk summary and suggested unit test snippets on top of verified facts.

---

## Repository Map

| Path | What |
|---|---|
| [`src/core.py`](src/core.py) | All tool logic as pure deterministic functions + parallel executor (stdlib only) |
| [`src/server.py`](src/server.py) | Hand-rolled MCP stdio JSON-RPC server (`v0.6.0`) |
| [`DESIGN.md`](DESIGN.md) | Tool specs, deterministic rules `R1–R9` and `T1–T9`, three-axis composition |
| [`FORK-AUDIT.md`](FORK-AUDIT.md) | Live-API audit of 31 `tuannx` forks: 15 PIT-eligible, 16 not |
| [`tests/`](tests/) | Unit, determinism hash, edge-case, parallel, MCP smoke, pytest-axis, and real-PIT regression tests (`102 tests`) |
| [`scripts/`](scripts/) | `self_dogfood.py` and `pytest_hunt_dogfood.py` |
| [`fixtures/`](fixtures/) | Synthetic PIT XML, fake JUnit runner, and seeded flaky pytest suite |
| [`dogfood/`](dogfood/) | Recorded K=2/K=3/K=5 evidence across Java, Kotlin, and Python |
| [`UPSTREAM-CONTRIBUTION-DRAFT.md`](UPSTREAM-CONTRIBUTION-DRAFT.md) | Unpublished draft proposal for pitest (do not post without approval) |

<details>
<summary><strong>Version History (v0.1 → v0.6.0)</strong></summary>

- **v0.1** — Scaffold: `pit_report_parse`, `flaky_predict` (R1–R9), `fork_scan`, `FORK-AUDIT.md`, `DESIGN.md` (14 tests).
- **v0.2** — `pit_run` plan builder, `mutant_stability_check`, fork ranking + `load_fork_audit`, hardened parser, synthetic e2e scenario (28 tests).
- **v0.3** — Cross-process hash-pinned determinism, edge cases, MCP stdio smoke test, CI workflow, self-dogfood K=5 (59 tests).
- **v0.4** — Parallel job executor (`run_parallel_jobs`) with canonical merge order, failure isolation, and `pit_run` parallel strategy (70 tests, 2.003× speedup).
- **v0.5** — Python axis: `pytest_flaky_hunt` (JUnit XML parser, T1–T9 classifier), real-pytest dogfood K=3 (95 tests, 4.335× speedup).
- **v0.6.0** — Real PIT 1.17.4 K=2 evidence on GitHub Actions (`quickperf`) and macOS (`quickperf`, `HikariCP`, Kotlin `embabel-agent-ai`), nested `<indexes><index>` / `<blocks><block>` parsing with `@index:block` key (0/220 collisions), Maven Surefire/JUnit 5 preconditions, Agentic DX README (102 tests).

</details>

## Overall Verdict

**`pass`** — real PIT execution is verified on both **Java** and **Kotlin** (0 `mutant_id` collisions across 220 real mutations), the parallel executor and Python axis are verified with measured speedups, and all 102 unit/integration tests pass with zero external server dependencies. Historical `warn`-era sandbox notes remain in [`dogfood/quickperf-pit-attempt.md`](dogfood/quickperf-pit-attempt.md).
