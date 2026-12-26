"""Fetch the usage guide over MCP stdio the same way a client would."""
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
SRC = os.path.join(ROOT, "src")
GUIDE_PATH = os.path.join(SRC, "usage_guide.md")
RESOURCE_URI = "pit-flaky://usage-guide"
PROMPT_NAME = "usage_guide"

REQUIRED_SNIPPETS = [
    "PIT (pitest) mutates JVM bytecode only",
    "Java and Kotlin",
    "Maven or Gradle",
    "Python, Rust, TypeScript, Go, or C",
    "R1–R9 classifier is language-agnostic",
    "root is `<mutations>`",
    "no adapter today",
    "Stryker, mutmut, or cargo-mutants",
    "pytest_flaky_hunt",
    "command_template",
    "any runner that writes JUnit XML",
    "It is not mutation testing",
    "executed: false",
    "K ≥ 2",
    "K ≥ 3 is recommended",
    "Timeouts are never counted as kills",
    "pipeline verdict",
    "`pass`",
    "`warn`",
    "`block`",
    "fork_scan",
    "pit_run",
    "pit_report_parse",
    "flaky_predict",
    "mutant_stability_check",
]


def run_session(messages):
    proc = subprocess.Popen(
        [sys.executable, os.path.join(SRC, "server.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    out, _ = proc.communicate(
        "".join(json.dumps(m) + "\n" for m in messages), timeout=60)
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def source_guide():
    with open(GUIDE_PATH, encoding="utf-8") as fh:
        return fh.read()


class TestUsageGuideStdio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "usage-guide-test", "version": "0"},
            }},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read",
             "params": {"uri": RESOURCE_URI}},
            {"jsonrpc": "2.0", "id": 4, "method": "prompts/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "prompts/get",
             "params": {"name": PROMPT_NAME}},
            {"jsonrpc": "2.0", "id": 6, "method": "resources/read",
             "params": {"uri": "pit-flaky://missing"}},
            {"jsonrpc": "2.0", "id": 7, "method": "prompts/get",
             "params": {"name": "no_such_prompt"}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/list"},
        ]
        cls.resp = {r["id"]: r for r in run_session(msgs)}
        cls.guide = source_guide()

    def test_initialize_returns_guide_as_instructions(self):
        result = self.resp[1]["result"]
        self.assertEqual(result["instructions"], self.guide)
        caps = result["capabilities"]
        self.assertIn("tools", caps)
        self.assertIn("resources", caps)
        self.assertIn("prompts", caps)

    def test_resource_lists_and_returns_same_guide(self):
        resources = self.resp[2]["result"]["resources"]
        self.assertEqual(len(resources), 1)
        self.assertEqual(resources[0]["uri"], RESOURCE_URI)
        self.assertEqual(resources[0]["mimeType"], "text/markdown")
        contents = self.resp[3]["result"]["contents"]
        self.assertEqual(len(contents), 1)
        self.assertEqual(contents[0]["uri"], RESOURCE_URI)
        self.assertEqual(contents[0]["text"], self.guide)
        self.assertEqual(contents[0]["text"], self.resp[1]["result"]["instructions"])

    def test_prompt_lists_and_returns_same_guide(self):
        prompts = self.resp[4]["result"]["prompts"]
        self.assertEqual([p["name"] for p in prompts], [PROMPT_NAME])
        messages = self.resp[5]["result"]["messages"]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["role"], "user")
        self.assertEqual(messages[0]["content"]["type"], "text")
        self.assertEqual(messages[0]["content"]["text"], self.guide)
        self.assertEqual(
            messages[0]["content"]["text"],
            self.resp[1]["result"]["instructions"])

    def test_guide_states_required_usage_facts(self):
        text = self.resp[1]["result"]["instructions"]
        for snippet in REQUIRED_SNIPPETS:
            self.assertIn(snippet, text, snippet)

    def test_unknown_resource_and_prompt_are_errors(self):
        self.assertEqual(self.resp[6]["error"]["code"], -32002)
        self.assertEqual(self.resp[7]["error"]["code"], -32602)

    def test_existing_six_tools_unchanged(self):
        names = [t["name"] for t in self.resp[8]["result"]["tools"]]
        self.assertEqual(names, [
            "pit_run", "pit_report_parse", "flaky_predict",
            "mutant_stability_check", "pytest_flaky_hunt", "fork_scan",
        ])


class TestUsageGuideSource(unittest.TestCase):
    def test_loader_reads_the_markdown_file(self):
        sys.path.insert(0, SRC)
        import guide  # noqa: E402
        self.assertEqual(guide.load_usage_guide(), source_guide())
        self.assertEqual(guide.RESOURCE_URI, RESOURCE_URI)
        self.assertEqual(guide.PROMPT_NAME, PROMPT_NAME)


if __name__ == "__main__":
    unittest.main()
