"""pit-flaky-mcp core: pure deterministic functions. Stdlib only.

Implements the model in DESIGN.md:
- parse_pit_report(xml_text) -> PIT XML report parser
- classify_pair(pair) / flaky_predict(pairs) -> repeated-run classifier
- fork_scan(forks) -> PIT-eligibility scan (data shape of FORK-AUDIT.md)
No I/O, no randomness, no LLM: same input -> same output.
(The parallel executor at the bottom is the one I/O section: it runs
independent subprocess jobs concurrently, but merges their results in a
fixed canonical order, so its output is a deterministic function of the
jobs' outcomes — never of their completion order.)
"""
import concurrent.futures
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter

KILLED = "KILLED"
SURVIVED = "SURVIVED"
TIMED_OUT = "TIMED_OUT"
NO_COVERAGE = "NO_COVERAGE"
ERROR = "ERROR"


# ---------------- PIT XML report parser ----------------

def parse_pit_report(xml_text):
    """Parse a PIT (pitest) XML report string.

    Returns {"mutations": [ {...} ], "counts_by_status": {status: n}}.
    Raises ValueError on malformed XML.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise ValueError(f"malformed PIT XML: {e}") from e
    if root.tag not in ("mutations", "mutation"):
        # PIT always roots at <mutations>; anything else is not a PIT report.
        raise ValueError(f"not a PIT report: root element is <{root.tag}>, expected <mutations>")
    mutations = []
    for m in root.iter("mutation"):
        def text(tag):
            el = m.find(tag)
            return el.text.strip() if el is not None and el.text else ""
        try:
            line = int(text("lineNumber"))
        except ValueError:
            line = None
        try:
            n_tests = int(m.get("numberOfTestsRun", ""))
        except ValueError:
            n_tests = None
        def first_int(path, fallback):
            el = m.find(path)
            if el is None:
                el = m.find(fallback)
            if el is None or not el.text:
                return None
            try:
                return int(el.text.strip())
            except ValueError:
                return None
        index = first_int("indexes/index", "index")
        block = first_int("blocks/block", "block")
        mutations.append({
            "mutated_class": text("mutatedClass"),
            "mutated_method": text("mutatedMethod"),
            "method_description": text("methodDescription"),
            "source_file": text("sourceFile"),
            "line": line,
            "mutator": text("mutator"),
            "index": index,
            "block": block,
            "status": m.get("status", ""),
            "detected": m.get("detected", "") == "true",
            "killing_test": text("killingTest"),
            "number_of_tests_run": n_tests,
            "description": text("description"),
        })
    return {
        "mutations": mutations,
        "counts_by_status": dict(Counter(m["status"] for m in mutations)),
    }


def pair_outcomes_from_reports(reports):
    """Build classifier input pairs from K parsed PIT reports (list of dicts
    from parse_pit_report). A mutant is keyed by
    class+method+line+mutator+index+block (index/block prevent collisions when
    Java or Kotlin bytecode emits multiple mutations on the same source line);
    its outcome in a run is the status PIT recorded in that run's report.
    Mutants absent from a run's report count as NO_COVERAGE for that run."""
    keys = []
    seen = set()
    per_run = []
    for rep in reports:
        by_key = {}
        for m in rep["mutations"]:
            key = (m["mutated_class"], m["mutated_method"], m["line"], m["mutator"],
                   m.get("index"), m.get("block"))
            by_key[key] = m["status"]
            if key not in seen:
                seen.add(key)
                keys.append(key)
        per_run.append(by_key)
    pairs = []
    for key in keys:
        runs = [run.get(key, NO_COVERAGE) for run in per_run]
        mid = f"{key[0]}#{key[1]}:{key[2]} [{key[3]}]"
        if key[4] is not None or key[5] is not None:
            mid += f" @{key[4]}:{key[5]}"
        pairs.append({
            "mutant_id": mid,
            "test": "",  # killing test varies per run; pair identity is the mutant
            "runs": runs,
            "control_runs": [],
        })
    return pairs


# ---------------- Flaky-prediction classifier ----------------

