"""v0.2 tests: pit_run plan builder, mutant_stability_check, fork_scan
ranking + FORK-AUDIT loading, parser hardening, and the end-to-end
synthetic multi-run scenario."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import core  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")


class TestPitRunPlan(unittest.TestCase):
    def test_maven_plan(self):
        plan = core.pit_run_plan("/repo", "maven", ["com.example.*"],
                                 target_tests=["com.example.ATest"], runs=3)
        self.assertEqual(plan["k"], 3)
        self.assertFalse(plan["executed"])  # honestly not executed
        self.assertEqual(plan["sequence"], ["control", "pit", "pit", "pit"])
        cmd = " ".join(plan["pit_command"])
        self.assertIn("pitest-maven:mutationCoverage", cmd)
        self.assertIn("-DtargetClasses=com.example.*", cmd)
        self.assertIn("-DtargetTests=com.example.ATest", cmd)
        self.assertEqual(plan["control_command"][:2], ["mvn", "test"])

    def test_gradle_plan(self):
        plan = core.pit_run_plan("/repo", "gradle", ["com.example.Foo"], runs=2)
        self.assertIn("./gradlew", plan["pit_command"])
        self.assertTrue(any("solidsoft" in p for p in plan["preconditions"]))

    def test_invalid(self):
        with self.assertRaises(ValueError):
            core.pit_run_plan("/repo", "maven", ["X"], runs=1)
        with self.assertRaises(ValueError):
            core.pit_run_plan("/repo", "ant", ["X"], runs=3)
        with self.assertRaises(ValueError):
            core.build_pit_command("bazel", ["X"])


class TestStabilityCheck(unittest.TestCase):
    def test_stable(self):
        r = core.mutant_stability_check("M1", ["KILLED"] * 4)
        self.assertEqual(r["stability_score"], 1.0)
        self.assertEqual(r["modal_outcome"], "KILLED")
        self.assertEqual(r["label"], "KILLED_CONFIRMED")

    def test_unstable(self):
        r = core.mutant_stability_check("M2", ["KILLED", "SURVIVED", "KILLED", "SURVIVED"])
        self.assertEqual(r["stability_score"], 0.5)
        self.assertEqual(r["label"], "FLAKY_SUSPECT")

    def test_deterministic_tiebreak(self):
        # 1-1 tie: fixed priority order picks KILLED as modal, every time.
        a = core.mutant_stability_check("M3", ["SURVIVED", "KILLED"])
        b = core.mutant_stability_check("M3", ["KILLED", "SURVIVED"])
        self.assertEqual(a["modal_outcome"], b["modal_outcome"])

    def test_empty(self):
        r = core.mutant_stability_check("M4", [])
        self.assertEqual(r["stability_score"], 0.0)
        self.assertEqual(r["label"], "UNKNOWN")


class TestForkScanV2(unittest.TestCase):
    def test_ranking(self):
        forks = [
            {"repo": "tuannx/neon", "language": "Rust", "build": "neither", "test_paths": 0},
            {"repo": "tuannx/quickperf", "language": "Java", "build": "Maven (pom.xml)", "test_paths": 472},
            {"repo": "tuannx/maven", "language": "Java", "build": "Maven (pom.xml)", "test_paths": 15569},
        ]
        out = core.fork_scan(forks)
        self.assertEqual([r["repo"] for r in out["results"]],
                         ["tuannx/maven", "tuannx/quickperf", "tuannx/neon"])
        self.assertEqual(out["results"][0]["rank"], 1)

    def test_load_real_fork_audit(self):
        forks = core.load_fork_audit(os.path.join(ROOT, "FORK-AUDIT.md"))
        self.assertEqual(len(forks), 15)  # the eligible table's rows
        out = core.fork_scan(forks)
        self.assertEqual(out["eligible_count"], 15)
        names = {f["repo"] for f in forks}
        for expected in ("tuannx/servicetalk", "tuannx/quickperf", "tuannx/iDFlakies",
                         "tuannx/dataverse", "tuannx/embabel-agent", "tuannx/Payara",
                         "tuannx/CoreNLP", "tuannx/lettuce", "tuannx/ghidra"):
            self.assertIn(expected, names)


class TestParserHardening(unittest.TestCase):
    def test_empty_report(self):
        rep = core.parse_pit_report("<mutations></mutations>")
        self.assertEqual(rep["mutations"], [])
        self.assertEqual(rep["counts_by_status"], {})

    def test_wrong_root_rejected(self):
        with self.assertRaises(ValueError):
            core.parse_pit_report("<html><body/></html>")

    def test_missing_fields_default(self):
        xml = '<mutations><mutation status="KILLED"><mutatedClass>A</mutatedClass></mutation></mutations>'
        rep = core.parse_pit_report(xml)
        m = rep["mutations"][0]
        self.assertEqual(m["mutated_class"], "A")
        self.assertIsNone(m["line"])
        self.assertIsNone(m["number_of_tests_run"])
        self.assertFalse(m["detected"])


class TestEndToEndScenario(unittest.TestCase):
    """Synthetic K=4 dataset with one pair per expected class."""

    PAIRS = [
        # confirmed kill
        {"mutant_id": "M-KILL", "test": "T1", "runs": ["KILLED"] * 4,
         "control_runs": ["PASS"] * 4},
        # confirmed survivor
        {"mutant_id": "M-SURV", "test": "T2", "runs": ["SURVIVED"] * 4,
         "control_runs": ["PASS"] * 4},
        # flaky suspect via unstable kill status
        {"mutant_id": "M-FLAKE-STATUS", "test": "T3",
         "runs": ["KILLED", "SURVIVED", "KILLED", "SURVIVED"],
         "control_runs": ["PASS"] * 4},
        # flaky contamination via control-run failure: the test itself is
        # flaky, so the pair verdict is UNKNOWN / BASELINE_FLAKY and the
        # pipeline blocks (DESIGN.md R2) — asserted exactly, not relabelled.
        {"mutant_id": "M-FLAKE-BASELINE", "test": "T4", "runs": ["KILLED"] * 4,
         "control_runs": ["PASS", "FAIL", "PASS", "PASS"]},
        # flaky suspect via coverage instability
        {"mutant_id": "M-FLAKE-COV", "test": "T5",
         "runs": ["KILLED", "NO_COVERAGE", "KILLED", "KILLED"],
         "control_runs": ["PASS"] * 4},
        # unknown via timeout
        {"mutant_id": "M-TIMEOUT", "test": "T6",
         "runs": ["KILLED", "TIMED_OUT", "KILLED", "KILLED"],
         "control_runs": ["PASS"] * 4},
    ]

    def test_all_classes(self):
        out = core.flaky_predict(self.PAIRS)
        got = {r["mutant_id"]: (r["label"], r["reason"]) for r in out["results"]}
        self.assertEqual(got["M-KILL"], ("KILLED_CONFIRMED", "STABLE_KILL"))
        self.assertEqual(got["M-SURV"], ("SURVIVED_CONFIRMED", "STABLE_SURVIVAL"))
        self.assertEqual(got["M-FLAKE-STATUS"], ("FLAKY_SUSPECT", "STATUS_INSTABILITY"))
        self.assertEqual(got["M-FLAKE-BASELINE"], ("UNKNOWN", "BASELINE_FLAKY"))
        self.assertEqual(got["M-FLAKE-COV"], ("FLAKY_SUSPECT", "COVERAGE_NONDETERMINISM"))
        self.assertEqual(got["M-TIMEOUT"], ("UNKNOWN", "TIMEOUT_UNCONFIRMED"))
        # baseline contamination blocks the whole pipeline verdict
        self.assertEqual(out["pipeline_verdict"], "block")
        self.assertEqual(out["counts_by_label"],
                         {"KILLED_CONFIRMED": 1, "SURVIVED_CONFIRMED": 1,
                          "FLAKY_SUSPECT": 2, "UNKNOWN": 2})

    def test_stability_matches_scenario(self):
        scores = {p["mutant_id"]: core.mutant_stability_check(
            p["mutant_id"], p["runs"], p["control_runs"])["stability_score"]
            for p in self.PAIRS}
        self.assertEqual(scores["M-KILL"], 1.0)
        self.assertEqual(scores["M-FLAKE-STATUS"], 0.5)


if __name__ == "__main__":
    unittest.main()
