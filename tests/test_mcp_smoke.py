"""MCP protocol smoke test: spawn src/server.py over stdio, run
initialize + tools/list + one call per tool, and verify the tool names
match DESIGN.md exactly (name is contract)."""
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
FIXTURE = os.path.join(ROOT, "fixtures", "sample-pit-report.xml")
FAKE_RUNNER = os.path.join(ROOT, "fixtures", "fake_junit_runner.py")
EXPECTED_TOOLS = ["pit_run", "pit_report_parse", "flaky_predict",
                  "mutant_stability_check", "pytest_flaky_hunt", "fork_scan"]


def run_session(messages):
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "src", "server.py")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True)
    out, _ = proc.communicate(
        "".join(json.dumps(m) + "\n" for m in messages), timeout=60)
    return [json.loads(line) for line in out.splitlines() if line.strip()]


class TestMcpSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIXTURE) as f:
            xml = f.read()
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "pit_report_parse", "arguments": {"xml": xml}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                "name": "flaky_predict", "arguments": {"pairs": [
                    {"mutant_id": "M1", "test": "T1", "runs": ["KILLED"] * 3,
                     "control_runs": ["PASS"] * 3}]}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {
                "name": "mutant_stability_check", "arguments": {
                    "mutant_id": "M1", "runs": ["KILLED"] * 3}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {
                "name": "fork_scan", "arguments": {"forks": [
                    {"repo": "tuannx/quickperf", "language": "Java",
                     "build": "Maven (pom.xml)", "test_paths": 10},
                    {"repo": "tuannx/neon", "language": "Rust",
                     "build": "neither", "test_paths": 0}]}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
                "name": "pit_run", "arguments": {
                    "repo_path": "/repo", "build": "maven",
                    "target_classes": ["com.example.*"], "runs": 2}}},
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {
                "name": "pytest_flaky_hunt", "arguments": {
                    "target": "ignored-target", "runs": 2,
                    "command_template": [sys.executable, FAKE_RUNNER,
                                         "{target}", "--xml", "{xml}"]}}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {
                "name": "no_such_tool", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 9, "method": "bogus/method"},
        ]
        cls.resp = {r["id"]: r for r in run_session(msgs)}

    def result_json(self, mid):
        r = self.resp[mid]
        self.assertIn("result", r)
        return json.loads(r["result"]["content"][0]["text"])

    def test_initialize(self):
        info = self.resp[1]["result"]["serverInfo"]
        self.assertEqual(info["name"], "pit-flaky-mcp")

    def test_tool_names_match_design(self):
        tools = self.resp[2]["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(names, EXPECTED_TOOLS)
        with open(os.path.join(ROOT, "DESIGN.md")) as f:
            design = f.read()
        for n in EXPECTED_TOOLS:
            self.assertIn(f"`{n}`", design)

    def test_pit_report_parse_call(self):
        out = self.result_json(3)
        self.assertEqual(out["counts_by_status"]["KILLED"], 1)
        self.assertEqual(len(out["mutations"]), 4)

    def test_flaky_predict_call(self):
        out = self.result_json(4)
        self.assertEqual(out["pipeline_verdict"], "pass")
        self.assertEqual(out["results"][0]["label"], "KILLED_CONFIRMED")

    def test_stability_call(self):
        out = self.result_json(5)
        self.assertEqual(out["stability_score"], 1.0)

    def test_fork_scan_call(self):
        out = self.result_json(6)
        self.assertEqual(out["eligible_count"], 1)
        self.assertEqual(out["total"], 2)

    def test_pit_run_call(self):
        out = self.result_json(7)
        self.assertFalse(out["executed"])
        self.assertEqual(out["k"], 2)

    def test_pytest_flaky_hunt_call(self):
        out = self.result_json(10)
        self.assertEqual(out["runner"], "custom")
        by_id = {r["test_id"]: r["label"] for r in out["results"]}
        self.assertEqual(by_id["mod.t::test_a"], "STABLE_PASS")
        self.assertEqual(by_id["mod.t::test_b"], "STABLE_FAIL")
        self.assertEqual(by_id["mod.t::test_d"], "UNKNOWN")

    def test_unknown_tool_is_error(self):
        r = self.resp[8]
        self.assertTrue(r["result"]["isError"])
        self.assertIn("unknown tool", r["result"]["content"][0]["text"])

    def test_unknown_method_is_jsonrpc_error(self):
        r = self.resp[9]
        self.assertEqual(r["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