def classify_pair(pair):
    """Classify one mutant-test pair. Rules R1..R9 from DESIGN.md, in order.

    pair: {"mutant_id": str, "test": str,
           "runs": [KILLED|SURVIVED|TIMED_OUT|NO_COVERAGE|ERROR, ...],
           "control_runs": [PASS|FAIL, ...]}
    Returns {"mutant_id", "test", "label", "reason", "evidence"}.
    """
    runs = list(pair.get("runs", []))
    control = list(pair.get("control_runs", []))
    counts = Counter(runs)
    evidence = {
        "k": len(runs),
        "kills": counts.get(KILLED, 0),
        "survives": counts.get(SURVIVED, 0),
        "timeouts": counts.get(TIMED_OUT, 0),
        "no_coverage": counts.get(NO_COVERAGE, 0),
        "errors": counts.get(ERROR, 0),
        "control_runs": len(control),
        "control_fails": sum(1 for c in control if c == "FAIL"),
    }

    def verdict(label, reason):
        return {"mutant_id": pair.get("mutant_id", ""), "test": pair.get("test", ""),
                "label": label, "reason": reason, "evidence": evidence}

    # R1: not enough repetitions to say anything deterministic.
    if len(runs) < 2:
        return verdict("UNKNOWN", "INSUFFICIENT_RUNS")
    # R2: baseline is flaky -> no mutant verdict for this test is trustworthy.
    if evidence["control_fails"] > 0:
        return verdict("UNKNOWN", "BASELINE_FLAKY")
    # R3: killed in some runs, survived in others -> unstable pair.
    if evidence["kills"] > 0 and evidence["survives"] > 0:
        return verdict("FLAKY_SUSPECT", "STATUS_INSTABILITY")
    # R4: covered in some runs, not covered in others.
    covered = evidence["kills"] + evidence["survives"] + evidence["timeouts"]
    if evidence["no_coverage"] > 0 and covered > 0:
        return verdict("FLAKY_SUSPECT", "COVERAGE_NONDETERMINISM")
    # R5: never covered in any run.
    if evidence["no_coverage"] == len(runs):
        return verdict("UNKNOWN", "NEVER_COVERED")
    # R6: a timeout is never evidence of a kill.
    if evidence["timeouts"] > 0:
        return verdict("UNKNOWN", "TIMEOUT_UNCONFIRMED")
    # R7/R8: perfectly stable outcomes.
    if evidence["kills"] == len(runs):
        return verdict("KILLED_CONFIRMED", "STABLE_KILL")
    if evidence["survives"] == len(runs):
        return verdict("SURVIVED_CONFIRMED", "STABLE_SURVIVAL")
    # R9: anything else (e.g. only ERRORs, or ERROR mixed with one status).
    return verdict("UNKNOWN", "UNCLASSIFIED_PATTERN")


def flaky_predict(pairs):
    """Classify many pairs; returns {"results": [...], "counts_by_label": {...},
    "pipeline_verdict": pass|warn|block} per the doctrine mapping in DESIGN.md:
    any BASELINE_FLAKY -> block; else any FLAKY_SUSPECT -> warn; else pass."""
    results = [classify_pair(p) for p in pairs]
    counts = dict(Counter(r["label"] for r in results))
    if any(r["reason"] == "BASELINE_FLAKY" for r in results):
        pipeline = "block"
    elif counts.get("FLAKY_SUSPECT", 0) > 0:
        pipeline = "warn"
    else:
        pipeline = "pass"
    return {"results": results, "counts_by_label": counts,
            "pipeline_verdict": pipeline}


# ---------------- pit_run: deterministic run-plan builder ----------------

def build_pit_command(build, target_classes, target_tests=None, output_dir="target/pit-reports",
                      mutators=None, threads=1):
    """Build the pitest command line for one run. Pure function; executes nothing.

    Maven:  mvn test-compile org.pitest:pitest-maven:mutationCoverage ...
    Gradle: gradle pitest (requires the info.solidsoft.pitest plugin in the
            target build; the plan records that precondition honestly).
    """
    classes = ",".join(target_classes)
    if build == "maven":
        cmd = ["mvn", "test-compile", "org.pitest:pitest-maven:mutationCoverage",
               f"-DtargetClasses={classes}", f"-DoutputFormats=XML",
               f"-Dthreads={threads}", f"-DtimestampedReports=false"]
        if target_tests:
            cmd.append(f"-DtargetTests={','.join(target_tests)}")
        if mutators:
            cmd.append(f"-Dmutators={','.join(mutators)}")
        return cmd
    if build == "gradle":
        cmd = ["./gradlew", "pitest", f"-Ppitest.targetClasses={classes}"]
        if target_tests:
            cmd.append(f"-Ppitest.targetTests={','.join(target_tests)}")
        if mutators:
            cmd.append(f"-Ppitest.mutators={','.join(mutators)}")
        return cmd
    raise ValueError(f"unsupported build: {build!r} (expected 'maven' or 'gradle')")


