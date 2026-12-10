# DRAFT — DO NOT PUBLISH (awaiting Tony's approval)

**Proposed venue:** feature proposal / issue on the pitest project (GitHub),
in the style of a research-backed RFC. Prepared 2026-12-10.
Nothing in this file has been posted anywhere.

---

## Title

**Proposal: an optional flaky-aware confirmation mode for PIT (strategic re-running of unstable mutant–test pairs)**

## Problem

PIT's verdicts rest on two assumptions that flaky tests break:

1. **A single green baseline run proves the suite is deterministic.** PIT runs the
   test suite once (coverage/green check) and then attributes every later outcome
   to the mutant. If a test is flaky, outcomes caused by the test itself are
   misattributed to mutants.
2. **A kill observed once is a confirmed kill.** A mutant killed in one run may
   survive in the next when the killing test is order-dependent, timing-sensitive,
   or otherwise non-deterministic — and a timeout may be recorded in ways that
   overstate kill evidence.

This is measured, not hypothetical. Shi, Bell & Marinov (ISSTA 2019, *Mitigating
the Effects of Flaky Tests on Mutation Testing*) found, on real projects with
known flaky tests:

- mutation scores varied by **~4 percentage points** between repeated runs of
  the same configuration;
- **~9% of mutant–test pairs had unknown status** — the same pair was killed in
  some runs and not in others, so no single-run verdict is defensible;
- flaky tests both inflate and deflate scores: they can kill mutants the suite
  does not reliably kill, and mask kills the suite does reliably make.

## Proposal

Add an **opt-in** mode (working name: `--flakyAware` / `flakyConfirmationRuns=K`)
that leaves PIT's default behaviour untouched and, when enabled:

1. **Control runs.** Before mutating, run the target tests `K` times with no
   mutation. A test that fails any control run is marked *baseline-flaky*; its
   mutant verdicts are reported as `UNKNOWN (baseline flaky)` instead of being
   silently trusted.
2. **Confirmation re-runs.** After the normal run, re-run only the pairs whose
   status is *decision-relevant and unstable*: any pair that was killed,
   timed out, or uncovered in a way inconsistent with its coverage. A pair's
   final status is:
   - `KILLED` only if killed in **all** confirmation runs;
   - `SURVIVED` only if survived in **all** confirmation runs;
   - otherwise reported as a new explicit status, e.g. `FLAKY_SUSPECT`,
     with the per-run outcomes attached to the report.
3. **Timeouts never confirm a kill.** A pair with any timeout outcome is at best
   `UNKNOWN (timeout)` unless all non-timeout confirmation runs agree *and* the
   timeout is reproduced as a property of the mutant (e.g. a documented
   `--timeoutIsKill` opt-in keeps today's behaviour for users who want it).
4. **Report support.** XML/HTML reports gain the per-pair run history and the
   new statuses, so downstream tools can compute a *confirmed* mutation score
   (confirmed kills / all mutants) alongside the classic score.

Shi et al. prototyped exactly this strategy as a PIT modification (strategic
re-running rather than re-running everything) and reduced unknown/flaky mutants
by **79.4%** — the proposal is to upstream that strategy as a supported,
configurable feature instead of a research fork.

## Cost / compatibility

- Opt-in only; default runs are byte-for-byte unchanged.
- Extra cost is bounded: control runs are the plain suite (no mutants), and
  confirmation re-runs touch only unstable/decision-relevant pairs, not the
  whole mutant set.
- The main design questions for maintainers: naming of the new statuses,
  whether confirmation applies per-mutant or per-mutant–test pair, and the
  interaction with incremental analysis / history files.

## Evidence anchors

- Shi, Bell & Marinov, ISSTA 2019 — variance ~4 points; ~9% unknown pairs;
  79.4% reduction in unknown/flaky mutants from strategic re-running.
  https://jonbell.net/publications/flakymutants
- Independent local implementation of the classification half of this proposal
  (deterministic rules over repeated-run data, with tests) exists and can be
  shared as a reference for the reporting/verdict semantics. *(Link intentionally
  left blank in this draft — Tony decides what, if anything, to reference.)*

## Alternatives considered

- **Do nothing / document only:** leaves every PIT user to rediscover that a
  single-run score on a flaky suite is not a stable number.
- **External wrapper only:** works (and is how the reference implementation
  operates), but cannot fix in-report semantics — the misleading status is
  baked into PIT's own output before any wrapper sees it.

---

*End of draft. Publication (issue, discussion, or PR) requires Tony's explicit
approval; this file is local-only.*
