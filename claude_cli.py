"""
Runs one `claude -p` call on the owner's Claude plan and returns structured data.

Everything the bot asks an AI to do goes through ClaudeCli.run(). It never uses a
paid API key, and it gives the model no access to secrets, files or a shell,
because question text and web pages are untrusted input.

str() of every error raised here is safe to print in a public log. Anything that
could contain model output or question text is kept in `.detail` instead.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from page_reader import BLOCKED_SITES

logger = logging.getLogger(__name__)

_SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|KEY", re.IGNORECASE)
_USAGE_LIMIT_TEXT = re.compile(
    r"hit your [\w\s.-]{0,40}limit|usage limit reached|out of (?:extra )?usage"
    r"|credit balance is too low|requires usage credits",
    re.IGNORECASE,
)

# What a call may use. "web" is Claude Code's own search and page tools, where a helper
# model summarises each page. "pages" is search plus page_reader.py, which gives the
# page's full text.
Tools = Literal["none", "web", "pages"]
_WEB_TOOLS = "WebSearch,WebFetch"
_READ_PAGE = "mcp__pages__read_page"
_PAGE_SERVER = {
    "mcpServers": {
        "pages": {
            "command": sys.executable,
            "args": [str(Path(__file__).with_name("page_reader.py"))],
        }
    }
}
# "domain:x.com" alone does not cover www.x.com.
_BLOCKED_FETCHES = ",".join(
    f"WebFetch(domain:{site}),WebFetch(domain:*.{site})" for site in BLOCKED_SITES
)


class ClaudeError(Exception):
    kind = "error"
    retryable = False

    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


class ClaudeUsageLimitError(ClaudeError):
    """The plan's limit is reached. Stop the run; do not retry."""

    kind = "usage_limit"


class ClaudeAuthError(ClaudeError):
    """Not logged in, or the token is no longer valid."""

    kind = "auth"


class ClaudeTimeoutError(ClaudeError):
    kind = "timeout"
    retryable = True


class ClaudeTransientError(ClaudeError):
    """API error, crash or unreadable output. Usually gone on a second try."""

    kind = "transient"
    retryable = True


class ClaudeNoOutputError(ClaudeError):
    """The call finished but gave no structured output, e.g. Claude declined."""

    kind = "no_output"
    retryable = True


@dataclass(frozen=True)
class Quota:
    """How full the plan's shared limits are, from 0 to 1. None means unknown."""

    five_hour_used: float | None
    weekly_used: float | None
    weekly_resets_at: float | None
    using_paid_extra: bool


@dataclass(frozen=True)
class CallRecord:
    purpose: str
    status: str
    seconds: float
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0  # An estimate at API prices. The plan is not billed.
    searches: int = 0
    pages: int = 0  # pages opened successfully


class ClaudeCli:
    def __init__(
        self,
        command: Sequence[str] = ("claude",),
        retry_waits: Sequence[float] = (15, 60),
    ) -> None:
        self._command = list(command)
        self._retry_waits = list(retry_waits)
        self.records: list[CallRecord] = []
        self.quota: Quota | None = None

    async def run(
        self,
        prompt: str,
        schema: Mapping[str, Any],
        *,
        purpose: str,
        system_prompt: str,
        model: str,
        effort: str,
        timeout: float,
        tools: Tools = "none",
    ) -> dict[str, Any]:
        """Returns the structured output, or raises a ClaudeError."""
        args = self._build_args(schema, system_prompt, model, effort, tools)
        for wait in [*self._retry_waits, None]:
            try:
                return await self._run_once(args, prompt, purpose, timeout)
            except ClaudeError as error:
                if not error.retryable or wait is None:
                    raise
                logger.warning(f"{purpose} call: {error}. Trying again in {wait}s.")
                await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    async def check_quota(self, model: str) -> None:
        """A tiny call that proves the login works and updates `quota`."""
        await self.run(
            "Set ok to true.",
            {
                "type": "object",
                "properties": {"ok": {"type": "boolean"}},
                "required": ["ok"],
            },
            purpose="probe",
            system_prompt="Reply with the structured output only.",
            model=model,
            effort="low",
            timeout=120,
        )

    def _build_args(
        self,
        schema: Mapping[str, Any],
        system_prompt: str,
        model: str,
        effort: str,
        tools: Tools,
    ) -> list[str]:
        # stream-json carries the same final result as json, plus an event that
        # says how full the plan's five-hour and weekly limits are.
        args = [
            *self._command,
            "-p",
            *("--model", model),
            *("--effort", effort),
            *("--system-prompt", system_prompt),
            *("--output-format", "stream-json", "--verbose"),
            *("--json-schema", json.dumps(schema)),
            *("--permission-prompts", "none"),
            "--strict-mcp-config",
            "--no-session-persistence",
        ]
        if tools == "none":
            return [*args, "--safe-mode", "--tools", ""]
        if tools == "web":
            args += ["--safe-mode", "--tools", _WEB_TOOLS, "--allowedTools", _WEB_TOOLS]
            return [*args, "--disallowedTools", _BLOCKED_FETCHES]
        # Safe mode would switch the page reader off, so this uses restricted mode and
        # loads no settings. Search and the page reader are then the only tools.
        return [
            *args,
            "--restricted",
            "--disable-slash-commands",
            *("--setting-sources", ""),
            *("--mcp-config", json.dumps(_PAGE_SERVER)),
            *("--tools", "WebSearch"),
            *("--allowedTools", f"WebSearch,{_READ_PAGE}"),
        ]

    async def _run_once(
        self, args: list[str], prompt: str, purpose: str, timeout: float
    ) -> dict[str, Any]:
        start = time.monotonic()
        result: dict[str, Any] = {}
        used: Counter[str] = Counter()
        status = "ok"
        try:
            stdout, stderr, exit_code = await self._execute(args, prompt, timeout)
            result, quota, used = _read_events(stdout)
            self.quota = quota or self.quota
            return _extract_output(result, quota, stderr, exit_code)
        except ClaudeError as error:
            status = error.kind
            raise
        finally:
            self.records.append(
                _make_record(result, used, purpose, status, time.monotonic() - start)
            )

    async def _execute(
        self, args: list[str], prompt: str, timeout: float
    ) -> tuple[str, str, int]:
        with tempfile.TemporaryDirectory(prefix="claude-call-") as empty_folder:
            process = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=empty_folder,
                env=safe_environment(os.environ),
                start_new_session=True,  # so a timeout also stops any helpers
            )
            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(prompt.encode()), timeout
                )
            except asyncio.TimeoutError:
                raise ClaudeTimeoutError(f"no answer within {timeout:.0f}s") from None
            finally:
                if process.returncode is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
        assert process.returncode is not None
        return (
            stdout.decode(errors="replace"),
            stderr.decode(errors="replace"),
            process.returncode,
        )