def pit_run_plan(repo_path, build, target_classes, target_tests=None, runs=3,
                 timeout_seconds=1800, mutators=None):
    """Build the full deterministic run plan for pit_run: one control plan
    (no mutation, plain test run) per repetition plus K identical PIT runs.

    Returns a plan dict. `executed` is always False here — the builder is a
    pure function and claims no run. Executing the plan is a shell step the
    caller performs and records separately (see dogfood/).
    """
    if runs < 2:
        raise ValueError("runs (K) must be >= 2 for any deterministic verdict")
    if build not in ("maven", "gradle"):
        raise ValueError(f"unsupported build: {build!r}")
    if build == "maven":
        control_cmd = ["mvn", "test"]
        if target_tests:
            control_cmd.append(f"-Dtest={','.join(target_tests)}")
    else:
        control_cmd = ["./gradlew", "test"]
        for t in target_tests or []:
            control_cmd += ["--tests", t]
    pit_cmd = build_pit_command(build, target_classes, target_tests,
                                mutators=mutators)
    return {
        "repo_path": repo_path,
        "build": build,
        "k": runs,
        "timeout_seconds": timeout_seconds,
        "parallel": {
            "strategy": "parallel execution, deterministic reduction: the K "
                        "runs are independent, so they may execute "
                        "concurrently, but their reports are merged in "
                        "canonical order (sorted by run index), never in "
                        "completion order",
            "recommended_workers": min(runs, os.cpu_count() or 1),
            "isolation": "per-run report directories: each run writes its "
                         "own output dir, so concurrent runs never share "
                         "a report file",
            "merge": "canonical order (run-01..run-K), independent of "
                     "which run finishes first",
            "failure_isolation": "a run that times out or crashes is "
                                 "recorded as failed for that run only; "
                                 "the other runs complete and classify "
                                 "normally (a missing report enters the "
                                 "classifier as NO_COVERAGE for that run)",
        },
        "control_command": control_cmd,
        "pit_command": pit_cmd,
        "sequence": (["control"] + ["pit"] * runs),
        "preconditions": (
            ["pitest Gradle plugin (info.solidsoft.pitest) must be applied in the target build"]
            if build == "gradle" else
            [
                "JDK + Maven on PATH; pitest-maven plugin resolves from Maven Central",
                "If Surefire argLine references an unresolved placeholder (e.g. ${surefireArgLine}), pass -DsurefireArgLine='-Xmx256m'",
                "For JUnit 5 / Kotlin projects, use pitest-junit5-plugin >= 1.2.3 to align junit-platform-engine/launcher",
            ]),
        "executed": False,
        "execution_note": "plan only — this builder never executes anything; "
                          "execution is a separate step the caller performs and "
                          "records (see dogfood/ for recorded attempts)",
    }


# ---------------- mutant_stability_check ----------------

def mutant_stability_check(mutant_id, runs, control_runs=None, test=""):
    """Per-mutant stability over repeated runs. Deterministic:
    stability_score = (frequency of the modal outcome) / K, in [0, 1];
    1.0 = every run agreed. Label/reason come from classify_pair (R1..R9).
    """
    counts = Counter(runs)
    modal, modal_n = (counts.most_common(1)[0] if counts else ("", 0))
    # Counter.most_common tie-break is insertion order; make it deterministic
    # by re-deriving: among outcomes with max frequency pick the first in the
    # fixed priority order below.
    if counts:
        top = max(counts.values())
        for outcome in (KILLED, SURVIVED, TIMED_OUT, NO_COVERAGE, ERROR):
            if counts.get(outcome, 0) == top:
                modal, modal_n = outcome, top
                break
    pair = {"mutant_id": mutant_id, "test": test, "runs": list(runs),
            "control_runs": control_runs if control_runs is not None else []}
    cls = classify_pair(pair)
    return {
        "mutant_id": mutant_id,
        "k": len(runs),
        "modal_outcome": modal,
        "stability_score": round(modal_n / len(runs), 4) if runs else 0.0,
        "label": cls["label"],
        "reason": cls["reason"],
        "evidence": cls["evidence"],
    }


# ---------------- Fork eligibility scan ----------------

