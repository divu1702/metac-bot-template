import asyncio
import dataclasses

import pytest
from conftest import error, ok
from try_invented import invented_questions

import claude_bot
from bot_config import load_config, with_switches
from claude_bot import ClaudeForecastBot, apply_guard, check_ready_to_post
from claude_cli import ClaudeCli

QUESTIONS = invented_questions()
VERSION_1 = with_switches(load_config(), [])
CONFIG = VERSION_1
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


def forecast(fake, name, *replies, calls=3, switches=(), research=(ok(BRIEF),)):
    fake.will_reply_by_purpose(research=research, forecast=replies)
    settings = dataclasses.replace(CONFIG.forecast, calls=calls)
    config = dataclasses.replace(with_switches(CONFIG, switches), forecast=settings)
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


####################################### SWITCHES ######################################

BOTH = ["double_research", "spread_forecasts"]


def briefs_seen(fake):
    """Which research passes each forecast was shown."""
    prompts = [call["prompt"] for call in fake.calls if call["purpose"] == "forecast"]
    return sorted(
        "".join(name for name in ("FIRST", "OTHER") if name in prompt)
        for prompt in prompts
    )


def two_briefs(**second):
    first = ok({**BRIEF, "current_status": "FIRST"})
    return first, second.get("reply") or ok({**BRIEF, "current_status": "OTHER"})


def arguments(call, name):
    return call["args"][call["args"].index(name) + 1]


def test_version_1_is_one_light_research_pass(fake_claude):
    forecast(fake_claude, "binary", forecast_reply(GOOD["binary"]))
    research = [call for call in fake_claude.calls if call["purpose"] == "research"]
    assert [arguments(call, "--model") for call in research] == [CONFIG.models.research]
    assert arguments(research[0], "--tools") == "WebSearch,WebFetch"


@pytest.mark.parametrize("name", QUESTIONS)
@pytest.mark.parametrize("switches", [BOTH[:1], BOTH])
def test_switches_work_for_every_question_type(fake_claude, name, switches):
    report = forecast(fake_claude, name, forecast_reply(GOOD[name]), switches=switches)
    check_ready_to_post(QUESTIONS[name], report.prediction, report.explanation, CONFIG)
    assert fake_claude.count("research") == 2
    assert fake_claude.count("forecast") == (6 if name == "conditional" else 3)


def test_double_research_uses_the_stronger_model_and_full_pages(fake_claude):
    reply = forecast_reply(GOOD["binary"])
    research = two_briefs()
    report = forecast(
        fake_claude, "binary", reply, switches=BOTH[:1], research=research
    )
    passes = [call for call in fake_claude.calls if call["purpose"] == "research"]
    assert {arguments(call, "--model") for call in passes} == {CONFIG.models.forecast}
    assert {arguments(call, "--tools") for call in passes} == {"WebSearch"}
    assert passes[0]["prompt"] != passes[1]["prompt"]
    assert briefs_seen(fake_claude) == ["FIRSTOTHER"] * 3
    assert "FIRST" in report.explanation and "OTHER" in report.explanation


def test_forecasts_are_spread_over_the_two_briefs(fake_claude):
    reply = forecast_reply(GOOD["binary"])
    forecast(fake_claude, "binary", reply, switches=BOTH, research=two_briefs())
    assert briefs_seen(fake_claude) == ["FIRST", "FIRSTOTHER", "OTHER"]


def test_both_branches_of_a_conditional_are_spread(fake_claude):
    reply = forecast_reply(GOOD["conditional"])
    forecast(fake_claude, "conditional", reply, switches=BOTH, research=two_briefs())
    assert briefs_seen(fake_claude) == sorted(["FIRST", "FIRSTOTHER", "OTHER"] * 2)


def test_a_single_forecast_sees_both_briefs(fake_claude):
    reply = forecast_reply(GOOD["binary"])
    research = two_briefs()
    forecast(fake_claude, "binary", reply, calls=1, switches=BOTH, research=research)
    assert briefs_seen(fake_claude) == ["FIRSTOTHER"]


def test_one_failed_research_pass_does_not_lose_the_question(fake_claude):
    reply = forecast_reply(GOOD["binary"])
    research = two_briefs(reply=error("busy", 529))
    report = forecast(fake_claude, "binary", reply, switches=BOTH, research=research)
    assert report.prediction == 0.3
    assert briefs_seen(fake_claude) == ["FIRST"] * 3


def test_two_failed_research_passes_give_no_forecast(fake_claude):
    reply = forecast_reply(GOOD["binary"])
    with pytest.raises(Exception):
        forecast(
            fake_claude, "binary", reply, switches=BOTH, research=[error("busy", 529)]
        )
    assert fake_claude.count("forecast") == 0


def test_spreading_needs_two_briefs(fake_claude):
    forecast(fake_claude, "binary", forecast_reply(GOOD["binary"]), switches=BOTH[1:])
    assert fake_claude.count("research") == 1
    assert fake_claude.count("forecast") == 3


def test_unknown_switch_is_refused():
    with pytest.raises(ValueError):
        with_switches(CONFIG, ["double_resarch"])
