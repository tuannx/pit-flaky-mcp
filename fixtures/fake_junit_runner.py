#!/usr/bin/env python3
"""Fake JUnit-producing runner for tests of core.pytest_flaky_hunt.

Used via command_template so the hunt pipeline (parallel execution,
report parsing, canonical merge, classification) is testable without a
pytest installation. Behaviour is a deterministic function of the run's
own output directory name (run-01, run-02, ...), which is the process's
cwd under run_parallel_jobs:

  mod.t::test_a  PASS in every run
  mod.t::test_b  FAIL in every run
  mod.t::test_c  PASS in odd runs, FAIL in even runs (mixed)
  mod.t::test_d  present in run-01 only (missing afterwards)

If FAKE_RUNNER_HANG_RUN=N is in the environment, run N sleeps instead
of writing a report (for run-timeout tests); FAKE_RUNNER_HANG=1 makes
every run sleep.
"""
import os
import sys
import time


def main():
    run_no = int(os.path.basename(os.getcwd()).rsplit("-", 1)[-1])
    if os.environ.get("FAKE_RUNNER_HANG") == "1" or \
            os.environ.get("FAKE_RUNNER_HANG_RUN") == str(run_no):
        time.sleep(60)
        return 0
    cases = [
        ("mod.t", "test_a", "passed"),
        ("mod.t", "test_b", "failure"),
        ("mod.t", "test_c", "passed" if run_no % 2 == 1 else "failure"),
    ]
    if run_no == 1:
        cases.append(("mod.t", "test_d", "passed"))
    body = []
    for classname, name, outcome in cases:
        if outcome == "failure":
            body.append(f'<testcase classname="{classname}" name="{name}">'
                        f'<failure message="boom"/></testcase>')
        else:
            body.append(f'<testcase classname="{classname}" name="{name}"/>')
    xml = ('<?xml version="1.0" encoding="utf-8"?>'
           f'<testsuite name="fake" tests="{len(cases)}">'
           + "".join(body) + "</testsuite>")
    out = sys.argv[sys.argv.index("--xml") + 1] if "--xml" in sys.argv \
        else "results.xml"
    with open(out, "w") as f:
        f.write(xml)
    return 0


if __name__ == "__main__":
    sys.exit(main())
