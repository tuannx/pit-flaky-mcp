"""Regression tests over real PIT 1.17.4 K=2 XML reports (dogfood/real-jvm-k2)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import core  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
DOGFOOD = os.path.join(ROOT, "dogfood", "real-jvm-k2")


class TestRealPitReports(unittest.TestCase):
    def _load_pair(self, project):
        p = os.path.join(DOGFOOD, project)
        with open(os.path.join(p, "run1-mutations.xml"), encoding="utf-8") as f:
            r1 = core.parse_pit_report(f.read())
        with open(os.path.join(p, "run2-mutations.xml"), encoding="utf-8") as f:
            r2 = core.parse_pit_report(f.read())
        return r1, r2

    def test_quickperf_zero_collisions_and_labels(self):
        r1, r2 = self._load_pair("quickperf")
        self.assertEqual(len(r1["mutations"]), 58)
        self.assertTrue(all(m["index"] is not None for m in r1["mutations"]))
        self.assertTrue(all(m["block"] is not None for m in r1["mutations"]))
        pairs = core.pair_outcomes_from_reports([r1, r2])
        self.assertEqual(len(pairs), 58)
        pred = core.flaky_predict(pairs)
        self.assertEqual(pred["counts_by_label"], {
            "KILLED_CONFIRMED": 49,
            "SURVIVED_CONFIRMED": 9,
        })
        self.assertEqual(pred["pipeline_verdict"], "pass")

    def test_hikaricp_zero_collisions_and_labels(self):
        r1, r2 = self._load_pair("hikaricp")
        self.assertEqual(len(r1["mutations"]), 74)
        pairs = core.pair_outcomes_from_reports([r1, r2])
        self.assertEqual(len(pairs), 74)
        pred = core.flaky_predict(pairs)
        self.assertEqual(pred["counts_by_label"], {
            "KILLED_CONFIRMED": 31,
            "SURVIVED_CONFIRMED": 12,
            "UNKNOWN": 31,
        })
        self.assertEqual(pred["pipeline_verdict"], "pass")

    def test_embabel_kotlin_zero_collisions_and_labels(self):
        r1, r2 = self._load_pair("embabel-agent-ai")
        self.assertEqual(len(r1["mutations"]), 88)
        pairs = core.pair_outcomes_from_reports([r1, r2])
        self.assertEqual(len(pairs), 88)
        pred = core.flaky_predict(pairs)
        self.assertEqual(pred["counts_by_label"], {
            "KILLED_CONFIRMED": 65,
            "SURVIVED_CONFIRMED": 23,
        })
        self.assertEqual(pred["pipeline_verdict"], "pass")

    def test_nested_indexes_and_blocks_supported(self):
        xml = (
            "<mutations partial='true'>"
            "<mutation detected='true' status='KILLED' numberOfTestsRun='1'>"
            "<mutatedClass>A</mutatedClass><mutatedMethod>m</mutatedMethod>"
            "<methodDescription>()V</methodDescription><lineNumber>10</lineNumber>"
            "<mutator>X</mutator><indexes><index>7</index></indexes>"
            "<blocks><block>2</block></blocks></mutation>"
            "<mutation detected='false' status='SURVIVED' numberOfTestsRun='1'>"
            "<mutatedClass>A</mutatedClass><mutatedMethod>m</mutatedMethod>"
            "<methodDescription>()V</methodDescription><lineNumber>10</lineNumber>"
            "<mutator>X</mutator><indexes><index>9</index></indexes>"
            "<blocks><block>2</block></blocks></mutation>"
            "</mutations>"
        )
        rep = core.parse_pit_report(xml)
        self.assertEqual([m["index"] for m in rep["mutations"]], [7, 9])
        self.assertEqual([m["block"] for m in rep["mutations"]], [2, 2])
        pairs = core.pair_outcomes_from_reports([rep, rep])
        self.assertEqual(len(pairs), 2)
        self.assertEqual([p["mutant_id"] for p in pairs], [
            "A#m:10 [X] @7:2",
            "A#m:10 [X] @9:2",
        ])

    def test_maven_plan_includes_surefire_and_junit5_hints(self):
        plan = core.pit_run_plan("/repo", "maven", ["com.example.*"], runs=2)
        joined = "\n".join(plan["preconditions"])
        self.assertIn("surefireArgLine", joined)
        self.assertIn("pitest-junit5-plugin >= 1.2.3", joined)


if __name__ == "__main__":
    unittest.main()
