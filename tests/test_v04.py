"""v0.4 tests: the parallel layer. Parallel execution, deterministic
reduction — executor results are merged in canonical key order, never
completion order; a failed/timed-out job is isolated to itself; the
worker cap is respected; and the classification pipeline over parallel-
collected reports is byte-identical to the sequential v0.3 pipeline
(same pinned SHA-256 where they overlap)."""
import hashlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import core  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
FIXTURE = os.path.join(ROOT, "fixtures", "sample-pit-report.xml")

# Updated from v0.3 hash (1dde4ce3...) after parse_pit_report began extracting
# method_description/index/block and pair_outcomes_from_reports appended
# @index:block to mutant_id to prevent collisions on real Java/Kotlin reports.
PINNED_PIPELINE_SHA256 = \
    "5fbe8fd64c774c764fdc253eaa7275212de434850a7aab60128ee692f32937b7"

COPY_FIXTURE = (f"import shutil; "
                f"shutil.copy({os.path.abspath(FIXTURE)!r}, 'mutations.xml')")


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def stripped(exec_result):
    """Executor result minus the measured/non-semantic fields."""
    return [{k: v for k, v in r.items()
             if k not in ("duration_seconds", "output_dir")}
            for r in exec_result["results"]]


def fixture_jobs(n=2):
    return [{"key": f"run-{i + 1:02d}",
             "command": [sys.executable, "-c", COPY_FIXTURE]}
            for i in range(n)]


class TestParallelVsSequentialPipeline(unittest.TestCase):
    def test_executor_serial_and_parallel_agree(self):
        seq = core.run_parallel_jobs(fixture_jobs(), max_workers=1)
        par = core.run_parallel_jobs(fixture_jobs(), max_workers=4)
        self.assertEqual(stripped(seq), stripped(par))
        self.assertTrue(all(r["status"] == "OK" for r in par["results"]))

    def test_parallel_reports_match_pinned_v03_hash(self):
        par = core.run_parallel_jobs(fixture_jobs(2), max_workers=2)
        collected = core.collect_run_reports(par)
        self.assertEqual([s["status"] for s in collected["job_statuses"]],
                         ["OK", "OK"])
        rep = collected["reports"][0]
        out = {"rep": rep,
               "pred": core.flaky_predict(
                   core.pair_outcomes_from_reports(collected["reports"])),
               "scan": core.fork_scan(core.load_fork_audit(
                   os.path.join(ROOT, "FORK-AUDIT.md")))}
        self.assertEqual(digest(out), PINNED_PIPELINE_SHA256)


class TestFailureIsolation(unittest.TestCase):
    def test_crash_and_hang_do_not_block_good_jobs(self):
        jobs = fixture_jobs(2) + [
            {"key": "run-03",
             "command": [sys.executable, "-c", "import sys; sys.exit(3)"]},
            {"key": "run-04", "timeout_seconds": 1,
             "command": [sys.executable, "-c", "import time; time.sleep(30)"]},
        ]
        res = core.run_parallel_jobs(jobs, max_workers=4)
        by_key = {r["key"]: r for r in res["results"]}
        self.assertEqual(by_key["run-01"]["status"], "OK")
        self.assertEqual(by_key["run-02"]["status"], "OK")
        self.assertEqual(by_key["run-03"]["status"], "FAILED")
        self.assertEqual(by_key["run-03"]["returncode"], 3)
        self.assertEqual(by_key["run-04"]["status"], "TIMEOUT")
        self.assertIsNone(by_key["run-04"]["returncode"])
        self.assertEqual((res["succeeded"], res["failed"]), (2, 2))

        collected = core.collect_run_reports(res)
        self.assertEqual(len(collected["reports"][0]["mutations"]), 4)
        self.assertEqual(len(collected["reports"][1]["mutations"]), 4)
        self.assertEqual(collected["reports"][2]["mutations"], [])
        self.assertEqual(collected["reports"][3]["mutations"], [])

        # The failed runs enter classification as NO_COVERAGE for those
        # runs (existing semantics, no relabelling in the parallel layer):
        # the stably-killed mutant becomes FLAKY_SUSPECT via R4.
        pairs = core.pair_outcomes_from_reports(collected["reports"])
        killed = [p for p in pairs if p["runs"][0] == "KILLED"]
        self.assertEqual(len(killed), 1)
        self.assertEqual(killed[0]["runs"],
                         ["KILLED", "KILLED", "NO_COVERAGE", "NO_COVERAGE"])
        verdict = core.classify_pair(killed[0])
        self.assertEqual((verdict["label"], verdict["reason"]),
                         ("FLAKY_SUSPECT", "COVERAGE_NONDETERMINISM"))
        never = [p for p in pairs if set(p["runs"]) == {"NO_COVERAGE"}]
        self.assertEqual(len(never), 1)
        self.assertEqual(core.classify_pair(never[0])["reason"],
                         "NEVER_COVERED")
        self.assertEqual(core.flaky_predict(pairs)["pipeline_verdict"],
                         "warn")

    def test_spawn_failure_isolated(self):
        jobs = [{"key": "a-bad",
                 "command": ["/nonexistent/pit-flaky-no-such-binary"]},
                {"key": "b-good",
                 "command": [sys.executable, "-c", "pass"]}]
        res = core.run_parallel_jobs(jobs, max_workers=2)
        by_key = {r["key"]: r for r in res["results"]}
        self.assertEqual(by_key["a-bad"]["status"], "ERROR")
        self.assertEqual(by_key["b-good"]["status"], "OK")


