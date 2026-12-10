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

Usage: python3 scripts/self_dogfood.py [K] [out.json]
Exit code: 0 iff every test passed in every run AND no test is unstable.
"""
import io
import json
import os
import sys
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


def main():
    k = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    out_path = sys.argv[2] if len(sys.argv) > 2 else None
    per_test = {}
    raw = {}
    for i in range(k):
        suite = unittest.TestLoader().discover(os.path.join(ROOT, "tests"))
        runner = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0,
                                         resultclass=RecordingResult)
        result = runner.run(suite)
        for test_id, token in result.outcomes.items():
            per_test.setdefault(test_id, []).append(token)
            raw.setdefault(test_id, []).append(
                "PASS" if token == "SURVIVED" else
                "SKIP" if token == "NO_COVERAGE" else "FAIL")
    checks = []
    unstable = []
    not_all_pass = []
    for test_id in sorted(per_test):
        chk = core.mutant_stability_check(test_id, per_test[test_id])
        checks.append(chk)
        if chk["label"] == "FLAKY_SUSPECT":
            unstable.append(test_id)
        if any(o != "PASS" for o in raw[test_id]):
            not_all_pass.append(test_id)
    report = {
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
    text = json.dumps(report, indent=2, sort_keys=True)
    print(text)
    if out_path:
        with open(out_path, "w") as f:
            f.write(text + "\n")
    return 0 if report["verdict"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
