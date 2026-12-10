# Fork Applicability Audit — PIT (pitest) eligibility across tuannx forks

- Date: 2026-12-10 (live GitHub API, `gh api user/repos?affiliation=owner` paginated + per-repo metadata, root file listing, recursive git tree — no clones)
- Total forks owned by `tuannx`: **31**
- PIT rule: PIT (pitest) mutates JVM bytecode and runs JUnit/TestNG tests via Maven/Gradle.
  A fork is **PIT-eligible** only if it is a JVM project (Java/Kotlin) with a Maven or Gradle build.
- Test presence = count of paths matching test patterns in the recursive git tree (`/src/test/`, `*Test.java` etc.). "0 by pattern" does not prove no tests — nonstandard layouts are noted.

## PIT-eligible (15)

| Fork | Upstream | Lang (API) | Build | Test paths found | Fit note |
|---|---|---|---|---|---|
| tuannx/servicetalk | apple/servicetalk | Java | Gradle | 1,310 | Top fit: Tony's own concurrency/flaky work lives here (PublisherBuffer, #1672, #1915); Gradle PIT plugin exists; medium size (35 MB) |
| tuannx/quickperf | quick-perf/quickperf | Java | Maven | 472 | Top fit: small (1.8 MB), Maven-native PIT plugin, Tony already found thread-safety bugs here; ideal pilot |
| tuannx/iDFlakies | UT-SE-Research/iDFlakies | (Java) | Maven | 15 | Top fit strategically: the order-axis tool itself; tiny (1.2 MB); PIT runs on it close the detect→verify loop |
| tuannx/aws-advanced-jdbc-wrapper | aws/aws-advanced-jdbc-wrapper | Java | Gradle | 402 | Active (pushed 2026-12-10), medium size, JDBC/concurrency surface |
| tuannx/embabel-agent | embabel/embabel-agent | Kotlin | Maven | 1,905 | Kotlin/JVM — PIT works on Kotlin bytecode; agent framework, Tony has Fray harness history here |
| tuannx/adk-java | google/adk-java | (Java) | Maven | 429 | Agent Development Kit (Java); Maven; moderate size |
| tuannx/lettuce | redis/lettuce | (Java) | Maven | 926 | Redis client; many tests are integration (Redis needed) — PIT scope must be unit tests only |
| tuannx/floci | floci-io/floci | Java | Maven | 820 | AWS-emulator; pushed 2026-12-08 |
| tuannx/fray | cmu-pasta/fray | (Kotlin) | Gradle | 107 | JVM/Kotlin — eligible in principle; caveat: Fray is itself a concurrency-testing tool with JVM instrumentation, PIT interaction needs care (see DESIGN.md axis model) |
| tuannx/dataverse | IQSS/dataverse | Java | Maven | 784 | Large (163 MB) multi-module; PIT must be scoped per-module or runtime explodes |
| tuannx/maven | apache/maven | Java | Maven | 15,569 | Maven itself; huge test surface — scope to one module |
| tuannx/CoreNLP | stanfordnlp/CoreNLP | Java | Gradle + Maven (+Ant build.xml) | 0 by `src/test` pattern; 539 paths contain "test", tests live under `itest/` and nonstandard layout | Eligible but test wiring is legacy — PIT needs the test classpath mapped manually |
| tuannx/Payara | payara/Payara | Java | Maven | 2,242 | Application server, 199 MB — PIT only on selected modules |
| tuannx/ghidra | NationalSecurityAgency/ghidra | (Java) | Gradle | 1,972 | Java/Gradle but custom build, 417 MB — eligible in principle, `warn`: high setup cost |
| tuannx/TornadoVM | beehive-lab/TornadoVM | (Java) | Maven | 269 | JVM/Heterogeneous — eligible; many tests need GPU/OpenCL hardware, scope to CPU-safe unit tests |

## Not PIT-eligible (16) — one-line reasons

| Fork | Reason |
|---|---|
| tuannx/arcade-agent | Python — PIT is JVM-only |
| tuannx/arcade-analyze-skill | Skill/docs repo, no JVM build |
| tuannx/arcade-guard-demo | Demo repo, no JVM build |
| tuannx/arcade-solitaire | TypeScript — not JVM |
| tuannx/cloudnative-pg | Go — not JVM |
| tuannx/dappuniversity | JS/Solidity course templates — not JVM |
| tuannx/neon | Rust — not JVM |
| tuannx/paradedb | Rust — not JVM |
| tuannx/patroni | Python — not JVM |
| tuannx/pglite | TypeScript/WASM — not JVM |
| tuannx/pgrx | Rust — not JVM |
| tuannx/plrust | Rust — not JVM |
| tuannx/postgres | C — not JVM |
| tuannx/risingwave | Rust — not JVM (its 91 "test paths" are Rust tests) |
| tuannx/rul | Rust (Cargo.toml at root) — not JVM |
| tuannx/underthesea | Python — not JVM |

## Named in the brief but NOT found

- **tuannx/assertj** (and tuannx/assertj-core): GitHub API returns **404** — no such fork exists under tuannx as of 2026-12-10. Not counted, not invented.

## Counts

- Total forks: **31** · PIT-eligible: **15** · Not eligible: **16**
- Top 5 eligible by fit: **quickperf** (pilot: small, Maven, known bugs), **servicetalk** (Tony's flaky history), **iDFlakies** (closes the research loop), **aws-advanced-jdbc-wrapper** (active, medium), **embabel-agent** (Kotlin agent stack, existing harness work).

## Caveats (evidence discipline)

- Language is GitHub's primary-language field; several JVM forks report `None` (mixed repos) — eligibility there rests on the root build file + test-path evidence, both recorded above.
- Test-path counts are pattern-based and rough (e.g. maven's 15,569 includes integration-test trees). They indicate presence/scale, not runnable-unit-test counts.
- No repo was cloned; build *runnability* (JDK version, plugin compatibility) is unverified — that is the pilot phase's job, starting with quickperf.
