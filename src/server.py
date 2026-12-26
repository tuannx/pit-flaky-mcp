#!/usr/bin/env python3
"""pit-flaky-mcp — MCP server (stdio, JSON-RPC) exposing deterministic
PIT/flaky analysis tools. Stdlib only; all logic lives in core.py.

Tools: pit_run (run-plan builder; execution honestly marked),
pit_report_parse, flaky_predict, mutant_stability_check, fork_scan,
pytest_flaky_hunt (v0.5: K-run flaky classification for Python suites).

The agent usage guide is served from src/usage_guide.md as
initialize.instructions, resource pit-flaky://usage-guide, and prompt
usage_guide.

Run:  python3 src/server.py        (speaks MCP over stdin/stdout)
Test: python3 -m unittest discover -s tests -v   (from repo root)
"""
import json
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core  # noqa: E402
import guide  # noqa: E402

TOOLS = [
    {
        "name": "pit_run",
        "description": "Build the deterministic PIT run plan (control run + K identical PIT runs) for a Maven/Gradle target. Returns the plan with executed=false; it does not claim any run happened.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_path": {"type": "string"},
                "build": {"type": "string", "enum": ["maven", "gradle"]},
                "target_classes": {"type": "array", "items": {"type": "string"}},
                "target_tests": {"type": "array", "items": {"type": "string"}},
                "runs": {"type": "integer"},
                "timeout_seconds": {"type": "integer"},
            },
            "required": ["repo_path", "build", "target_classes"],
        },
    },
    {
        "name": "pit_report_parse",
        "description": "Parse a PIT (pitest) XML report into structured mutation records and per-status counts.",
        "inputSchema": {
            "type": "object",
            "properties": {"xml": {"type": "string", "description": "PIT XML report content"}},
            "required": ["xml"],
        },
    },
    {
        "name": "flaky_predict",
        "description": "Classify mutant-test pairs from K repeated PIT runs into KILLED_CONFIRMED / SURVIVED_CONFIRMED / FLAKY_SUSPECT / UNKNOWN using deterministic rules (DESIGN.md R1-R9).",
        "inputSchema": {
            "type": "object",
            "properties": {"pairs": {"type": "array", "items": {"type": "object"}}},
            "required": ["pairs"],
        },
    },
    {
        "name": "mutant_stability_check",
        "description": "Per-mutant stability score (modal-outcome frequency / K) plus the deterministic label for one mutant across repeated runs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mutant_id": {"type": "string"},
                "runs": {"type": "array", "items": {"type": "string"}},
                "control_runs": {"type": "array", "items": {"type": "string"}},
                "test": {"type": "string"},
            },
            "required": ["mutant_id", "runs"],
        },
    },
    {
        "name": "pytest_flaky_hunt",
        "description": "Hunt flaky tests in a Python suite: run the target K times in parallel (isolated per-run dirs), parse each run's JUnit XML, and classify every test deterministically as STABLE_PASS / STABLE_FAIL / FLAKY / UNKNOWN (DESIGN.md T1-T9). Requires an interpreter with pytest installed (the 'python' argument; pytest is a target-runtime tool, not a server dependency). A timed-out run labels every test UNKNOWN/RUN_TIMEOUT — a timeout is never evidence.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Test target path or node id passed to pytest"},
                "runs": {"type": "integer", "description": "K repetitions (>= 2)"},
                "timeout_seconds": {"type": "integer"},
                "max_workers": {"type": "integer", "description": "Optional upper bound on concurrent run workers"},
                "python": {"type": "string", "description": "Interpreter with pytest installed (default: the server's own interpreter)"},
                "command_template": {"type": "array", "items": {"type": "string"}, "description": "Advanced: argv template with {target} and {xml} placeholders replacing the pytest command; any runner writing JUnit XML to {xml} in its cwd works"},
                "extra_args": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["target"],
        },
    },
    {
        "name": "fork_scan",
        "description": "Scan fork metadata ({repo, language, build, test_paths}) and report PIT eligibility, ranked deterministically (eligible first, then test-path count, then name).",
        "inputSchema": {
            "type": "object",
            "properties": {"forks": {"type": "array", "items": {"type": "object"}}},
            "required": ["forks"],
        },
    },
]


def call_tool(name, args):
    if name == "pit_run":
        return core.pit_run_plan(
            args["repo_path"], args["build"], args["target_classes"],
            target_tests=args.get("target_tests"),
            runs=args.get("runs", 3),
            timeout_seconds=args.get("timeout_seconds", 1800))
    if name == "pit_report_parse":
        return core.parse_pit_report(args["xml"])
    if name == "flaky_predict":
        return core.flaky_predict(args["pairs"])
    if name == "mutant_stability_check":
        return core.mutant_stability_check(
            args["mutant_id"], args["runs"],
            control_runs=args.get("control_runs"), test=args.get("test", ""))
    if name == "pytest_flaky_hunt":
        return core.pytest_flaky_hunt(
            args["target"], k=args.get("runs", 3),
            python=args.get("python"),
            timeout_seconds=args.get("timeout_seconds", 600),
            max_workers=args.get("max_workers"),
            command_template=args.get("command_template"),
            extra_args=args.get("extra_args"))
    if name == "fork_scan":
        return core.fork_scan(args["forks"])
    raise ValueError(f"unknown tool: {name}")


def _rpc_error(mid, code, message, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": mid, "error": err}


def handle(msg):
    method = msg.get("method", "")
    mid = msg.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {
                "tools": {},
                "resources": {},
                "prompts": {},
            },
            "serverInfo": {"name": "pit-flaky-mcp", "version": "0.5.0"},
            "instructions": guide.load_usage_guide(),
        }}
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params", {})
        try:
            result = call_tool(params.get("name"), params.get("arguments", {}))
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": json.dumps(result)}]}}
        except Exception as e:  # surfaced as MCP tool error, never swallowed
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": f"error: {e}"}], "isError": True}}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "resources": [guide.resource_descriptor()]}}
    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"resourceTemplates": []}}
    if method == "resources/read":
        params = msg.get("params") or {}
        uri = params.get("uri")
        if uri != guide.RESOURCE_URI:
            return _rpc_error(mid, -32002, "Resource not found", {"uri": uri})
        text = guide.load_usage_guide()
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "contents": [{
                "uri": guide.RESOURCE_URI,
                "mimeType": guide.GUIDE_MIME,
                "text": text,
            }]}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "prompts": [guide.prompt_descriptor()]}}
    if method == "prompts/get":
        params = msg.get("params") or {}
        name = params.get("name")
        if name != guide.PROMPT_NAME:
            return _rpc_error(mid, -32602, f"unknown prompt: {name}")
        text = guide.load_usage_guide()
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "description": guide.prompt_descriptor()["description"],
            "messages": [{
                "role": "user",
                "content": {"type": "text", "text": text},
            }],
        }}
    return _rpc_error(mid, -32601, f"method not found: {method}")


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
