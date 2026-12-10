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
        mutations.append({
            "mutated_class": text("mutatedClass"),
            "mutated_method": text("mutatedMethod"),
            "source_file": text("sourceFile"),
            "line": line,
            "mutator": text("mutator"),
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
    from parse_pit_report). A mutant is keyed by class+method+line+mutator;
    its outcome in a run is the status PIT recorded in that run's report.
    Mutants absent from a run's report count as NO_COVERAGE for that run."""
    keys = []
    seen = set()
    per_run = []
    for rep in reports:
        by_key = {}
        for m in rep["mutations"]:
            key = (m["mutated_class"], m["mutated_method"], m["line"], m["mutator"])
            by_key[key] = m["status"]
            if key not in seen:
                seen.add(key)
                keys.append(key)
        per_run.append(by_key)
    pairs = []
    for key in keys:
        runs = [run.get(key, NO_COVERAGE) for run in per_run]
        pairs.append({
            "mutant_id": f"{key[0]}#{key[1]}:{key[2]} [{key[3]}]",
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
            ["JDK + Maven on PATH; pitest-maven plugin resolves from Maven Central"]),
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