def fork_scan(forks):
    """forks: [{repo, language, build, test_paths}] where build is the
    FORK-AUDIT build string. Eligible iff a Maven/Gradle build is present
    (PIT runs on JVM builds via its Maven/Gradle plugins)."""
    out = []
    for f in forks:
        build = (f.get("build") or "").lower()
        eligible = ("maven" in build) or ("gradle" in build)
        if eligible:
            reason = f"JVM build ({f['build']}) — PIT Maven/Gradle plugin applies"
        else:
            lang = f.get("language") or "no primary language"
            reason = f"not PIT-eligible: {lang}, no Maven/Gradle build (PIT is JVM-only)"
        out.append({"repo": f.get("repo", ""), "eligible": eligible, "reason": reason,
                    "test_paths": f.get("test_paths") or 0})
    # Deterministic ranking: eligible first, then more test paths, then name.
    ranked = sorted(out, key=lambda r: (not r["eligible"], -r["test_paths"], r["repo"]))
    for i, r in enumerate(ranked, 1):
        r["rank"] = i
    return {"results": ranked,
            "eligible_count": sum(1 for r in out if r["eligible"]),
            "total": len(out)}


def load_fork_audit(path):
    """Parse FORK-AUDIT.md's eligible table into fork_scan input records.
    Reads the 'PIT-eligible' table rows: | tuannx/x | upstream | lang | build | n | ... |
    Deterministic text parsing; rows that don't match are skipped."""
    import re
    forks = []
    in_eligible = False
    with open(path) as fh:
        for line in fh:
            if line.startswith("## PIT-eligible"):
                in_eligible = True
                continue
            if in_eligible and line.startswith("## "):
                break
            if in_eligible and line.startswith("| tuannx/"):
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if len(cells) >= 5:
                    n = re.sub(r"[^0-9]", "", cells[4])
                    forks.append({"repo": cells[0], "language": cells[2],
                                  "build": cells[3],
                                  "test_paths": int(n) if n else 0})
    return forks


# ---------------- Parallel job executor (v0.4) ----------------
# Every method in this ecosystem is K independent repeated runs (K PIT
# runs, K dogfood executions, K reports to classify). Sequential execution
# of independent jobs is pure wasted wall-clock, but parallelism must not
# break the determinism contract: jobs run concurrently, results are
# merged in a FIXED canonical order (sorted by job key), never in
# completion order. A job that times out or crashes is recorded as failed
# for that job only; the others complete normally.

JOB_OK = "OK"
JOB_FAILED = "FAILED"    # process exited non-zero
JOB_TIMEOUT = "TIMEOUT"  # exceeded its per-job timeout and was killed
JOB_ERROR = "ERROR"      # could not even be started


