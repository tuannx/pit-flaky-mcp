"""Single source of truth for the agent-facing usage guide.

The MCP server returns this exact text from initialize.instructions,
the usage-guide resource, and the usage_guide prompt.
"""
import os

GUIDE_FILENAME = "usage_guide.md"
RESOURCE_URI = "pit-flaky://usage-guide"
RESOURCE_NAME = "usage-guide"
PROMPT_NAME = "usage_guide"
GUIDE_MIME = "text/markdown"


def guide_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), GUIDE_FILENAME)


def load_usage_guide():
    with open(guide_path(), encoding="utf-8") as fh:
        return fh.read()


def resource_descriptor():
    return {
        "uri": RESOURCE_URI,
        "name": RESOURCE_NAME,
        "description": "Agent usage guide for pit-flaky-mcp: axes, tool order, labels, and language limits.",
        "mimeType": GUIDE_MIME,
    }


def prompt_descriptor():
    return {
        "name": PROMPT_NAME,
        "description": "Usage guide for calling pit-flaky-mcp tools correctly.",
    }
