import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import core  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(__file__), "..", "fixtures", "sample-pit-report.xml")


def pair(runs, control=None, mid="M1", test="T1"):
    return {"mutant_id": mid, "test": test, "runs": runs,
            "control_runs": control if control is not None else ["PASS"] * len(runs)}


class TestParser(unittest.TestCase):
    def setUp(self):
        with open(FIXTURE) as f:
            self.xml = f.read()
        self.rep = core.parse_pit_report(self.xml)

    def test_counts(self):
        self.assertEqual(self.rep["counts_by_status"],
                         {"KILLED": 1, "SURVIVED": 1, "TIMED_OUT": 1, "NO_COVERAGE": 1})

    def test_fields(self):
        m = self.rep["mutations"][0]
        self.assertEqual(m["mutated_class"], "com.example.Calculator")
        self.assertEqual(m["mutated_method"], "add")
        self.assertEqual(m["line"], 12)
        self.assertEqual(m["status"], "KILLED")
        self.assertTrue(m["detected"])
        self.assertIn("MathMutator", m["mutator"])
        self.assertIn("CalculatorTest", m["killing_test"])
        self.assertEqual(m["number_of_tests_run"], 3)

    def test_malformed_raises(self):
        with self.assertRaises(ValueError):
            core.parse_pit_report("<mutations><mutation>")

    def test_pairs_from_reports(self):
        pairs = core.pair_outcomes_from_reports([self.rep, self.rep])
        self.assertEqual(len(pairs), 4)
        by_status = {tuple(p["runs"]) for p in pairs}
        self.assertIn(("KILLED", "KILLED"), by_status)
        self.assertIn(("NO_COVERAGE", "NO_COVERAGE"), by_status)


class TestClassifier(unittest.TestCase):
    def label(self, runs, control=None):
        return core.classify_pair(pair(runs, control))

    def test_stable_kill(self):
        r = self.label(["KILLED"] * 3)
        self.assertEqual((r["label"], r["reason"]), ("KILLED_CONFIRMED", "STABLE_KILL"))

    def test_stable_survival(self):
        r = self.label(["SURVIVED"] * 3)
        self.assertEqual((r["label"], r["reason"]), ("SURVIVED_CONFIRMED", "STABLE_SURVIVAL"))

    def test_status_instability_is_flaky(self):
        r = self.label(["KILLED", "SURVIVED", "KILLED"])
        self.assertEqual((r["label"], r["reason"]), ("FLAKY_SUSPECT", "STATUS_INSTABILITY"))

    def test_baseline_flaky_blocks(self):
        r = self.label(["KILLED"] * 3, control=["PASS", "FAIL", "PASS"])
        self.assertEqual((r["label"], r["reason"]), ("UNKNOWN", "BASELINE_FLAKY"))

    def test_coverage_nondeterminism_is_flaky(self):
        r = self.label(["KILLED", "NO_COVERAGE", "KILLED"])
        self.assertEqual((r["label"], r["reason"]), ("FLAKY_SUSPECT", "COVERAGE_NONDETERMINISM"))

    def test_never_covered(self):
        r = self.label(["NO_COVERAGE"] * 3)
        self.assertEqual((r["label"], r["reason"]), ("UNKNOWN", "NEVER_COVERED"))

    def test_timeout_never_a_kill(self):
        r = self.label(["KILLED", "TIMED_OUT", "KILLED"])
        self.assertEqual((r["label"], r["reason"]), ("UNKNOWN", "TIMEOUT_UNCONFIRMED"))
        r2 = self.label(["TIMED_OUT"] * 3)
        self.assertEqual(r2["label"], "UNKNOWN")

    def test_insufficient_runs(self):
        r = self.label(["KILLED"])
        self.assertEqual((r["label"], r["reason"]), ("UNKNOWN", "INSUFFICIENT_RUNS"))

    def test_pipeline_verdicts(self):
        clean = core.flaky_predict([pair(["KILLED"] * 3)])
        self.assertEqual(clean["pipeline_verdict"], "pass")
        flaky = core.flaky_predict([pair(["KILLED", "SURVIVED"])])
        self.assertEqual(flaky["pipeline_verdict"], "warn")
        blocked = core.flaky_predict([pair(["KILLED"] * 2, control=["FAIL", "PASS"])])
        self.assertEqual(blocked["pipeline_verdict"], "block")


class TestForkScan(unittest.TestCase):
    def test_scan(self):
        forks = [
            {"repo": "tuannx/quickperf", "language": "Java", "build": "Maven (pom.xml)", "test_paths": 472},
            {"repo": "tuannx/servicetalk", "language": "Java", "build": "Gradle", "test_paths": 1310},
            {"repo": "tuannx/neon", "language": "Rust", "build": "neither", "test_paths": 0},
            {"repo": "tuannx/patroni", "language": "Python", "build": "neither", "test_paths": 0},
        ]
        out = core.fork_scan(forks)
        self.assertEqual(out["eligible_count"], 2)
        self.assertEqual(out["total"], 4)
        self.assertFalse(out["results"][2]["eligible"])


if __name__ == "__main__":
    unittest.main()
