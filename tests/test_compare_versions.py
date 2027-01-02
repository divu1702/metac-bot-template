import asyncio
import copy
import json

import pytest
from conftest import error, ok
from test_claude_bot import BRIEF, NUMBERS, REASONING

import compare_versions as compare
from bot_config import load_config
from claude_bot import describe_question
from ledger import Ledger

NOW = compare._timestamp("2027-01-02T12:00:00Z")
CROWD = 0.8642  # easy to spot if it ever leaks


def make_post(number=1, kind="binary", values=None, **changes):
    question = {
        "id": number,
        "title": f"Will event {number} happen?",
        "type": kind,
        "status": "open",
        "description": "Background.",
        "resolution_criteria": "As reported.",
        "fine_print": "",
        "created_at": "2026-12-01T00:00:00Z",
        "open_time": "2026-12-01T00:00:00Z",
        "scheduled_close_time": "2027-06-01T00:00:00Z",
        "scheduled_resolve_time": "2027-06-01T00:00:00Z",
        "cp_reveal_time": "2026-12-02T00:00:00Z",
        "actual_close_time": None,
        "actual_resolve_time": None,
        "resolution": None,
        "options": ["Red", "Blue"] if kind == "multiple_choice" else None,
        "possibilities": {"type": kind},
        "scaling": {"range_min": 0, "range_max": 20, "zero_point": None},
        "open_lower_bound": True,
        "open_upper_bound": True,
        "unit": "",
        "group_variable": "",
        "question_weight": 1,
        "include_bots_in_aggregates": False,
        "default_aggregation_method": "recency_weighted",
        "aggregations": {
            "recency_weighted": {
                "history": [],
                "latest": {
                    "forecaster_count": 77,
                    "centers": [CROWD],
                    "forecast_values": values or [round(1 - CROWD, 4), CROWD],
                },
            }
        },
    }
    return {
        "id": 1000 + number,
        "title": question["title"],
        "status": "open",
        "nr_forecasters": 77,
        "forecasts_count": 4321,
        "created_at": "2026-12-01T00:00:00Z",
        "published_at": "2026-12-01T00:00:00Z",
        "scheduled_close_time": question["scheduled_close_time"],
        "scheduled_resolve_time": question["scheduled_resolve_time"],
        "projects": {"default_project": {"id": 1, "type": "site_main"}, "category": []},
        "question": {**question, **changes},
    }


def test_an_ordinary_open_question_is_usable():
    assert compare.usable(make_post(), set(), NOW)


@pytest.mark.parametrize("project", ["tournament", "question_series", "community"])
def test_questions_in_any_tournament_are_left_out(project):
    post = make_post()
    post["projects"][project] = [{"id": 5}]
    assert not compare.usable(post, set(), NOW)

    post = make_post()
    post["projects"]["default_project"]["type"] = project
    assert not compare.usable(post, set(), NOW)


def test_a_copy_of_a_tournament_question_is_left_out():
    titles = {compare._plain("Will EVENT 1 happen")}
    assert not compare.usable(make_post(), titles, NOW)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "closed"},
        {"type": "conditional"},
        {"scheduled_close_time": "2027-01-03T00:00:00Z"},
    ],
)
def test_unsuitable_questions_are_left_out(changes):
    assert not compare.usable(make_post(**changes), set(), NOW)


def test_a_hidden_or_tiny_crowd_is_not_used():
    question = make_post()["question"]
    assert compare.crowd_forecast(question) == [round(1 - CROWD, 4), CROWD]
    small = copy.deepcopy(question)
    small["aggregations"]["recency_weighted"]["latest"]["forecaster_count"] = 3
    hidden = copy.deepcopy(question)
    hidden["aggregations"]["recency_weighted"]["latest"] = None
    assert compare.crowd_forecast(small) is None
    assert compare.crowd_forecast(hidden) is None


def test_the_community_forecast_is_removed_from_the_question():
    item = compare.make_item(make_post())
    everything = item.question.model_dump_json() + describe_question(item.question)
    for trace in ("8642", "1358", "4321", "77"):
        assert trace not in everything
    assert item.crowd[1] == CROWD


