import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
os.environ["METACULUS_TOKEN"] = "not-a-real-token"  # tests never reach the network

FAKE_CLAUDE = '''
import json, os, sys, time
folder = os.path.dirname(os.path.abspath(__file__))
prompt = sys.stdin.read()
schema = sys.argv[sys.argv.index("--json-schema") + 1]
purpose = ("research" if "base_rates" in schema else
           "forecast" if "reasoning" in schema else "other")
with open(os.path.join(folder, "calls.jsonl"), "a") as f:
    f.write(json.dumps({"args": sys.argv[1:], "prompt": prompt, "env": dict(os.environ),
                        "cwd": os.getcwd(), "files": os.listdir("."),
                        "purpose": purpose}) + "\\n")
log = open(os.path.join(folder, "calls.jsonl")).read().splitlines()
number = sum(json.loads(line)["purpose"] == purpose for line in log)
replies = json.load(open(os.path.join(folder, "replies.json")))[purpose]
reply = replies[min(number, len(replies)) - 1]
time.sleep(reply.get("sleep", 0))
for event in reply.get("events", []):
    print(json.dumps(event), flush=True)
sys.stderr.write(reply.get("stderr", ""))
sys.exit(reply.get("exit", 0))
'''


class FakeClaude:
    """A stand-in `claude` command that replays scripted replies, last one repeating."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.script = folder / "fake_claude.py"
        self.script.write_text(FAKE_CLAUDE)

    @property
    def command(self) -> list[str]:
        return [sys.executable, str(self.script)]

    def will_reply(self, *replies: dict) -> None:
        """Scripts the calls that are neither research nor forecasts."""
        self.will_reply_by_purpose(other=replies)

    def will_reply_by_purpose(self, research=(), forecast=(), other=()) -> None:
        scripted = {"research": research, "forecast": forecast, "other": other}
        (self.folder / "replies.json").write_text(json.dumps(scripted))

    def count(self, purpose: str) -> int:
        return sum(call["purpose"] == purpose for call in self.calls)

    @property
    def calls(self) -> list[dict]:
        log = self.folder / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]


@pytest.fixture
def fake_claude(tmp_path: Path) -> FakeClaude:
    return FakeClaude(tmp_path)


def result_event(**fields) -> dict:
    # Copied from the shape of a real result; note subtype stays "success".
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "total_cost_usd": 0.02,
        "modelUsage": {
            "main": {
                "inputTokens": 2,
                "cacheCreationInputTokens": 100,
                "cacheReadInputTokens": 50,
                "outputTokens": 30,
            },
            "search-helper": {"inputTokens": 10, "outputTokens": 5},
        },
        **fields,
    }


def quota_event(five_hour=0.1, weekly=0.2, resets_at=2_000_000_000, extra=False):
    return {
        "type": "rate_limit_event",
        "rate_limit_info": {
            "status": "allowed",
            "isUsingOverage": extra,
            "unifiedWindows": {
                "five_hour": {"utilization": five_hour, "resetsAt": 1},
                "seven_day": {"utilization": weekly, "resetsAt": resets_at},
            },
        },
    }


def ok(output: dict, **quota) -> dict:
    return {"events": [quota_event(**quota), result_event(structured_output=output)]}


def error(text: str, status=None) -> dict:
    return {
        "events": [result_event(is_error=True, result=text, api_error_status=status)],
        "exit": 1,
    }
