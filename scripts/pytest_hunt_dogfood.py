#!/usr/bin/env python3
"""Pytest-axis dogfood (v0.5): hunt real suites with core.pytest_flaky_hunt
and record the evidence.

  Hunt A — this repo's own unittest suite (tests/), K runs, parallel AND
  sequential. Every test must classify STABLE_PASS, and the two hunts
  must be identical apart from the worker count (the suite is stateless,
  so parallel execution must not change a single outcome).

  Hunt B — the seeded fixture suite (fixtures/flaky/), K runs, parallel
  AND sequential, each against a FRESH shared state dir. Expected labels:
  stable pass -> STABLE_PASS, stable fail -> STABLE_FAIL, counter-parity
  -> FLAKY, state-dependent marker -> FLAKY. For this stateful fixture
  the per-run outcome lists may be permuted between modes (whichever
  run grabs the counter/marker first differs), so the assertion is on
  the labels, which must be identical; the raw outcomes are recorded.

Usage:
  python3 scripts/pytest_hunt_dogfood.py [--python PY] [--k K] [--out F]

--python is the interpreter that has pytest installed (default: the
interpreter running this script). Exit 0 iff every assertion holds.
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))
import core  # noqa: E402

FIXTURE = os.path.join(ROOT, "fixtures", "flaky")
# pytest junit classname for a module-level test is the module name.
EXPECTED_FIXTURE_LABELS = {
    "test_flaky_fixture::test_stable_pass": "STABLE_PASS",
    "test_flaky_fixture::test_stable_fail": "STABLE_FAIL",
    "test_flaky_fixture::test_flaky_counter_parity": "FLAKY",
    "test_flaky_fixture::test_state_dependent_marker": "FLAKY",
}


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def labels_of(hunt):
    return {r["test_id"]: r["label"] for r in hunt["results"]}


def hunt_fixture(python, k, workers):
    """One fixture hunt against a fresh shared state dir."""
    state_dir = tempfile.mkdtemp(prefix="pit-flaky-fixture-state-")
    old = os.environ.get("FLAKY_FIXTURE_STATE_DIR")
    os.environ["FLAKY_FIXTURE_STATE_DIR"] = state_dir
    try:
        t0 = time.perf_counter()
        hunt = core.pytest_flaky_hunt(FIXTURE, k=k, python=python,
                                      max_workers=workers)
        return hunt, round(time.perf_counter() - t0, 3)
    finally:
        if old is None:
            os.environ.pop("FLAKY_FIXTURE_STATE_DIR", None)
        else:
            os.environ["FLAKY_FIXTURE_STATE_DIR"] = old


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--out")
    args = ap.parse_args()
    k = args.k

    # --- Hunt A: the repo's own suite, parallel vs sequential ---
    target = os.path.join(ROOT, "tests")
    t0 = time.perf_counter()
    repo_par = core.pytest_flaky_hunt(target, k=k, python=args.python)
    repo_par_s = round(time.perf_counter() - t0, 3)
    t0 = time.perf_counter()
    repo_seq = core.pytest_flaky_hunt(target, k=k, python=args.python,
                                      max_workers=1)
    repo_seq_s = round(time.perf_counter() - t0, 3)
    strip = lambda h: {kk: vv for kk, vv in h.items() if kk != "workers"}  # noqa: E731
    repo_identical = strip(repo_par) == strip(repo_seq)
    repo_labels = labels_of(repo_par)
    repo_all_stable_pass = bool(repo_labels) and all(
        v == "STABLE_PASS" for v in repo_labels.values())

    # --- Hunt B: the seeded fixture, parallel vs sequential ---
    fix_par, fix_par_s = hunt_fixture(args.python, k, None)
    fix_seq, fix_seq_s = hunt_fixture(args.python, k, 1)
    fix_labels_par, fix_labels_seq = labels_of(fix_par), labels_of(fix_seq)
    fixture_labels_ok = (fix_labels_par == EXPECTED_FIXTURE_LABELS
                         and fix_labels_seq == EXPECTED_FIXTURE_LABELS)

    verdict = "pass" if (repo_identical and repo_all_stable_pass
                         and fixture_labels_ok) else "block"
    evidence = {
        "k": k,
        "python": args.python,
        "repo_suite_hunt": {
            "target": "tests/",
            "tests_found": len(repo_labels),
            "all_stable_pass": repo_all_stable_pass,
            "counts_by_label": repo_par["counts_by_label"],
            "parallel": {"wall_clock_seconds": repo_par_s,
                         "workers": repo_par["workers"],
                         "sha256": digest(strip(repo_par))},
            "sequential": {"wall_clock_seconds": repo_seq_s,
                           "workers": repo_seq["workers"],
                           "sha256": digest(strip(repo_seq))},
            "speedup": round(repo_seq_s / repo_par_s, 3)
                       if repo_par_s > 0 else None,
            "identical_apart_from_workers": repo_identical,
        },
        "fixture_hunt": {
            "target": "fixtures/flaky/",
            "expected_labels": EXPECTED_FIXTURE_LABELS,
            "parallel": {"wall_clock_seconds": fix_par_s,
                         "labels": fix_labels_par,
                         "results": fix_par["results"]},
            "sequential": {"wall_clock_seconds": fix_seq_s,
                           "labels": fix_labels_seq,
                           "results": fix_seq["results"]},
            "labels_correct_both_modes": fixture_labels_ok,
        },
        "verdict": verdict,
    }
    text = json.dumps(evidence, indent=2, sort_keys=True)
    print(text)
    if args.out:
        with open(args.out, "w") as f:
            f.write(text + "\n")
    return 0 if verdict == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
