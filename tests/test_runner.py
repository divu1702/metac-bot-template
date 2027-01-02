import dataclasses
import json
import logging
import time
from datetime import datetime, timedelta, timezone

import pytest
import requests
from conftest import error, ok
from test_claude_bot import BRIEF, GOOD, forecast_reply
from try_invented import invented_questions

import ledger as status
import main
from bot_config import load_config, with_switches
from claude_cli import ClaudeAuthError, ClaudeCli, Quota
from ledger import Entry, Ledger
from runner import (
    PostingClient,
    Runner,
    Task,
    find_tasks,
    make_plan,
    read_back,
    summarise,
)

CONFIG = load_config()
SECRET_PHRASE = "A long enough explanation"
LIMIT = error("You've hit your weekly limit · resets Jan 4", 429)
WEEK_END = time.time() + 3 * 24 * 3600


def question(number=1, hours=3.0, kind="binary", done=False):
    return invented_questions()[kind].model_copy(
        update={
            "id_of_question": number,
            "id_of_post": number + 1000,
            "close_time": datetime.now(timezone.utc) + timedelta(hours=hours),
            "already_forecasted": done,
        }
    )


class Response(requests.Response):
    def __init__(self, code):
        super().__init__()
        self.status_code = code
        self._content = b"{}"
        self.url = "https://www.metaculus.com/api/"
        self.reason = "test"


@pytest.fixture
def site(monkeypatch):
    """Records what would be sent to Metaculus. `refuse` maps a URL part to a status."""

    class Site:
        sent: list = []
        refuse: dict = {}

    Site.sent, Site.refuse = [], {}

    def post(url, json=None, **_):
        for part, code in Site.refuse.items():
            if part in url:
                return Response(code)
        Site.sent.append((url.split("/api/")[1], json))
        return Response(201)

    def no_reading(*_, **__):
        raise AssertionError("tests must not read from the network")

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", no_reading)
    return Site


@pytest.fixture
def client(monkeypatch):
    made = PostingClient(sleep_seconds_between_requests=0, sleep_jitter_seconds=0)
    made.lists = {}
    made.get_all_open_questions_from_tournament = lambda key: made.lists.get(key, [])
    return made


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "state" / "usage.jsonl")


def make_runner(fake, client, ledger, publish=True, **script):
    replies = {
        "other": [ok({"ok": True})],
        "research": [ok(BRIEF)],
        "forecast": [forecast_reply(GOOD["binary"])],
    }
    fake.will_reply_by_purpose(**{**replies, **script})
    cli = ClaudeCli(fake.command, retry_waits=())
    return Runner(CONFIG, client, cli, ledger, publish=publish)


def tasks(*questions, tournament="minibench"):
    return [Task(q, tournament) for q in questions]


def test_posts_the_forecast_and_then_the_comment(fake_claude, client, ledger, site):
    entries = make_runner(fake_claude, client, ledger).run(tasks(question(7)))
    assert [entry.status for entry in entries] == [status.POSTED]

    (forecast_url, forecast), (comment_url, comment) = site.sent
    assert forecast_url == "questions/forecast/"
    assert forecast[0]["question"] == 7
    assert forecast[0]["probability_yes"] == 0.3
    assert comment_url == "comments/create/"
    assert comment["on_post"] == 1007
    assert SECRET_PHRASE in comment["text"]
    assert comment["is_private"] and comment["included_forecast"]


def test_dry_run_posts_nothing(fake_claude, client, ledger, site):
    runner = make_runner(fake_claude, client, ledger, publish=False)
    assert runner.run(tasks(question()))[0].status == status.DRY_RUN
    assert site.sent == []


@pytest.mark.parametrize("kind", GOOD)
def test_every_type_can_be_posted(fake_claude, client, ledger, site, kind):
    reply = [forecast_reply(GOOD[kind])]
    runner = make_runner(fake_claude, client, ledger, forecast=reply)
    assert runner.run(tasks(question(kind=kind)))[0].status == status.POSTED
    json.dumps(site.sent, allow_nan=False)


