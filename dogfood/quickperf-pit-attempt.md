# Dogfood evidence — real PIT pilot attempt on tuannx/quickperf (2026-12-10)

## Target

- Repo: clone of `tuannx/quickperf` (default branch), module `core`
  (`org.quickperf:quick-perf-core:1.1.1-SNAPSHOT`), package
  `org.quickperf.time.*` (classes + tests).
- Toolchain: Temurin JDK 17.0.21.1+2, Maven 3.9.9, PIT **1.17.4**
  (`org.pitest:pitest-maven:1.17.4:mutationCoverage`, XML output,
  `timestampedReports=false`).
- Clone-local changes only (never pushed to quickperf): disabled the
  clone's `.mvn/extensions.xml` (it references a SNAPSHOT build extension
  that is not resolvable) and built the `core` module standalone.

## Environment constraint (affects all Maven work in this VM)

Java TLS to Maven Central is blocked by the egress middlebox
(`Unsupported or unrecognized SSL message` / `ClientProtocolException`
from Maven's HTTP transport), while curl/OpenSSL works. All artifacts
were therefore seeded into `~/.m2/repository` via curl (recursive POM
walker + offline-mode seed loop) and Maven was run with `-o` (offline).
This is a transport workaround only; it does not change any result.

## Control run — REAL, green

```
mvn -o test -Dtest='FormatExecutionTimeTest,FormatExecutionTimeAndAppendNsTest,ExecutionTimeComparisonTest,MaxExecutionTimeVerifierTest'
[INFO] Tests run: 32, Failures: 0, Errors: 0, Skipped: 0 - in org.quickperf.time.FormatExecutionTimeTest
[INFO] Tests run: 4,  Failures: 0, Errors: 0, Skipped: 0 - in org.quickperf.time.FormatExecutionTimeAndAppendNsTest
[INFO] Tests run: 1,  Failures: 0, Errors: 0, Skipped: 0 - in org.quickperf.time.MaxExecutionTimeVerifierTest
[INFO] Tests run: 40, Failures: 0, Errors: 0, Skipped: 0
[INFO] BUILD SUCCESS
```
(ExecutionTimeComparisonTest accounts for the remaining 3 tests.)
The baseline suite PIT would mutate against is green: **40/40**.

## PIT execution — BLOCKED in this VM (3 attempts, same failure)

Attempts: (1) target `org.quickperf.time.*`, threads=2; (2) single class
`org.quickperf.time.ExecutionTimeFormatter`, threads=1; (3) same as (2)
with `-Dverbose=true`. All three end identically:

```
PIT >> INFO : Created 8 mutation test units in pre scan        (run 1)
PIT >> SEVERE : Coverage generator Minion exited abnormally due to MINION_DIED
[ERROR] Failed to execute goal org.pitest:pitest-maven:1.17.4:mutationCoverage:
        Coverage generation minion exited abnormally! (MINION_DIED)
```

Minion-side stack (run 1 log):
```
org.pitest.util.PitError: null
  at org.pitest.util.Unchecked.translateCheckedException(Unchecked.java:20)
  at org.pitest.util.SafeDataInputStream.readBytes(SafeDataInputStream.java:53)
  at org.pitest.coverage.execute.CoverageMinion.main(CoverageMinion.java:70)
Caused by: java.io.EOFException
  at java.base/java.io.DataInputStream.readFully(DataInputStream.java:203)
```

Reading: PIT's parent process completes its pre-scan (mutation units are
created, ReportOptions resolve the full classpath correctly in verbose
mode), spawns the coverage minion, and the parent↔minion data channel
closes before the first coverage message is delivered (EOF on first
read). The failure is scale-independent (whole package vs single class)
and configuration-independent (threads, verbose). A raw Python
loopback-TCP round-trip in the same VM succeeds, so plain loopback is
not globally blocked; the break is specific to the PIT minion channel
in this sandbox. No `mutations.xml` was produced, so **no PIT result is
claimed** and `pit_run`'s `executed` stays `false` for real runs.

## Verdict for this leg

`block` — environment, not code: everything up to PIT's own execution
(control build, test run, plugin resolution, pre-scan) is proven with
real output; PIT's coverage minion cannot talk to its parent in this
VM. Next step: rerun the identical command on a machine without the
sandbox's process-channel interference (e.g. Tony's Mac) — the command
is the one in run (2) above.

## Resolution on macOS (2026-12-28)

Resolved on an unsandboxed Mac (Corretto JDK 17.0.17, Maven 3.9.9, PIT 1.17.4):
- Control run: **30/30 passed** (`BUILD SUCCESS`).
- PIT run 1 & run 2: **58 mutations, 49 killed (84%), 57/57 line coverage (100%)**, ~1s each.
- Evidence saved in `dogfood/real-jvm-k2/quickperf/run{1,2}-mutations.xml` (42,504 B and 42,598 B; 4 mutations changed `killingTest` between identical runs, status remained identical).
- Alongside `quickperf`, real PIT K=2 runs were also completed on `HikariCP` (Java/Maven, 74 mutations) and `embabel-agent-ai` (Kotlin/Maven, 88 mutations); see `dogfood/real-jvm-k2-summary.json`.
