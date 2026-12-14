"""v0.5 tests: the pytest axis. JUnit XML parsing, the T1-T9 per-test
classifier (mixed outcomes, missing outcomes, run timeouts), and the
pytest_flaky_hunt pipeline over the parallel executor — exercised
end-to-end through a fake JUnit-producing runner (no pytest needed),
with the hunt output hash-pinned, plus a real-pytest fixture hunt that
skips cleanly when pytest is not installed for this interpreter."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import core  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
FAKE_RUNNER = os.path.join(ROOT, "fixtures", "fake_junit_runner.py")
FIXTURE = os.path.join(ROOT, "fixtures", "flaky")

# SHA-256 of the canonical hunt output (fake runner, k=3, workers=3)
# over the fixture outcomes: test_a STABLE_PASS, test_b STABLE_FAIL,
# test_c FLAKY, test_d UNKNOWN/MISSING_OUTCOME.
PINNED_HUNT_SHA256 = \
    "460fae4bcebb53c26f70601b6790404092897be677a88ce7c1be95fb3e22a22a"

FAKE_TEMPLATE = [sys.executable, FAKE_RUNNER, "{target}", "--xml", "{xml}"]

SAMPLE_JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="4">
  <testcase classname="m.T" name="test_ok"/>
  <testcase classname="m.T" name="test_bad"><failure message="x"/></testcase>
  <testcase classname="m.T" name="test_err"><error message="y"/></testcase>
  <testcase classname="m.T" name="test_skip"><skipped message="z"/></testcase>
</testsuite></testsuites>"""


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


class TestParseJunitXml(unittest.TestCase):
    def test_parse_testsuites_wrapper(self):
        out = core.parse_junit_xml(SAMPLE_JUNIT)
        self.assertEqual(out["tests"], {
            "m.T::test_ok": "PASS", "m.T::test_bad": "FAIL",
            "m.T::test_err": "ERROR", "m.T::test_skip": "SKIPPED"})
        self.assertEqual(out["counts_by_outcome"],
                         {"PASS": 1, "FAIL": 1, "ERROR": 1, "SKIPPED": 1})

    def test_parse_bare_testsuite_root(self):
        out = core.parse_junit_xml(
            '<testsuite><testcase classname="a" name="b"/></testsuite>')
        self.assertEqual(out["tests"], {"a::b": "PASS"})

    def test_outcome_precedence_error_over_failure(self):
        xml = ('<testsuite><testcase classname="a" name="b">'
               '<failure message="f"/><error message="e"/>'
               '</testcase></testsuite>')
        self.assertEqual(core.parse_junit_xml(xml)["tests"]["a::b"], "ERROR")

    def test_duplicate_testcase_last_wins(self):
        xml = ('<testsuite>'
               '<testcase classname="a" name="b"><failure/></testcase>'
               '<testcase classname="a" name="b"/>'
               '</testsuite>')
        self.assertEqual(core.parse_junit_xml(xml)["tests"]["a::b"], "PASS")

    def test_malformed_and_wrong_root_raise(self):
        with self.assertRaises(ValueError):
            core.parse_junit_xml("<testsuite><oops")
        with self.assertRaises(ValueError):
            core.parse_junit_xml("<mutations/>")


