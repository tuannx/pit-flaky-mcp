"""v0.3 hard tests: determinism (byte-identical outputs, incl. across
processes with different hash seeds) and edge cases for parser,
classifier, stability check, run plan, fork scan, and report pairing."""
import hashlib
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import core  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
FIXTURE = os.path.join(ROOT, "fixtures", "sample-pit-report.xml")

PAIRS = [
    {"mutant_id": "M1", "test": "T1", "runs": ["KILLED"] * 3,
     "control_runs": ["PASS"] * 3},
    {"mutant_id": "M2", "test": "T2", "runs": ["KILLED", "SURVIVED", "KILLED"],
     "control_runs": ["PASS"] * 3},
    {"mutant_id": "M3", "test": "T3", "runs": ["TIMED_OUT"] * 3,
     "control_runs": ["PASS"] * 3},
]


def canonical(obj):
    return json.dumps(obj, sort_keys=True)


def digest(obj):
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


def full_pipeline():
    with open(FIXTURE) as f:
        rep = core.parse_pit_report(f.read())
    forks = core.load_fork_audit(os.path.join(ROOT, "FORK-AUDIT.md"))
    return {
        "report": rep,
        "pairs": core.pair_outcomes_from_reports([rep, rep, rep]),
        "predict": core.flaky_predict(PAIRS),
        "stability": [core.mutant_stability_check(p["mutant_id"], p["runs"],
                                                  p["control_runs"]) for p in PAIRS],
        "fork_scan": core.fork_scan(forks),
        "plan": core.pit_run_plan("/repo", "maven", ["com.example.*"], runs=3),
    }


