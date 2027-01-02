import asyncio
import os
import time

import pytest
from conftest import error, ok, quota_event, result_event

import claude_cli
from claude_cli import (
    ClaudeAuthError,
    ClaudeCli,
    ClaudeNoOutputError,
    ClaudeTimeoutError,
    ClaudeTransientError,
    ClaudeUsageLimitError,
)

SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}}


def call(fake, *, waits=(0, 0), tools="none", timeout=20.0):
    cli = ClaudeCli(fake.command, retry_waits=waits)
    options = dict(purpose="test", system_prompt="s", model="m", effort="low")
    coroutine = cli.run("the prompt", SCHEMA, tools=tools, timeout=timeout, **options)
    return cli, coroutine


def test_success_returns_output_usage_and_quota(fake_claude):
    fake_claude.will_reply(ok({"answer": "yes"}, five_hour=0.3, weekly=0.4))
    cli, coroutine = call(fake_claude)
    assert asyncio.run(coroutine) == {"answer": "yes"}

    record = cli.records[0]
    assert (record.status, record.cost_usd) == ("ok", 0.02)
    assert (record.input_tokens, record.cached_tokens) == (112, 50)
    assert record.output_tokens == 35
    assert (cli.quota.five_hour_used, cli.quota.weekly_used) == (0.3, 0.4)
    assert fake_claude.calls[0]["prompt"] == "the prompt"


@pytest.mark.parametrize(
    "text",
    [
        "You've hit your session limit · resets 3pm",
        "You've hit your weekly limit · resets Jan 4",
        "You've hit your limit",
        "You've hit your usage limit",
        "Claude AI usage limit reached|1798711200",
        "Credit balance is too low",
    ],
)
def test_usage_limit_stops_without_retry(fake_claude, text):
    fake_claude.will_reply(error(text, 429))
    cli, coroutine = call(fake_claude)
    with pytest.raises(ClaudeUsageLimitError):
        asyncio.run(coroutine)
    assert len(fake_claude.calls) == 1
    assert cli.records[0].status == "usage_limit"


def test_paid_extra_usage_counts_as_a_limit(fake_claude):
    fake_claude.will_reply(ok({"answer": "yes"}, extra=True))
    with pytest.raises(ClaudeUsageLimitError):
        asyncio.run(call(fake_claude)[1])


def test_login_problem_stops_without_retry(fake_claude):
    fake_claude.will_reply(error("Not logged in · Please run /login", 401))
    with pytest.raises(ClaudeAuthError):
        asyncio.run(call(fake_claude)[1])
    assert len(fake_claude.calls) == 1


def test_transient_error_is_retried_then_succeeds(fake_claude):
    busy = error("API Error: Overloaded", 529)
    fake_claude.will_reply(busy, busy, ok({"answer": "yes"}))
    cli, coroutine = call(fake_claude)
    assert asyncio.run(coroutine) == {"answer": "yes"}
    assert [record.status for record in cli.records] == ["transient", "transient", "ok"]


def test_transient_error_gives_up_after_two_retries(fake_claude):
    fake_claude.will_reply(error("API Error: Overloaded", 529))
    with pytest.raises(ClaudeTransientError):
        asyncio.run(call(fake_claude)[1])
    assert len(fake_claude.calls) == 3


def test_plain_rate_limit_is_transient(fake_claude):
    fake_claude.will_reply(error("API Error: Too many requests", 429))
    with pytest.raises(ClaudeTransientError):
        asyncio.run(call(fake_claude, waits=())[1])


def test_missing_structured_output(fake_claude):
    fake_claude.will_reply({"events": [result_event(result="I can't help with that")]})
    with pytest.raises(ClaudeNoOutputError):
        asyncio.run(call(fake_claude, waits=())[1])


@pytest.mark.parametrize(
    "reply",
    [{"stderr": "boom", "exit": 1}, {"events": [quota_event()]}, {"events": ["odd"]}],
)
def test_no_result_event(fake_claude, reply):
    fake_claude.will_reply(reply)
    with pytest.raises(ClaudeTransientError):
        asyncio.run(call(fake_claude, waits=())[1])