def test_limit_part_way_posts_nothing_and_stops(fake_claude, client, ledger, site):
    good = forecast_reply(GOOD["binary"])
    runner = make_runner(fake_claude, client, ledger, forecast=[good, good, LIMIT])
    entries = runner.run(tasks(question(1), question(2)))
    assert [entry.status for entry in entries] == [status.UNFINISHED]
    assert site.sent == []
    assert ledger.failures(1, time.time()) == 0  # so the next run tries it again


def test_limit_before_starting_is_a_clean_stop(fake_claude, client, ledger, site):
    runner = make_runner(fake_claude, client, ledger, other=[LIMIT])
    assert runner.run(tasks(question())) == []
    assert fake_claude.count("research") == 0


def test_login_problem_is_loud(fake_claude, client, ledger, site):
    bad_login = [error("Please run /login", 401)]
    with pytest.raises(ClaudeAuthError):
        make_runner(fake_claude, client, ledger, other=bad_login).run(tasks(question()))


def test_nothing_waiting_makes_no_calls(fake_claude, client, ledger):
    assert make_runner(fake_claude, client, ledger).run([]) == []
    assert fake_claude.calls == []


def test_bad_answers_post_nothing(fake_claude, client, ledger, site):
    bad = [forecast_reply({"probability": 50})]
    runner = make_runner(fake_claude, client, ledger, forecast=bad)
    assert runner.run(tasks(question()))[0].status == status.FAILED
    assert site.sent == []


def test_a_question_that_keeps_failing_is_left_alone(fake_claude, client, ledger, site):
    bad = [forecast_reply({"probability": 50})]
    for _ in range(4):
        make_runner(fake_claude, client, ledger, forecast=bad).run(tasks(question()))
    assert len(ledger.entries) == CONFIG.limits.attempts_per_question


def test_a_failed_comment_is_retried_without_a_new_forecast(
    fake_claude, client, ledger, site, monkeypatch
):
    site.refuse = {"comments": 400}
    runner = make_runner(fake_claude, client, ledger)
    monkeypatch.setattr("runner.time.sleep", lambda _: site.refuse.clear())
    assert runner.run(tasks(question(5)))[0].status == status.POSTED
    assert [url for url, _ in site.sent] == ["questions/forecast/", "comments/create/"]


def test_a_comment_that_never_posts_is_loud_and_not_redone(
    fake_claude, client, ledger, site, monkeypatch
):
    site.refuse = {"comments": 400}
    monkeypatch.setattr("runner.time.sleep", lambda _: None)
    entries = make_runner(fake_claude, client, ledger).run(tasks(question(5)))
    assert entries[0].status == status.COMMENT_MISSING
    client.lists = {"minibench": [question(5)]}  # as if the site forgot the forecast
    assert find_tasks(client, CONFIG, ["minibench"], ledger) == []


def test_both_branches_of_a_conditional_are_posted_if_a_comment_fails(
    fake_claude, client, ledger, site, monkeypatch
):
    site.refuse = {"comments": 400}
    monkeypatch.setattr("runner.time.sleep", lambda _: site.refuse.clear())
    reply = [forecast_reply(GOOD["conditional"])]
    runner = make_runner(fake_claude, client, ledger, forecast=reply)
    runner.run(tasks(question(kind="conditional")))
    urls = [url for url, _ in site.sent]
    assert urls.count("questions/forecast/") == urls.count("comments/create/") == 2


def test_no_login_header_without_a_token():
    assert "Authorization" in PostingClient(token="abc")._get_auth_headers()["headers"]
    headers = PostingClient(token="none")._get_auth_headers()["headers"]
    assert "Authorization" not in headers


