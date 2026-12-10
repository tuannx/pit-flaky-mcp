#!/usr/bin/env python3
"""Self-dogfood: run pit-flaky-mcp's OWN unittest suite K times, collect
per-test outcomes, and feed them through core.mutant_stability_check.

Outcome mapping (documented, deterministic): a test that PASSES in a run
is recorded as SURVIVED and a test that FAILS/ERRORS as KILLED, purely so
the stability/classifier machinery can be reused: a test whose outcome
flips across runs produces a KILLED/SURVIVED mix -> FLAKY_SUSPECT (R3),
which is exactly the instability claim we want to detect. Raw PASS/FAIL
counts are reported alongside, so a consistently failing test can never
hide behind a "stable" label.

Modes:
  python3 scripts/self_dogfood.py [K] [out.json]
      Sequential: K in-process executions (the original v0.3 mode).
  python3 scripts/self_dogfood.py [K] [out.json] --parallel
      Parallel: K subprocess executions through core.run_parallel_jobs
      (v0.4), merged in canonical order. The classification report is
      the same shape as sequential mode and must be identical to it.
  python3 scripts/self_dogfood.py [K] [out.json] --compare
      Runs BOTH modes for the same K, records both wall-clock times and
      both classification hashes, and asserts the classifications are
      identical (exit 1 if they diverge).
  python3 scripts/self_dogfood.py --run-once
      Worker mode (used by --parallel): run the suite once in this
      process and write outcomes.json into the current directory.

Exit code: 0 iff every test passed in every run AND no test is unstable
(and, for --compare, sequential and parallel classifications agree).
"""
import hashlib
import io
import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))
import core  # noqa: E402


class RecordingResult(unittest.TextTestResult):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.outcomes = {}

    def _record(self, test, token):
        self.outcomes[str(test)] = token

    def addSuccess(self, test):
        super().addSuccess(test)
        self._record(test, "SURVIVED")  # PASS

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._record(test, "KILLED")  # FAIL

    def addError(self, test, err):
        super().addError(test, err)
        self._record(test, "KILLED")  # ERROR counts as not passing

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._record(test, "NO_COVERAGE")  # skipped: did not execute


def run_suite_once():
    """One full suite execution in this process -> {test_id: token}."""
    suite = unittest.TestLoader().discover(os.path.join(ROOT, "tests"))
    runner = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0,
                                     resultclass=RecordingResult)
    return dict(runner.run(suite).outcomes)


def build_report(per_test, k):
    """The classification report: a pure function of the K outcome lists,
    identical whichever execution mode produced them."""
    checks = []
    unstable = []
    not_all_pass = []
    for test_id in sorted(per_test):
        chk = core.mutant_stability_check(test_id, per_test[test_id])
        checks.append(chk)
        if chk["label"] == "FLAKY_SUSPECT":
            unstable.append(test_id)
        if any(t != "SURVIVED" for t in per_test[test_id]):
            not_all_pass.append(test_id)
    return {
        "k": k,
        "tests_per_run": len(per_test),
        "total_executions": sum(len(v) for v in per_test.values()),
        "unstable_tests": unstable,
        "tests_not_passing_every_run": not_all_pass,
        "min_stability_score": min((c["stability_score"] for c in checks),
                                   default=0.0),
        "verdict": "pass" if not unstable and not not_all_pass else "block",
        "checks": checks,
    }


def classification_hash(report):
    return hashlib.sha256(
        json.dumps(report, sort_keys=True).encode()).hexdigest()


def run_sequential(k):
    per_test = {}
    for _ in range(k):
        for test_id, token in run_suite_once().items():
            per_test.setdefault(test_id, []).append(token)
    return build_report(per_test, k)


def run_parallel(k, workers=None):
    """K suite executions as concurrent subprocess jobs via the v0.4
    executor; outcomes merged in canonical job-key order."""
    jobs = [{"key": f"run-{i + 1:02d}",
             "command": [sys.executable, os.path.abspath(__file__),
                         "--run-once"]}
            for i in range(k)]
    work_root = tempfile.mkdtemp(prefix="pit-flaky-dogfood-")
    exec_result = core.run_parallel_jobs(jobs, max_workers=workers,
                                         work_root=work_root)
    per_test = {}
    failed_jobs = []
    for r in exec_result["results"]:  # canonical order, not completion
        outcomes_path = os.path.join(r["output_dir"], "outcomes.json")
        if r["status"] == core.JOB_OK and os.path.exists(outcomes_path):
            with open(outcomes_path) as f:
                outcomes = json.load(f)
            for test_id, token in outcomes.items():
                per_test.setdefault(test_id, []).append(token)
        else:
            failed_jobs.append({"key": r["key"], "status": r["status"]})
    report = build_report(per_test, k)
    if failed_jobs:
        report["verdict"] = "block"
    return report, exec_result["workers"], failed_jobs


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    if "--run-once" in flags:
        with open(os.path.join(os.getcwd(), "outcomes.json"), "w") as f:
            json.dump(run_suite_once(), f, sort_keys=True)
        return 0
    k = int(args[0]) if len(args) > 0 else 5
    out_path = args[1] if len(args) > 1 else None

    if "--compare" in flags:
        t0 = time.perf_counter()
        seq_report = run_sequential(k)
        seq_seconds = round(time.perf_counter() - t0, 3)
        t0 = time.perf_counter()
        par_report, workers, failed_jobs = run_parallel(k)
        par_seconds = round(time.perf_counter() - t0, 3)
        identical = seq_report == par_report
        evidence = {
            "k": k,
            "jobs": k,
            "workers": workers,
            "failed_jobs": failed_jobs,
            "sequential": {
                "wall_clock_seconds": seq_seconds,
                "classification_sha256": classification_hash(seq_report),
                "report": seq_report,
            },
            "parallel": {
                "wall_clock_seconds": par_seconds,
                "classification_sha256": classification_hash(par_report),
                "report": par_report,
            },
            "classification_identical": identical,
            "speedup": round(seq_seconds / par_seconds, 3)
                       if par_seconds > 0 else None,
            "verdict": "pass" if (identical
                                  and seq_report["verdict"] == "pass"
                                  and par_report["verdict"] == "pass")
                       else "block",
        }
        text = json.dumps(evidence, indent=2, sort_keys=True)
        print(text)
        if out_path:
            with open(out_path, "w") as f:
                f.write(text + "\n")
        return 0 if evidence["verdict"] == "pass" else 1

    if "--parallel" in flags:
        t0 = time.perf_counter()
        report, workers, failed_jobs = run_parallel(k)
        output = dict(report)
        output["mode"] = "parallel"
        output["workers"] = workers
        output["failed_jobs"] = failed_jobs
        output["wall_clock_seconds"] = round(time.perf_counter() - t0, 3)
        output["classification_sha256"] = classification_hash(report)
        text = json.dumps(output, indent=2, sort_keys=True)
        print(text)
        if out_path:
            with open(out_path, "w") as f:
                f.write(text + "\n")
        return 0 if report["verdict"] == "pass" else 1

    report = run_sequential(k)
    text = json.dumps(report, indent=2, sort_keys=True)
    print(text)
    if out_path:
        with open(out_path, "w") as f:
            f.write(text + "\n")
    return 0 if report["verdict"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