class TestWorkerCap(unittest.TestCase):
    def test_cap_respected_and_parallelism_real(self):
        script = ("import time; "
                  "open('start.txt', 'w').write(repr(time.time())); "
                  "time.sleep(0.5); "
                  "open('end.txt', 'w').write(repr(time.time()))")
        jobs = [{"key": f"job-{i}",
                 "command": [sys.executable, "-c", script]}
                for i in range(6)]
        work_root = tempfile.mkdtemp(prefix="pit-flaky-cap-")
        res = core.run_parallel_jobs(jobs, max_workers=2,
                                     work_root=work_root)
        self.assertEqual(res["workers"], 2)
        self.assertTrue(all(r["status"] == "OK" for r in res["results"]))
        events = []
        for r in res["results"]:
            with open(os.path.join(r["output_dir"], "start.txt")) as f:
                start = float(f.read())
            with open(os.path.join(r["output_dir"], "end.txt")) as f:
                end = float(f.read())
            events += [(start, 1), (end, -1)]
        events.sort(key=lambda e: (e[0], e[1]))  # ends before starts on ties
        current = peak = 0
        for _, delta in events:
            current += delta
            peak = max(peak, current)
        self.assertLessEqual(peak, 2)   # the cap held
        self.assertGreaterEqual(peak, 2)  # and jobs really overlapped


class TestCompletionOrderDeterminism(unittest.TestCase):
    def test_random_sleeps_constant_output_hash(self):
        def make_jobs():
            return [{"key": f"job-{i}",
                     "command": [sys.executable, "-c",
                                 "import time, random; "
                                 "time.sleep(random.uniform(0, 0.3)); "
                                 f"open('result.txt', 'w').write('{i}')"]}
                    for i in range(8)]

        hashes = set()
        for _ in range(5):
            res = core.run_parallel_jobs(make_jobs(), max_workers=4)
            self.assertEqual([r["key"] for r in res["results"]],
                             sorted(f"job-{i}" for i in range(8)))
            for i, r in enumerate(res["results"]):
                with open(os.path.join(r["output_dir"], "result.txt")) as f:
                    self.assertEqual(f.read(), str(i))
            hashes.add(digest(stripped(res)))
        self.assertEqual(len(hashes), 1)


class TestExecutorEdges(unittest.TestCase):
    def test_duplicate_keys_rejected(self):
        job = {"key": "x", "command": [sys.executable, "-c", "pass"]}
        with self.assertRaises(ValueError):
            core.run_parallel_jobs([job, dict(job)])

    def test_empty_jobs(self):
        out = core.run_parallel_jobs([])
        self.assertEqual(out["total"], 0)
        self.assertEqual(out["results"], [])

    def test_isolated_output_dirs(self):
        res = core.run_parallel_jobs(fixture_jobs(3), max_workers=3)
        dirs = [r["output_dir"] for r in res["results"]]
        self.assertEqual(len(set(dirs)), 3)
        for d in dirs:
            self.assertTrue(os.path.exists(os.path.join(d, "mutations.xml")))
            self.assertTrue(os.path.exists(os.path.join(d, "stdout.log")))


class TestPlanParallelSection(unittest.TestCase):
    def test_plan_has_parallel_strategy(self):
        plan = core.pit_run_plan("/r", "maven", ["A"], runs=3)
        self.assertFalse(plan["executed"])
        par = plan["parallel"]
        self.assertEqual(par["recommended_workers"],
                         min(3, os.cpu_count() or 1))
        self.assertIn("canonical", par["merge"])
        self.assertIn("per-run", par["isolation"])

    def test_workers_scale_with_k(self):
        plan = core.pit_run_plan("/r", "maven", ["A"], runs=64)
        self.assertEqual(plan["parallel"]["recommended_workers"],
                         os.cpu_count() or 1)


if __name__ == "__main__":
    unittest.main()