def test_question_that_closes_meanwhile_is_not_posted(
    fake_claude, client, ledger, site
):
    runner = make_runner(fake_claude, client, ledger)
    closing = question(hours=0.0005)  # about two seconds
    slow = {"sleep": 2.5, **forecast_reply(GOOD["binary"])}
    fake_claude.will_reply_by_purpose([ok(BRIEF)], [slow], [ok({"ok": True})])
    entries = runner.run(tasks(closing))
    assert site.sent == []
    assert [entry.error for entry in entries] in ([], ["QuestionClosed"])


def test_the_public_log_never_shows_a_forecast(
    fake_claude, client, ledger, site, caplog, capfd
):
    caplog.set_level(logging.DEBUG)
    good, bad = forecast_reply(GOOD["binary"]), forecast_reply({"probability": 55.5})
    runner = make_runner(fake_claude, client, ledger, forecast=[good, bad])
    entries = runner.run(tasks(question(1), question(2)))
    print(summarise(entries, ledger, runner.cli))

    seen = caplog.text + "".join(capfd.readouterr()) + ledger.path.read_text()
    assert "Question 1" in seen
    for private in (SECRET_PHRASE, "55.5", "0.3,", "30.0%", "Oslo", "a.example"):
        assert private not in seen


def test_order_and_filtering(client, ledger):
    client.lists = {
        CONFIG.tournaments.main: [
            question(1, 9),
            question(2, 1),
            question(3, done=True),
        ],
        "minibench": [question(4, 0.5), question(2, 1), question(5, hours=-1)],
    }
    found = find_tasks(client, CONFIG, ["main", "minibench"], ledger)
    assert [(t.question.id_of_question, t.tournament) for t in found] == [
        (2, "main"),
        (1, "main"),
        (4, "minibench"),
    ]


def entry(number=1, ago=0.0, result=status.POSTED, before=None, after=None, tokens=9):
    return Entry(
        time=time.time() - ago,
        question_id=number,
        post_id=number,
        question_type="binary",
        tournament="minibench",
        status=result,
        output_tokens=tokens,
        weekly_before=before,
        weekly_after=after,
        weekly_resets_at=WEEK_END,
    )


def plan(ledger, tournament="minibench", quota=None):
    cli = ClaudeCli(["unused"])
    cli.quota = quota
    task = Task(question(99), tournament)
    return make_plan(task, CONFIG, ledger, cli, time.time())


def test_daily_cap(ledger):
    for number in range(CONFIG.limits.daily_questions - 1):
        ledger.add(entry(number))
    ledger.add(entry(50, ago=25 * 3600))  # yesterday does not count
    ledger.add(entry(51, tokens=0))  # neither does one that used nothing
    assert plan(ledger).forecast_calls == 3
    ledger.add(entry(52))
    assert plan(ledger).stop


@pytest.mark.parametrize(
    "bot_use, minibench, main_season, stop",
    [(0.10, 3, 3, False), (0.36, 0, 3, False), (0.43, 0, 1, False), (0.5, 0, 0, True)],
)
def test_quota_is_cut_in_the_agreed_order(
    ledger, bot_use, minibench, main_season, stop
):
    ledger.add(entry(before=0.1, after=0.1 + bot_use))
    assert plan(ledger, "minibench").forecast_calls == minibench
    assert plan(ledger, "main").forecast_calls == main_season
    assert plan(ledger, "main").stop is stop


def test_last_weeks_use_does_not_count(ledger):
    old = dataclasses.replace(entry(before=0.0, after=0.9), weekly_resets_at=1.0)
    ledger.add(old)
    assert plan(ledger).forecast_calls == 3


@pytest.mark.parametrize("five_hour, weekly", [(0.86, 0.1), (0.1, 0.91)])
def test_stops_when_the_shared_limits_are_nearly_full(ledger, five_hour, weekly):
    assert plan(ledger, quota=Quota(five_hour, weekly, WEEK_END, False)).stop