class TestDeterminism(unittest.TestCase):
    def test_repeated_in_process_identical(self):
        hashes = {digest(full_pipeline()) for _ in range(10)}
        self.assertEqual(len(hashes), 1)

    def test_across_processes_identical(self):
        snippet = (
            "import sys, os, json, hashlib;"
            "sys.path.insert(0, os.path.join(os.getcwd(), 'src'));"
            "import core;"
            "xml = open(os.path.join(os.getcwd(), 'fixtures', 'sample-pit-report.xml')).read();"
            "rep = core.parse_pit_report(xml);"
            "pairs = core.pair_outcomes_from_reports([rep, rep]);"
            "out = {'rep': rep, 'pred': core.flaky_predict(pairs),"
            " 'scan': core.fork_scan(core.load_fork_audit(os.path.join(os.getcwd(), 'FORK-AUDIT.md')))};"
            "print(hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest())"
        )
        hashes = set()
        for _ in range(3):
            r = subprocess.run([sys.executable, "-c", snippet], cwd=ROOT,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            hashes.add(r.stdout.strip())
        self.assertEqual(len(hashes), 1)
        # and the subprocess digest matches the same computation in-process
        with open(FIXTURE) as f:
            rep = core.parse_pit_report(f.read())
        pairs = core.pair_outcomes_from_reports([rep, rep])
        local = {"rep": rep, "pred": core.flaky_predict(pairs),
                 "scan": core.fork_scan(core.load_fork_audit(
                     os.path.join(ROOT, "FORK-AUDIT.md")))}
        self.assertEqual(hashes.pop(), digest(local))


class TestParserEdges(unittest.TestCase):
    def test_empty_and_blank_raise(self):
        for bad in ("", "   \n  ", "not xml at all"):
            with self.assertRaises(ValueError):
                core.parse_pit_report(bad)

    def test_single_mutation_root(self):
        xml = ('<mutation detected="true" status="KILLED" numberOfTestsRun="1">'
               "<mutatedClass>A</mutatedClass><mutatedMethod>m</mutatedMethod>"
               "<lineNumber>3</lineNumber></mutation>")
        rep = core.parse_pit_report(xml)
        self.assertEqual(len(rep["mutations"]), 1)
        self.assertEqual(rep["mutations"][0]["line"], 3)

    def test_non_numeric_fields_become_none(self):
        xml = ('<mutations><mutation status="KILLED" numberOfTestsRun="many">'
               "<mutatedClass>A</mutatedClass><lineNumber>abc</lineNumber>"
               "</mutation></mutations>")
        m = core.parse_pit_report(xml)["mutations"][0]
        self.assertIsNone(m["line"])
        self.assertIsNone(m["number_of_tests_run"])

    def test_missing_status_and_detected_default(self):
        xml = "<mutations><mutation><mutatedClass>A</mutatedClass></mutation></mutations>"
        rep = core.parse_pit_report(xml)
        m = rep["mutations"][0]
        self.assertEqual(m["status"], "")
        self.assertFalse(m["detected"])
        self.assertEqual(rep["counts_by_status"], {"": 1})

    def test_duplicate_mutations_preserved(self):
        one = ('<mutation status="KILLED"><mutatedClass>A</mutatedClass>'
               "<mutatedMethod>m</mutatedMethod><lineNumber>1</lineNumber>"
               "<mutator>X</mutator></mutation>")
        rep = core.parse_pit_report(f"<mutations>{one}{one}</mutations>")
        self.assertEqual(len(rep["mutations"]), 2)
        self.assertEqual(rep["counts_by_status"], {"KILLED": 2})


class TestClassifierEdges(unittest.TestCase):
    def classify(self, runs, control="__default__"):
        pair = {"mutant_id": "M", "test": "T", "runs": runs}
        if control != "__default__":
            pair["control_runs"] = control
        return core.classify_pair(pair)

    def test_zero_runs(self):
        r = self.classify([])
        self.assertEqual((r["label"], r["reason"]), ("UNKNOWN", "INSUFFICIENT_RUNS"))
        self.assertEqual(r["evidence"]["k"], 0)

    def test_all_timeout(self):
        r = self.classify(["TIMED_OUT"] * 3)
        self.assertEqual((r["label"], r["reason"]), ("UNKNOWN", "TIMEOUT_UNCONFIRMED"))

    def test_all_error_unclassified(self):
        r = self.classify(["ERROR"] * 3)
        self.assertEqual((r["label"], r["reason"]), ("UNKNOWN", "UNCLASSIFIED_PATTERN"))

    def test_killed_plus_error_unclassified(self):
        # kills present but neither stable nor mixed with SURVIVED:
        # no rule R3-R8 matches, so R9 must catch it deterministically.
        r = self.classify(["KILLED", "ERROR", "KILLED"])
        self.assertEqual((r["label"], r["reason"]), ("UNKNOWN", "UNCLASSIFIED_PATTERN"))

    def test_missing_control_runs_key(self):
        # No control data at all: R2 cannot fire; a stable kill still
        # confirms, and the evidence honestly records 0 control runs.
        r = self.classify(["KILLED"] * 3)
        self.assertEqual((r["label"], r["reason"]), ("KILLED_CONFIRMED", "STABLE_KILL"))
        self.assertEqual(r["evidence"]["control_runs"], 0)

    def test_short_control_with_failure_blocks(self):
        r = self.classify(["KILLED"] * 4, control=["FAIL"])
        self.assertEqual((r["label"], r["reason"]), ("UNKNOWN", "BASELINE_FLAKY"))


class TestStabilityEdges(unittest.TestCase):
    def test_k1_score_one_but_unknown(self):
        r = core.mutant_stability_check("M", ["KILLED"])
        self.assertEqual(r["stability_score"], 1.0)
        self.assertEqual((r["label"], r["reason"]), ("UNKNOWN", "INSUFFICIENT_RUNS"))

    def test_three_way_tie_priority(self):
        r = core.mutant_stability_check("M", ["TIMED_OUT", "SURVIVED", "KILLED"])
        self.assertEqual(r["modal_outcome"], "KILLED")  # fixed priority order
        self.assertEqual(r["stability_score"], 0.3333)
        self.assertEqual(r["label"], "FLAKY_SUSPECT")  # R3: kill + survive mix

    def test_unknown_outcome_strings(self):
        r = core.mutant_stability_check("M", ["WEIRD", "WEIRD", "WEIRD"])
        self.assertEqual(r["modal_outcome"], "WEIRD")
        self.assertEqual(r["stability_score"], 1.0)
        self.assertEqual(r["label"], "UNKNOWN")


class TestPairingEdges(unittest.TestCase):
    def test_absent_mutant_counts_no_coverage(self):
        with open(FIXTURE) as f:
            rep = core.parse_pit_report(f.read())
        empty = core.parse_pit_report("<mutations></mutations>")
        pairs = core.pair_outcomes_from_reports([rep, empty])
        self.assertEqual(len(pairs), 4)
        for p in pairs:
            self.assertEqual(p["runs"][1], "NO_COVERAGE")
        # the mutant KILLED in run 1 is absent from the empty report,
        # so its run-2 outcome must be the NO_COVERAGE filler
        killed = [p for p in pairs if p["runs"][0] == "KILLED"]
        self.assertEqual(len(killed), 1)
        self.assertEqual(killed[0]["runs"], ["KILLED", "NO_COVERAGE"])

    def test_duplicate_in_one_report_last_wins(self):
        a = ('<mutation status="KILLED"><mutatedClass>A</mutatedClass>'
             "<mutatedMethod>m</mutatedMethod><lineNumber>1</lineNumber>"
             "<mutator>X</mutator></mutation>")
        b = a.replace("KILLED", "SURVIVED")
        rep = core.parse_pit_report(f"<mutations>{a}{b}</mutations>")
        pairs = core.pair_outcomes_from_reports([rep, rep])
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["runs"], ["SURVIVED", "SURVIVED"])


class TestPlanAndScanEdges(unittest.TestCase):
    def test_gradle_control_with_tests(self):
        plan = core.pit_run_plan("/r", "gradle", ["A"], target_tests=["T1", "T2"], runs=2)
        self.assertEqual(plan["control_command"],
                         ["./gradlew", "test", "--tests", "T1", "--tests", "T2"])
        self.assertEqual(plan["timeout_seconds"], 1800)

    def test_fork_scan_empty(self):
        out = core.fork_scan([])
        self.assertEqual(out, {"results": [], "eligible_count": 0, "total": 0})

    def test_fork_scan_missing_build(self):
        out = core.fork_scan([{"repo": "tuannx/x", "language": "Java"}])
        self.assertFalse(out["results"][0]["eligible"])
        self.assertEqual(out["results"][0]["test_paths"], 0)

    def test_fork_scan_rank_tie_by_name(self):
        forks = [{"repo": "tuannx/b", "language": "Java", "build": "Maven", "test_paths": 5},
                 {"repo": "tuannx/a", "language": "Java", "build": "Maven", "test_paths": 5}]
        out = core.fork_scan(forks)
        self.assertEqual([r["repo"] for r in out["results"]],
                         ["tuannx/a", "tuannx/b"])


if __name__ == "__main__":
    unittest.main()
