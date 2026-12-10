"""Seeded fixture suite for the pytest axis (v0.5 dogfood).

Four tests with known, intended categories:

- test_stable_pass          -> STABLE_PASS
- test_stable_fail          -> STABLE_FAIL
- test_flaky_counter_parity -> FLAKY (passes iff a shared, atomically
  incremented counter is odd; over K runs the counter takes every value
  1..K exactly once, so the outcomes are guaranteed mixed for K >= 2,
  whichever order the parallel runs acquire the lock in)
- test_state_dependent_marker -> FLAKY (passes only for the first run
  to create a marker file in the shared state dir; every later run sees
  the leftover state and fails — order/state dependence via the
  filesystem, so exactly one PASS and K-1 FAILs across K runs)

The shared state dir comes from FLAKY_FIXTURE_STATE_DIR (the dogfood
script points it at a fresh temp dir per hunt, so hunts are repeatable);
without it, state falls back to a per-cwd directory.
"""
import os
import time


def _state_dir():
    d = os.environ.get("FLAKY_FIXTURE_STATE_DIR") or os.path.join(
        os.getcwd(), ".flaky-fixture-state")
    os.makedirs(d, exist_ok=True)
    return d


def test_stable_pass():
    assert 1 + 1 == 2


def test_stable_fail():
    assert False, "deliberate stable failure (fixture)"


def test_flaky_counter_parity():
    d = _state_dir()
    lock = os.path.join(d, "counter.lock")
    counter = os.path.join(d, "counter.txt")
    fd = None
    for _ in range(10000):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            time.sleep(0.001)
    assert fd is not None, "could not acquire fixture counter lock"
    try:
        n = 0
        if os.path.exists(counter):
            with open(counter) as f:
                n = int(f.read().strip() or "0")
        n += 1
        with open(counter, "w") as f:
            f.write(str(n))
    finally:
        os.close(fd)
        os.unlink(lock)
    assert n % 2 == 1, f"counter {n} is even -> this run fails by design"


def test_state_dependent_marker():
    marker = os.path.join(_state_dir(), "marker.txt")
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise AssertionError(
            "leftover state from an earlier run: marker already exists")
    os.close(fd)