@pytest.mark.parametrize("five_hour, passes", [(0.3, 2), (0.7, 1)])
def test_research_gets_lighter_as_the_five_hour_limit_fills(
    fake_claude, client, ledger, site, five_hour, passes
):
    good = forecast_reply(GOOD["binary"])
    probe = ok({"ok": True}, five_hour=five_hour)
    runner = make_runner(fake_claude, client, ledger, forecast=[good], other=[probe])
    runner.config = with_switches(CONFIG, ["double_research", "spread_forecasts"])
    entries = runner.run(tasks(question()))
    assert entries[0].status == status.POSTED
    assert fake_claude.count("research") == passes
    assert fake_claude.count("forecast") == 3
    assert entries[0].five_hour_before == five_hour


def test_ledger_survives_a_cut_off_line(ledger):
    ledger.add(entry(1))
    with ledger.path.open("a") as file:
        file.write('{"time": 1, "quest\n[1]\n')
    ledger.add(entry(2))
    assert [e.question_id for e in Ledger(ledger.path).entries] == [1, 2]


@pytest.mark.parametrize(
    "arguments",
    [
        ["--mode", "tournament"],
        ["--mode", "tournament", "--dry-run"],
        ["--mode", "tournament", "--publish", "--reforecast"],
        ["--mode", "tournament", "--publish", "--switches", "none"],
        ["--publish", "--dry-run"],
    ],
)
def test_risky_commands_are_refused(arguments):
    with pytest.raises(SystemExit):
        main.parse_arguments(arguments)


def test_the_default_posts_nothing():
    args = main.parse_arguments([])
    assert args.mode == "test_questions" and not args.publish


def answered(number, forecasts=1, neighbours=()):
    """`neighbours` are the forecast counts of the other questions on the same page."""
    made = question(number, done=True)
    counts = [forecasts, *neighbours]
    histories = [{"history": [{"start_time": 0}] * count} for count in counts]
    on_page = [{"my_forecasts": history} for history in histories]
    made.api_json = {"question": on_page[0]}
    if neighbours:
        made.api_json["group_of_questions"] = {"questions": on_page}
    return made


def test_read_back_reports_only_what_is_wrong(client, caplog):
    client.get_current_user_id = lambda: 5
    client.count_own_comments = lambda post, user: {1002: 0, 1010: 2}.get(post, 1)
    # Question 10 shares its page with an answered question that may have closed since,
    # and with one that was never answered.
    fine = [answered(1), answered(10, neighbours=[1, 0])]
    no_comment, twice = answered(2), answered(3, forecasts=2)
    with caplog.at_level(logging.INFO, "bot"):
        wrong = read_back(client, [*fine, no_comment, twice, question(4)])
    assert [line.split(":")[0] for line in wrong] == ["Question 2", "Question 3"]
    assert "4 of 5 open questions are answered" in caplog.text


def test_read_back_allows_a_second_forecast_in_the_testing_area(client):
    client.get_current_user_id = lambda: 5
    client.count_own_comments = lambda post, user: {1001: 2, 1002: 1}[post]
    twice, comment_missing = answered(1, forecasts=2), answered(2, forecasts=2)
    wrong = read_back(client, [twice, comment_missing], only_once=False)
    assert [line.split(":")[0] for line in wrong] == ["Question 2"]


def test_only_this_accounts_comments_are_counted(client, monkeypatch):
    asked = {}

    def get(url, params=None, **_):
        asked.update(params, url=url)
        reply = Response(200)
        authors = [{"author": {"id": number}} for number in (5, 6, 5)]
        reply._content = json.dumps({"results": authors}).encode()
        return reply

    monkeypatch.setattr(requests, "get", get)
    assert client.count_own_comments(1007, 5) == 2
    assert (asked["post"], asked["author"]) == (1007, 5)
    assert asked["is_private"] == "true" and asked["url"].endswith("/api/comments/")