def safe_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """
    Drops every secret except the Claude login. This also keeps the call on the
    plan, since an Anthropic API key would take priority over the login.
    """
    return {
        name: value
        for name, value in environment.items()
        if name.startswith("CLAUDE_") or not _SECRET_NAME.search(name)
    }


def _read_events(stdout: str) -> tuple[dict[str, Any], Quota | None, Counter[str]]:
    """The final result, the latest quota, and how often each tool worked."""
    result: dict[str, Any] = {}
    quota: Quota | None = None
    asked: dict[str, str] = {}
    used: Counter[str] = Counter()
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "result":
            result = event
        elif event.get("type") == "rate_limit_event":
            quota = _read_quota(event.get("rate_limit_info") or {})
        for block in _content_blocks(event):
            if block.get("type") == "tool_use":
                asked[str(block.get("id"))] = str(block.get("name"))
            elif block.get("type") == "tool_result" and not block.get("is_error"):
                used[asked.get(str(block.get("tool_use_id")), "")] += 1
    return result, quota, used


def _content_blocks(event: dict[str, Any]) -> list[dict[str, Any]]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def _read_quota(info: dict[str, Any]) -> Quota:
    windows = info.get("unifiedWindows") or {}
    five_hour = windows.get("five_hour") or {}
    weekly = windows.get("seven_day") or {}
    return Quota(
        five_hour_used=five_hour.get("utilization"),
        weekly_used=weekly.get("utilization"),
        weekly_resets_at=weekly.get("resetsAt"),
        using_paid_extra=bool(info.get("isUsingOverage")),
    )


def _extract_output(
    result: dict[str, Any], quota: Quota | None, stderr: str, exit_code: int
) -> dict[str, Any]:
    if not result:
        raise ClaudeTransientError(f"no result (exit code {exit_code})", stderr)

    # `subtype` can say "success" on a failure, so only is_error counts.
    if result.get("is_error"):
        text = str(result.get("result") or "")
        code = result.get("api_error_status")
        if _USAGE_LIMIT_TEXT.search(text):
            raise ClaudeUsageLimitError("the plan's usage limit is reached", text)
        if code in (401, 403) or "/login" in text:
            raise ClaudeAuthError(f"the Claude login was refused (HTTP {code})", text)
        raise ClaudeTransientError(f"API error (HTTP {code})", text)

    if quota is not None and quota.using_paid_extra:
        raise ClaudeUsageLimitError("the plan's limit is used up; paid usage is on")

    output = result.get("structured_output")
    if not isinstance(output, dict):
        raise ClaudeNoOutputError(
            "no structured output", str(result.get("result") or "")
        )
    return output


def _make_record(
    result: dict[str, Any],
    used: Counter[str],
    purpose: str,
    status: str,
    seconds: float,
) -> CallRecord:
    # modelUsage also counts the small helper model that web search uses.
    models = (result.get("modelUsage") or {}).values()

    def total(field: str) -> int:
        return sum(int(model.get(field) or 0) for model in models)

    return CallRecord(
        purpose=purpose,
        status=status,
        seconds=round(seconds, 1),
        input_tokens=total("inputTokens") + total("cacheCreationInputTokens"),
        cached_tokens=total("cacheReadInputTokens"),
        output_tokens=total("outputTokens"),
        cost_usd=float(result.get("total_cost_usd") or 0),
        searches=used["WebSearch"],
        pages=used["WebFetch"] + used[_READ_PAGE],
    )