class TestClassifyTestOutcomes(unittest.TestCase):
    def label(self, outcomes, statuses=None):
        r = core.classify_test_outcomes("t", outcomes, statuses)
        return r["label"], r["reason"]

    def test_t1_insufficient_runs(self):
        self.assertEqual(self.label(["PASS"]),
                         ("UNKNOWN", "INSUFFICIENT_RUNS"))
        self.assertEqual(self.label([]), ("UNKNOWN", "INSUFFICIENT_RUNS"))

    def test_t2_run_timeout(self):
        self.assertEqual(
            self.label(["PASS", "PASS", "PASS"], ["OK", "TIMEOUT", "OK"]),
            ("UNKNOWN", "RUN_TIMEOUT"))

    def test_t3_missing_outcome(self):
        self.assertEqual(self.label(["PASS", "MISSING", "PASS"]),
                         ("UNKNOWN", "MISSING_OUTCOME"))

    def test_t4_mixed_is_flaky(self):
        self.assertEqual(self.label(["PASS", "FAIL", "PASS"]),
                         ("FLAKY", "OUTCOME_INSTABILITY"))
        self.assertEqual(self.label(["ERROR", "PASS"]),
                         ("FLAKY", "OUTCOME_INSTABILITY"))

    def test_t5_stable_fail(self):
        self.assertEqual(self.label(["FAIL", "FAIL", "FAIL"]),
                         ("STABLE_FAIL", "FAILED_EVERY_RUN"))
        self.assertEqual(self.label(["ERROR", "FAIL"]),
                         ("STABLE_FAIL", "FAILED_EVERY_RUN"))

    def test_t6_stable_pass(self):
        self.assertEqual(self.label(["PASS", "PASS"]),
                         ("STABLE_PASS", "PASSED_EVERY_RUN"))

    def test_t7_fail_and_skip_no_pass(self):
        self.assertEqual(self.label(["FAIL", "SKIPPED", "FAIL"]),
                         ("STABLE_FAIL", "FAILED_WHENEVER_IT_RAN"))

    def test_t8_never_executed(self):
        self.assertEqual(self.label(["SKIPPED", "SKIPPED"]),
                         ("UNKNOWN", "NEVER_EXECUTED"))

    def test_t9_partially_skipped(self):
        self.assertEqual(self.label(["PASS", "SKIPPED", "PASS"]),
                         ("UNKNOWN", "PARTIALLY_SKIPPED"))


class TestClassifyTestRuns(unittest.TestCase):
    def test_missing_test_in_one_run(self):
        per_run = [{"a::t": "PASS", "a::u": "PASS"},
                   {"a::t": "PASS"},
                   {"a::t": "PASS", "a::u": "PASS"}]
        out = core.classify_test_runs(per_run)
        by_id = {r["test_id"]: r for r in out["results"]}
        self.assertEqual(by_id["a::t"]["label"], "STABLE_PASS")
        self.assertEqual((by_id["a::u"]["label"], by_id["a::u"]["reason"]),
                         ("UNKNOWN", "MISSING_OUTCOME"))
        self.assertEqual(by_id["a::u"]["outcomes"],
                         ["PASS", "MISSING", "PASS"])
        self.assertEqual(out["pipeline_verdict"], "warn")

    def test_run_timeout_poisons_every_test(self):
        per_run = [{"a::t": "PASS"}, {}, {"a::t": "PASS"}]
        out = core.classify_test_runs(per_run, ["OK", "TIMEOUT", "OK"])
        self.assertEqual(out["results"][0]["label"], "UNKNOWN")
        self.assertEqual(out["results"][0]["reason"], "RUN_TIMEOUT")

    def test_verdict_mapping(self):
        stable = core.classify_test_runs([{"a::t": "PASS"}] * 3)
        self.assertEqual(stable["pipeline_verdict"], "pass")
        flaky = core.classify_test_runs(
            [{"a::t": "PASS"}, {"a::t": "FAIL"}, {"a::t": "PASS"}])
        self.assertEqual(flaky["pipeline_verdict"], "warn")
        failing = core.classify_test_runs([{"a::t": "FAIL"}] * 3)
        self.assertEqual(failing["pipeline_verdict"], "block")

    def test_results_sorted_by_test_id(self):
        per_run = [{"b::t": "PASS", "a::t": "PASS"}] * 2
        out = core.classify_test_runs(per_run)
        self.assertEqual([r["test_id"] for r in out["results"]],
                         ["a::t", "b::t"])