def _job_dir_name(key):
    """Filesystem-safe directory name for a job key (deterministic)."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(key)) or "_"


def run_parallel_jobs(jobs, max_workers=None, work_root=None):
    """Run independent subprocess jobs concurrently with deterministic merge.

    jobs: [{"key": str (unique), "command": [argv, ...],
            "timeout_seconds": float|None (optional, per job),
            "cwd": str (optional; default is the job's own output dir)}]
    Each job gets an isolated output directory work_root/<key>/, which is
    also its default working directory, so relative outputs (e.g. a PIT
    report tree) can never collide between concurrent jobs. The job's
    stdout/stderr are recorded as stdout.log / stderr.log in that dir.

    Returns {"results": [...sorted by key...], "workers": w, "total": n,
    "succeeded": n_ok, "failed": n_not_ok}. Each result:
    {"key", "status": OK|FAILED|TIMEOUT|ERROR, "returncode" (None for
    TIMEOUT/ERROR), "output_dir", "duration_seconds", "command"}.
    Result order and content are a function of the jobs and their
    outcomes only — never of completion order (duration_seconds is the
    one measured, non-semantic field).
    """
    jobs = [dict(j) for j in jobs]
    keys = [j["key"] for j in jobs]
    if len(set(keys)) != len(keys):
        raise ValueError("job keys must be unique")
    dir_names = [_job_dir_name(k) for k in keys]
    if len(set(dir_names)) != len(dir_names):
        raise ValueError("sanitized job output directory names must be unique")
    if not jobs:
        return {"results": [], "workers": 0, "total": 0,
                "succeeded": 0, "failed": 0}
    if work_root is None:
        work_root = tempfile.mkdtemp(prefix="pit-flaky-jobs-")
    workers = max_workers or min(len(jobs), os.cpu_count() or 1)
    workers = max(1, min(workers, len(jobs)))

    def run_one(job):
        out_dir = os.path.join(work_root, _job_dir_name(job["key"]))
        os.makedirs(out_dir, exist_ok=True)
        cmd = [str(a) for a in job["command"]]
        timeout = job.get("timeout_seconds")
        start = time.monotonic()
        status, returncode = JOB_ERROR, None
        out_bytes, err_bytes = b"", b""
        try:
            proc = subprocess.Popen(cmd, cwd=job.get("cwd", out_dir),
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
            try:
                out_bytes, err_bytes = proc.communicate(timeout=timeout)
                returncode = proc.returncode
                status = JOB_OK if returncode == 0 else JOB_FAILED
            except subprocess.TimeoutExpired:
                proc.kill()
                out_bytes, err_bytes = proc.communicate()
                status, returncode = JOB_TIMEOUT, None
        except Exception as e:  # spawn failure: this job only
            err_bytes = f"{type(e).__name__}: {e}".encode()
        with open(os.path.join(out_dir, "stdout.log"), "wb") as fh:
            fh.write(out_bytes)
        with open(os.path.join(out_dir, "stderr.log"), "wb") as fh:
            fh.write(err_bytes)
        return {"key": job["key"], "status": status,
                "returncode": returncode, "output_dir": out_dir,
                "duration_seconds": round(time.monotonic() - start, 3),
                "command": cmd}

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(run_one, jobs))
    results.sort(key=lambda r: r["key"])  # canonical merge order
    succeeded = sum(1 for r in results if r["status"] == JOB_OK)
    return {"results": results, "workers": workers, "total": len(results),
            "succeeded": succeeded, "failed": len(results) - succeeded}


def collect_run_reports(exec_result, report_name="mutations.xml"):
    """Collect K PIT reports from an executor result, in canonical order.

    For each job (already sorted by key in exec_result): if the job
    succeeded and its output dir holds report_name (a path relative to
    the job's output dir, e.g. "target/pit-reports/mutations.xml"), the
    report is parsed; otherwise an empty report stands in for that run,
    so pair_outcomes_from_reports records the run's mutants as
    NO_COVERAGE and the existing R1-R9 rules label them — a failed run
    is never silently dropped and never relabelled here.
    Returns {"reports": [...], "job_statuses": [{"key", "status"}]}.
    """
    reports, statuses = [], []
    for r in exec_result["results"]:
        path = os.path.join(r["output_dir"], report_name)
        if r["status"] == JOB_OK and os.path.exists(path):
            with open(path) as fh:
                reports.append(parse_pit_report(fh.read()))
        else:
            reports.append({"mutations": [], "counts_by_status": {}})
        statuses.append({"key": r["key"], "status": r["status"]})
    return {"reports": reports, "job_statuses": statuses}


# ---------------- Pytest axis (v0.5): K-run flaky hunt for Python suites ----
# The same idea as the PIT axis, generalized from mutation reports to
# plain test outcomes: run a Python test suite K times (in parallel, via
# run_parallel_jobs), collect per-test outcomes from each run's JUnit
# XML, and classify every test deterministically. The classifier is
# runner-agnostic — it consumes per-run outcome dicts, however produced.
# Rules T1-T9 are documented in DESIGN.md; the PIT-side R1-R9 semantics
# are untouched.

T_PASS = "PASS"
T_FAIL = "FAIL"
T_ERROR = "ERROR"
T_SKIPPED = "SKIPPED"
T_MISSING = "MISSING"

STABLE_PASS = "STABLE_PASS"
STABLE_FAIL = "STABLE_FAIL"
FLAKY = "FLAKY"
UNKNOWN = "UNKNOWN"

RUN_OK = "OK"
RUN_TIMEOUT = "TIMEOUT"
RUN_FAILED = "FAILED"
RUN_ERROR = "ERROR"


def parse_junit_xml(xml_text):
    """Parse one run's JUnit XML report (pytest --junitxml, surefire, ...)
    into per-test outcomes.

    Returns {"tests": {test_id: PASS|FAIL|ERROR|SKIPPED},
             "counts_by_outcome": {outcome: n}}.
    test_id is "<classname>::<name>". A testcase carrying several result
    elements resolves by fixed precedence ERROR > FAILURE > SKIPPED >
    PASS; a duplicated testcase in one report is last-wins. Raises
    ValueError on malformed XML or a non-JUnit root element.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise ValueError(f"malformed JUnit XML: {e}") from e
    if root.tag not in ("testsuite", "testsuites"):
        raise ValueError(f"not a JUnit report: root element is <{root.tag}>, "
                         "expected <testsuite> or <testsuites>")
    tests = {}
    for case in root.iter("testcase"):
        test_id = f"{case.get('classname', '')}::{case.get('name', '')}"
        if case.find("error") is not None:
            outcome = T_ERROR
        elif case.find("failure") is not None:
            outcome = T_FAIL
        elif case.find("skipped") is not None:
            outcome = T_SKIPPED
        else:
            outcome = T_PASS
        tests[test_id] = outcome
    return {"tests": tests,
            "counts_by_outcome": dict(Counter(tests.values()))}


def classify_test_outcomes(test_id, outcomes, run_statuses=None):
    """Classify one test from its per-run outcomes. Rules T1..T9 from
    DESIGN.md, in order.

    outcomes: [PASS|FAIL|ERROR|SKIPPED|MISSING, ...], one per run, in
    canonical run order. run_statuses: optional per-run execution status
    (OK|TIMEOUT|FAILED|ERROR) aligned with outcomes.
    Returns {"test_id", "label", "reason", "outcomes", "evidence"}.
    """
    outcomes = list(outcomes)
    counts = Counter(outcomes)
    evidence = {
        "k": len(outcomes),
        "passes": counts.get(T_PASS, 0),
        "fails": counts.get(T_FAIL, 0),
        "errors": counts.get(T_ERROR, 0),
        "skipped": counts.get(T_SKIPPED, 0),
        "missing": counts.get(T_MISSING, 0),
    }
    bad = evidence["fails"] + evidence["errors"]

    def verdict(label, reason):
        return {"test_id": test_id, "label": label, "reason": reason,
                "outcomes": outcomes, "evidence": evidence}

    # T1: not enough repetitions to say anything deterministic.
    if len(outcomes) < 2:
        return verdict(UNKNOWN, "INSUFFICIENT_RUNS")
    # T2: a run that timed out yields no trustworthy outcomes at all.
    if run_statuses and RUN_TIMEOUT in run_statuses:
        return verdict(UNKNOWN, "RUN_TIMEOUT")
    # T3: the test is absent from at least one completed run's report.
    if evidence["missing"] > 0:
        return verdict(UNKNOWN, "MISSING_OUTCOME")
    # T4: passed in some runs, failed/errored in others -> unstable.
    if evidence["passes"] > 0 and bad > 0:
        return verdict(FLAKY, "OUTCOME_INSTABILITY")
    # T5: failed or errored in every run.
    if bad == len(outcomes):
        return verdict(STABLE_FAIL, "FAILED_EVERY_RUN")
    # T6: passed in every run.
    if evidence["passes"] == len(outcomes):
        return verdict(STABLE_PASS, "PASSED_EVERY_RUN")
    # T7: never passed; failed/errored whenever it actually ran.
    if bad > 0 and evidence["passes"] == 0:
        return verdict(STABLE_FAIL, "FAILED_WHENEVER_IT_RAN")
    # T8: skipped in every run — it never executed, so nothing is known.
    if evidence["skipped"] == len(outcomes):
        return verdict(UNKNOWN, "NEVER_EXECUTED")
    # T9: passed whenever it ran, but skipped in some runs.
    if evidence["passes"] > 0:
        return verdict(UNKNOWN, "PARTIALLY_SKIPPED")
    return verdict(UNKNOWN, "UNCLASSIFIED_PATTERN")


def classify_test_runs(per_run_outcomes, run_statuses=None):
    """Classify every test over K runs. per_run_outcomes: a list of
    {test_id: outcome} dicts (one per run, canonical order), e.g. from
    parse_junit_xml. A test absent from a run counts MISSING for that
    run. Results are sorted by test_id — a pure function of the inputs.

    pipeline_verdict: any STABLE_FAIL -> block (a real, reproducible
    failure); else any FLAKY or UNKNOWN -> warn; else pass.
    """
    run_statuses = (list(run_statuses) if run_statuses is not None
                    else [RUN_OK] * len(per_run_outcomes))
    test_ids = sorted({t for run in per_run_outcomes for t in run})
    results = []
    for test_id in test_ids:
        outcomes = [run.get(test_id, T_MISSING) for run in per_run_outcomes]
        results.append(classify_test_outcomes(test_id, outcomes,
                                              run_statuses))
    counts = dict(Counter(r["label"] for r in results))
    if counts.get(STABLE_FAIL, 0) > 0:
        pipeline = "block"
    elif counts.get(FLAKY, 0) > 0 or counts.get(UNKNOWN, 0) > 0:
        pipeline = "warn"
    elif not results and (any(s != RUN_OK for s in run_statuses) or len(per_run_outcomes) < 2):
        pipeline = "warn"
    else:
        pipeline = "pass"
    return {"results": results, "counts_by_label": counts,
            "pipeline_verdict": pipeline}


def pytest_flaky_hunt(target, k=3, python=None, timeout_seconds=600,
                      max_workers=None, work_root=None,
                      command_template=None, extra_args=None):
    """Hunt flaky tests in a Python suite: run it K times in parallel
    via run_parallel_jobs (each run isolated in its own output dir),
    parse each run's JUnit XML, and classify every test with
    classify_test_runs. The merge is canonical (runs ordered by key,
    results sorted by test_id), so the returned dict — which contains
    no timings — is byte-identical for identical run outcomes,
    regardless of completion order.

    Default runner command per run:
        [python, -m, pytest, target, --junitxml=results.xml, -q,
         -p no:cacheprovider, *extra_args]
    executed with the run's output dir as cwd, so results.xml lands in
    that dir. `python` defaults to the interpreter running this process;
    pass the path of an interpreter that has pytest installed to hunt
    with a different environment. pytest is a target-runtime tool, not
    a dependency of this server (src/ stays stdlib-only).

    command_template (advanced): an argv list with {target} and {xml}
    placeholders, used instead of the pytest command — any runner that
    writes JUnit XML to {xml} in its cwd plugs into the same classifier.

    A run whose process exits non-zero (e.g. pytest exit 1 = tests
    failed) still counts as a completed run when it produced a parseable
    report; a timed-out run is discarded wholesale and every test is
    labelled UNKNOWN/RUN_TIMEOUT (T2) — a timeout is never evidence.
    """
    if k < 2:
        raise ValueError("k (runs) must be >= 2 for any deterministic verdict")
    xml_name = "results.xml"
    if command_template is not None:
        template = [str(a).replace("{target}", str(target))
                    .replace("{xml}", xml_name) for a in command_template]
        runner = "custom"
    else:
        template = [python or sys.executable, "-m", "pytest", str(target),
                    f"--junitxml={xml_name}", "-q", "-p", "no:cacheprovider"]
        template += [str(a) for a in (extra_args or [])]
        runner = "pytest"
    jobs = [{"key": f"run-{i + 1:02d}", "command": list(template),
             "timeout_seconds": timeout_seconds} for i in range(k)]
    exec_result = run_parallel_jobs(jobs, max_workers=max_workers,
                                    work_root=work_root)
    per_run, run_records = [], []
    for r in exec_result["results"]:  # canonical order, not completion
        outcomes, reported = {}, None
        if r["status"] != JOB_TIMEOUT:
            path = os.path.join(r["output_dir"], xml_name)
            if os.path.exists(path):
                try:
                    with open(path) as fh:
                        parsed = parse_junit_xml(fh.read())
                    outcomes = parsed["tests"]
                    reported = len(outcomes)
                except ValueError:
                    outcomes, reported = {}, None
        if r["status"] == JOB_TIMEOUT:
            run_status = RUN_TIMEOUT
        elif reported is not None:
            run_status = RUN_OK
        elif r["status"] == JOB_OK:
            run_status = RUN_FAILED  # exited clean but produced no report
        else:
            run_status = r["status"]  # FAILED or ERROR, and no report
        per_run.append(outcomes)
        run_records.append({"key": r["key"], "job_status": r["status"],
                            "run_status": run_status,
                            "tests_reported": reported})
    run_statuses = [rec["run_status"] for rec in run_records]
    classified = classify_test_runs(per_run, run_statuses)
    return {
        "target": str(target),
        "runner": runner,
        "k": k,
        "workers": exec_result["workers"],
        "runs": run_records,
        "results": classified["results"],
        "counts_by_label": classified["counts_by_label"],
        "pipeline_verdict": classified["pipeline_verdict"],
    }
