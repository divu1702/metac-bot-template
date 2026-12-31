import asyncio
import dataclasses

import pytest
from conftest import ok
from try_invented import invented_questions

import claude_bot
from bot_config import load_config
from claude_bot import ClaudeForecastBot, apply_guard, check_ready_to_post
from claude_cli import ClaudeCli

QUESTIONS = invented_questions()
CONFIG = load_config()
BRIEF = {
    "current_status": "Quiet.",
    "base_rates": "1 in 3.",
    "key_dates": "None.",
    "resolution_details": "As written.",
    "uncertainties": "Many.",
    "sources": [{"url": "https://a.example", "published": "2026-12-30", "says": "x"}],
}
REASONING = "A long enough explanation of the forecast. " * 10
NUMBERS = dict(zip([f"p{p}" for p in claude_bot.PERCENTILES], range(4, 15)))
DATES = {name: f"2027-04-{value:02d}" for name, value in NUMBERS.items()}


def mc(*probabilities):
    options = QUESTIONS["multiple_choice"].options
    return [
        {"option": option, "probability": probability}
        for option, probability in zip(options, probabilities)
    ]


GOOD = {
    "binary": {"probability": 0.3},
    "multiple_choice": {"options": mc(0.2, 0.2, 0.1, 0.4, 0.1)},
    "numeric": {"percentiles": NUMBERS},
    "discrete": {"percentiles": NUMBERS},
    "date": {"percentiles": DATES},
    "conditional": {"probability": 0.3},
}


def forecast_reply(answer: dict) -> dict:
    return ok({"reasoning": REASONING, **answer})


def forecast(fake, name, *replies, calls=3):
    fake.will_reply_by_purpose(research=[ok(BRIEF)], forecast=replies)
    settings = dataclasses.replace(CONFIG.forecast, calls=calls)
    config = dataclasses.replace(CONFIG, forecast=settings)
    bot = ClaudeForecastBot(ClaudeCli(fake.command, retry_waits=()), config)
    return asyncio.run(bot.forecast_question(QUESTIONS[name]))


@pytest.mark.parametrize("name", QUESTIONS)
def test_every_question_type_gives_a_postable_report(fake_claude, name):
    report = forecast(fake_claude, name, forecast_reply(GOOD[name]))
    check_ready_to_post(QUESTIONS[name], report.prediction, report.explanation, CONFIG)

    assert fake_claude.count("research") == 1
    assert fake_claude.count("forecast") == (6 if name == "conditional" else 3)
    assert fake_claude.count("other") == 0  # no hidden summary or parser calls
    assert "https://a.example" in report.explanation
    assert REASONING.strip() in report.explanation


def test_only_research_can_use_the_web(fake_claude):
    forecast(fake_claude, "binary", forecast_reply(GOOD["binary"]))
    for made in fake_claude.calls:
        tools = made["args"][made["args"].index("--tools") + 1]
        assert bool(tools) is (made["purpose"] == "research")


def test_binary_uses_the_median(fake_claude):
    answers = [forecast_reply({"probability": p}) for p in (0.1, 0.9, 0.2)]
    assert forecast(fake_claude, "binary", *answers).prediction == 0.2


@pytest.mark.parametrize("given, posted", [(0.0, 0.02), (0.001, 0.02), (1.0, 0.98)])
def test_binary_is_clamped(fake_claude, given, posted):
    report = forecast(fake_claude, "binary", forecast_reply({"probability": given}))
    assert report.prediction == posted


def test_options_get_a_floor_and_still_add_up(fake_claude):
    answer = forecast_reply({"options": mc(0, 0, 0, 1, 0)})
    given = forecast(fake_claude, "multiple_choice", answer).prediction.to_dict()
    assert min(given.values()) == pytest.approx(0.01)
    assert sum(given.values()) == pytest.approx(1)


BROKEN = [
    ("binary", {"probability": 7}),
    ("multiple_choice", {"options": mc(0.5, 0.5, 0.5, 0.5, 0.5)}),
    ("multiple_choice", {"options": mc(0.5, 0.5)}),
    ("multiple_choice", {"options": mc(0.2, 0.2, 0.2, 0.2) + mc(0.2)}),
    ("numeric", {"percentiles": {**NUMBERS, "p50": 1}}),
    ("numeric", {"percentiles": {**NUMBERS, "p95": float("nan")}}),
    ("discrete", {"percentiles": {name: 5000 for name in NUMBERS}}),
    ("date", {"percentiles": {**DATES, "p5": "soon"}}),
]


@pytest.mark.parametrize("name, bad", BROKEN)
def test_broken_answer_is_never_used(fake_claude, name, bad):
    with pytest.raises(Exception):
        forecast(fake_claude, name, forecast_reply(bad), calls=1)
    assert fake_claude.count("forecast") == 2  # asked once more, then gave up


@pytest.mark.parametrize("name, bad", BROKEN)
def test_broken_answer_can_be_fixed_on_the_second_try(fake_claude, name, bad):
    good = forecast_reply(GOOD[name])
    report = forecast(fake_claude, name, forecast_reply(bad), good, calls=1)
    check_ready_to_post(QUESTIONS[name], report.prediction, report.explanation, CONFIG)
    assert "Your last answer was rejected" in fake_claude.calls[-1]["prompt"]


def test_the_community_prediction_is_never_shown(fake_claude):
    question = QUESTIONS["binary"].model_copy(
        update={"community_prediction_at_access_time": 0.8765, "num_forecasters": 4321}
    )
    text = claude_bot.describe_question(question)
    assert "8765" not in text and "4321" not in text


def test_other_ai_providers_are_blocked():
    bot = ClaudeForecastBot(ClaudeCli(["unused"]), CONFIG)
    with pytest.raises(RuntimeError):
        bot.get_llm("parser", "llm")


@pytest.mark.parametrize("prediction", [0.001, 0.999, float("nan")])
def test_final_check_refuses_an_unguarded_probability(prediction):
    with pytest.raises(ValueError):
        check_ready_to_post(QUESTIONS["binary"], prediction, "# x" * 100, CONFIG)


def test_final_check_refuses_an_empty_comment():
    with pytest.raises(ValueError):
        check_ready_to_post(QUESTIONS["binary"], 0.5, "# short", CONFIG)


def test_floor_never_swallows_a_question_with_many_options():
    from forecasting_tools import PredictedOptionList

    names = [f"option {number}" for number in range(60)]
    options = [{"option_name": name, "probability": 1 / 60} for name in names]
    guarded = apply_guard(PredictedOptionList(predicted_options=options), CONFIG)
    assert sum(guarded.to_dict().values()) == pytest.approx(1)