class TestHuntWithFakeRunner(unittest.TestCase):
    def test_hunt_classifies_all_four_classes_and_hash_pinned(self):
        hunt = core.pytest_flaky_hunt("ignored-target", k=3,
                                      command_template=FAKE_TEMPLATE,
                                      max_workers=3)
        by_id = {r["test_id"]: r["label"] for r in hunt["results"]}
        self.assertEqual(by_id, {"mod.t::test_a": "STABLE_PASS",
                                 "mod.t::test_b": "STABLE_FAIL",
                                 "mod.t::test_c": "FLAKY",
                                 "mod.t::test_d": "UNKNOWN"})
        self.assertEqual(hunt["pipeline_verdict"], "block")
        self.assertEqual(digest(hunt), PINNED_HUNT_SHA256)

    def test_hunt_parallel_and_sequential_identical(self):
        par = core.pytest_flaky_hunt("ignored-target", k=3,
                                     command_template=FAKE_TEMPLATE,
                                     max_workers=3)
        seq = core.pytest_flaky_hunt("ignored-target", k=3,
                                     command_template=FAKE_TEMPLATE,
                                     max_workers=1)
        strip = lambda h: {k: v for k, v in h.items() if k != "workers"}  # noqa: E731
        self.assertEqual(strip(par), strip(seq))
        self.assertEqual(digest(strip(par)), digest(strip(seq)))

    def test_hunt_run_timeout(self):
        with mock.patch.dict(os.environ, {"FAKE_RUNNER_HANG_RUN": "2"}):
            hunt = core.pytest_flaky_hunt("ignored-target", k=3,
                                          command_template=FAKE_TEMPLATE,
                                          timeout_seconds=1)
        self.assertEqual([r["run_status"] for r in hunt["runs"]],
                         ["OK", "TIMEOUT", "OK"])
        self.assertTrue(hunt["results"])
        for r in hunt["results"]:
            self.assertEqual((r["label"], r["reason"]),
                             ("UNKNOWN", "RUN_TIMEOUT"))

    def test_hunt_rejects_k_below_2(self):
        with self.assertRaises(ValueError):
            core.pytest_flaky_hunt("x", k=1, command_template=FAKE_TEMPLATE)

    def test_zero_tests_with_failed_or_timed_out_runs_never_passes(self):
        out_timeout = core.classify_test_runs([{}, {}], ["TIMEOUT", "TIMEOUT"])
        self.assertEqual(out_timeout["pipeline_verdict"], "warn")
        out_error = core.classify_test_runs([{}, {}], ["ERROR", "ERROR"])
        self.assertEqual(out_error["pipeline_verdict"], "warn")
        out_one = core.classify_test_runs([{}], ["OK"])
        self.assertEqual(out_one["pipeline_verdict"], "warn")

    def test_parallel_jobs_rejects_sanitized_dir_collision(self):
        jobs = [
            {"key": "run/1", "command": [sys.executable, "-c", "pass"]},
            {"key": "run:1", "command": [sys.executable, "-c", "pass"]},
        ]
        with self.assertRaises(ValueError):
            core.run_parallel_jobs(jobs)


def _pytest_available():
    try:
        return subprocess.run(
            [sys.executable, "-m", "pytest", "--version"],
            capture_output=True, timeout=30).returncode == 0
    except Exception:
        return False


@unittest.skipUnless(_pytest_available(),
                     "pytest not installed for this interpreter")
class TestRealPytestFixtureHunt(unittest.TestCase):
    EXPECTED = {"test_flaky_fixture::test_stable_pass": "STABLE_PASS",
                "test_flaky_fixture::test_stable_fail": "STABLE_FAIL",
                "test_flaky_fixture::test_flaky_counter_parity": "FLAKY",
                "test_flaky_fixture::test_state_dependent_marker": "FLAKY"}

    def hunt_labels(self, workers):
        state_dir = tempfile.mkdtemp(prefix="pit-flaky-test-state-")
        with mock.patch.dict(os.environ,
                             {"FLAKY_FIXTURE_STATE_DIR": state_dir}):
            hunt = core.pytest_flaky_hunt(FIXTURE, k=3,
                                          max_workers=workers)
        return {r["test_id"]: r["label"] for r in hunt["results"]}

    def test_fixture_labels_parallel(self):
        self.assertEqual(self.hunt_labels(None), self.EXPECTED)

    def test_fixture_labels_sequential(self):
        self.assertEqual(self.hunt_labels(1), self.EXPECTED)


if __name__ == "__main__":
    unittest.main()