def test_distance_is_zero_for_the_same_forecast_and_grows():
    assert compare.distance("binary", [0.3, 0.7], [0.3, 0.7]) == (0, 0)
    near = compare.distance("binary", [0.4, 0.6], [0.3, 0.7])
    far = compare.distance("binary", [0.9, 0.1], [0.3, 0.7])
    assert near[0] == pytest.approx(0.1)
    # 100 * (0.3 ln(0.3/0.4) + 0.7 ln(0.7/0.6))
    assert near[1] == pytest.approx(2.16, abs=0.01)
    assert far[0] > near[0] and far[1] > near[1]
    options = compare.distance("multiple_choice", [0.5, 0.3, 0.2], [0.2, 0.3, 0.5])
    assert options[0] == pytest.approx(0.3)
    steps = compare._steps([0.1, 0.5, 1.0])
    assert steps == pytest.approx([0.1, 0.4, 0.5, 0])
    assert compare.distance("numeric", steps, steps) == (0, 0)
    with pytest.raises(ValueError):
        compare.distance("binary", [1.0], [0.3, 0.7])


def run(tmp_path, fake, name, switches, posts):
    ledger = Ledger(tmp_path / "usage.jsonl")
    comparison = compare.Comparison(
        load_config(), ledger, tmp_path / "comparison.json", fake.command
    )
    items = [compare.make_item(post) for post in posts]
    reason = asyncio.run(comparison.run_version(name, switches, items))
    return comparison, reason


def reply(probability, **quota):
    return ok({"reasoning": REASONING, "probability": probability}, **quota)


def test_two_versions_are_compared_without_showing_forecasts(tmp_path, fake_claude):
    posts = [make_post(number) for number in range(1, 5)]
    probe = ok({"ok": True}, weekly=0.1)
    fake_claude.will_reply_by_purpose([ok(BRIEF)], [reply(0.3123)], [probe])
    run(tmp_path, fake_claude, "version 1", [], posts)
    fake_claude.will_reply_by_purpose([ok(BRIEF)], [reply(0.8123)], [probe])
    both = ["double_research", "spread_forecasts"]
    comparison, reason = run(tmp_path, fake_claude, "upgrade", both, posts)

    assert reason == ""
    assert len(comparison.results) == 8
    text = compare.report(comparison.results, comparison.blocks, "version 1", "upgrade")
    assert "Questions forecast by both: 4" in text
    assert "New version closer on 4, further on 0" in text
    saved = (tmp_path / "comparison.json").read_text()
    for forecast in ("3123", "8123", "8642"):
        assert forecast not in text and forecast not in saved
    for made in fake_claude.calls:
        assert "8642" not in made["prompt"] and "4321" not in made["prompt"]
    # It counts towards the bot's weekly share.
    assert Ledger(tmp_path / "usage.jsonl").bot_weekly_use(NOW) == pytest.approx(0.2)


def test_every_kind_can_be_compared(tmp_path, fake_claude):
    rising = [round(number / 200, 4) for number in range(201)]
    options = [
        {"option": "Red", "probability": 0.4},
        {"option": "Blue", "probability": 0.6},
    ]
    cases = {
        "multiple_choice": ([0.25, 0.75], {"options": options}),
        "numeric": (rising, {"percentiles": NUMBERS}),
    }
    for number, (kind, (values, answer)) in enumerate(cases.items(), start=1):
        good = ok({"reasoning": REASONING, **answer})
        fake_claude.will_reply_by_purpose([ok(BRIEF)], [good], [ok({"ok": True})])
        post = make_post(number, kind, values)
        comparison, _ = run(tmp_path, fake_claude, "version 1", [], [post])
        assert comparison.results[-1].kind == kind
        assert comparison.results[-1].gap > 0


def test_it_stops_at_a_limit_and_carries_on_later(tmp_path, fake_claude):
    posts = [make_post(number) for number in range(1, 8)]
    probe = ok({"ok": True}, five_hour=0.1)
    full = reply(0.5, five_hour=0.95)
    fake_claude.will_reply_by_purpose([ok(BRIEF)], [full], [probe])
    first, reason = run(tmp_path, fake_claude, "version 1", [], posts)
    assert "five-hour" in reason
    assert 0 < len(first.results) < 7

    fake_claude.will_reply_by_purpose([ok(BRIEF)], [reply(0.5)], [probe])
    second, reason = run(tmp_path, fake_claude, "version 1", [], posts)
    assert reason == ""
    assert sorted(r.question_id for r in second.results) == list(range(1, 8))


def test_it_stops_when_the_plan_is_used_up(tmp_path, fake_claude):
    limit = error("You've hit your weekly limit", 429)
    fake_claude.will_reply_by_purpose([limit], [], [ok({"ok": True})])
    posts = [make_post(number) for number in range(1, 8)]
    comparison, reason = run(tmp_path, fake_claude, "version 1", [], posts)
    assert "usage limit" in reason
    assert comparison.results == []
    assert fake_claude.count("research") <= compare.AT_ONCE
    json.loads((tmp_path / "comparison.json").read_text())