def test_timeout_stops_the_process(fake_claude):
    fake_claude.will_reply({"sleep": 30, **ok({"answer": "late"})})
    cli, coroutine = call(fake_claude, waits=(), timeout=1.0)
    start = time.monotonic()
    with pytest.raises(ClaudeTimeoutError):
        asyncio.run(coroutine)
    assert time.monotonic() - start < 10
    assert cli.records[0].status == "timeout"


def test_errors_do_not_print_model_text(fake_claude):
    fake_claude.will_reply(error("private forecast 42%", 500))
    with pytest.raises(ClaudeTransientError) as caught:
        asyncio.run(call(fake_claude, waits=())[1])
    assert "42" not in str(caught.value)
    assert "42" in caught.value.detail


def test_model_gets_no_secrets_and_an_empty_folder(fake_claude, monkeypatch):
    secrets = ["METACULUS_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"]
    secrets += ["GITHUB_TOKEN", "OPENROUTER_API_KEY", "ASKNEWS_SECRET"]
    for name in secrets:
        monkeypatch.setenv(name, "hidden")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "login")
    fake_claude.will_reply(ok({"answer": "yes"}))
    asyncio.run(call(fake_claude)[1])

    made = fake_claude.calls[0]
    assert not set(secrets) & set(made["env"])
    assert made["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "login"
    assert made["env"]["PATH"] == os.environ["PATH"]
    assert made["files"] == []
    assert made["cwd"] != os.getcwd()


@pytest.mark.parametrize(
    "tools, built_in, allowed",
    [
        ("none", "", None),
        ("web", "WebSearch,WebFetch", "WebSearch,WebFetch"),
        ("pages", "WebSearch", "WebSearch,mcp__pages__read_page"),
    ],
)
def test_tools_are_limited(fake_claude, tools, built_in, allowed):
    fake_claude.will_reply(ok({"answer": "yes"}))
    asyncio.run(call(fake_claude, tools=tools)[1])
    args = fake_claude.calls[0]["args"]
    assert args[args.index("--tools") + 1] == built_in
    assert ("--allowedTools" in args) is bool(allowed)
    if allowed:
        assert args[args.index("--allowedTools") + 1] == allowed
    # Full pages need a tool server, which safe mode would switch off.
    assert ("--safe-mode" in args) is (tools != "pages")
    assert ("--restricted" in args) is (tools == "pages")
    assert ("--mcp-config" in args) is (tools == "pages")
    assert "--strict-mcp-config" in args
    assert "--bare" not in args
    assert not any("dangerously" in arg for arg in args)


@pytest.mark.parametrize("site", ["metaculus.com", "polymarket.com", "kalshi.com"])
def test_blocked_sites_are_blocked_with_their_subdomains(fake_claude, site):
    fake_claude.will_reply(ok({"answer": "yes"}))
    asyncio.run(call(fake_claude, tools="web")[1])
    args = fake_claude.calls[0]["args"]
    rules = args[args.index("--disallowedTools") + 1].split(",")
    assert f"WebFetch(domain:{site})" in rules
    assert f"WebFetch(domain:*.{site})" in rules


def test_searches_and_opened_pages_are_counted(fake_claude):
    def used(number, name, failed=False):
        ask = {"type": "tool_use", "id": str(number), "name": name}
        result = {"type": "tool_result", "tool_use_id": str(number), "is_error": failed}
        return [
            {"type": "assistant", "message": {"content": [ask]}},
            {"type": "user", "message": {"content": [result]}},
        ]

    reply = ok({"answer": "yes"})
    reply["events"] = [
        *used(1, "WebSearch"),
        *used(2, "mcp__pages__read_page"),
        *used(3, "WebFetch"),
        *used(4, "WebFetch", failed=True),
        {"type": "user", "message": {"content": "plain text"}},
        *reply["events"],
    ]
    fake_claude.will_reply(reply)
    cli, coroutine = call(fake_claude, tools="pages")
    asyncio.run(coroutine)
    assert (cli.records[0].searches, cli.records[0].pages) == (1, 2)


def test_safe_environment_keeps_ordinary_settings():
    kept = claude_cli.safe_environment({"HTTPS_PROXY": "p", "HOME": "h", "MY_KEY": "x"})
    assert kept == {"HTTPS_PROXY": "p", "HOME": "h"}
