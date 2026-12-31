"""
Runs the real pipeline on invented questions, one of each type. Never posts.

    uv run python scripts/try_invented.py --types binary,numeric --calls 1

Uses the Claude plan. Full reports go to runs/, which git ignores. The questions are
made up and are not on Metaculus, so it is fine to read the output and tune on it.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from bot_helpers import silence_noisy_dependencies  # noqa: E402

silence_noisy_dependencies()

from forecasting_tools import (  # noqa: E402
    BinaryQuestion,
    ConditionalQuestion,
    DateQuestion,
    MetaculusQuestion,
    MultipleChoiceQuestion,
    NumericQuestion,
)
from forecasting_tools.data_models.questions import DiscreteQuestion  # noqa: E402

from bot_config import load_config  # noqa: E402
from claude_bot import ClaudeForecastBot, check_ready_to_post  # noqa: E402
from claude_cli import ClaudeCli  # noqa: E402

RUNS = ROOT / "runs"


def _utc(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, tzinfo=timezone.utc)


def invented_questions() -> dict[str, MetaculusQuestion]:
    common = {
        "background_info": "An invented question for testing.",
        "fine_print": "If the source is unavailable, a reliable alternative is used.",
        "close_time": _utc(2027, 1, 10),
        "scheduled_resolution_time": _utc(2027, 2, 2),
    }
    snow = BinaryQuestion(
        question_text="Will Oslo-Blindern record snowfall on 20 January 2027?",
        id_of_post=1,
        id_of_question=1,
        resolution_criteria="YES if the station reports new snow on that date.",
        **common,
    )
    frost = snow.model_copy(
        update={
            "question_text": "Will Oslo-Blindern stay below 0 °C all day on "
            "21 January 2027?",
            "resolution_criteria": "YES if the daily maximum is below 0.0 °C.",
            "id_of_question": 2,
        }
    )
    return {
        "binary": snow,
        "multiple_choice": MultipleChoiceQuestion(
            question_text="Which of these cities will have the highest maximum "
            "temperature on 20 January 2027?",
            id_of_post=3,
            id_of_question=3,
            options=["Athens", "Lisbon", "Rome", "Seville", "Another or a tie"],
            resolution_criteria="Uses the main airport station of each city.",
            **common,
        ),
        "numeric": NumericQuestion(
            question_text="What will the maximum temperature be at Madrid-Barajas "
            "airport on 20 January 2027?",
            id_of_post=4,
            id_of_question=4,
            unit_of_measure="°C",
            lower_bound=-5,
            upper_bound=25,
            open_lower_bound=True,
            open_upper_bound=True,
            resolution_criteria="Uses the daily maximum published by AEMET.",
            **common,
        ),
        "discrete": DiscreteQuestion(
            question_text="On how many days in January 2027 will Heathrow record at "
            "least 1.0 mm of rain?",
            id_of_post=5,
            id_of_question=5,
            unit_of_measure="days",
            lower_bound=-0.5,
            upper_bound=31.5,
            nominal_lower_bound=0,
            nominal_upper_bound=31,
            open_lower_bound=False,
            open_upper_bound=False,
            cdf_size=33,
            resolution_criteria="Uses Met Office daily rainfall totals.",
            **common,
        ),
        "date": DateQuestion(
            question_text="When will Helsinki-Kaisaniemi first reach 15.0 °C in 2027?",
            id_of_post=6,
            id_of_question=6,
            lower_bound=_utc(2027, 3, 1),
            upper_bound=_utc(2027, 7, 1),
            open_lower_bound=False,
            open_upper_bound=True,
            resolution_criteria="Uses the first date with a maximum of 15.0 °C or more.",
            **common,
        ),
        "conditional": ConditionalQuestion(
            question_text="If it snows in Oslo on 20 January, will it stay below "
            "0 °C the next day?",
            id_of_post=7,
            id_of_question=7,
            resolution_criteria="See the two questions.",
            parent=snow,
            child=frost,
            question_yes=frost.model_copy(
                update={
                    "id_of_question": 8,
                    "conditional_type": "yes",
                    "question_text": f"{frost.question_text} Assume that it did snow "
                    "there on 20 January.",
                }
            ),
            question_no=frost.model_copy(
                update={
                    "id_of_question": 9,
                    "conditional_type": "no",
                    "question_text": f"{frost.question_text} Assume that it did not "
                    "snow there on 20 January.",
                }
            ),
            **common,
        ),
    }


class ReusedResearchBot(ClaudeForecastBot):
    """Forecasts from an earlier brief, so that models compare on equal research."""

    brief = ""

    async def run_research(self, question: MetaculusQuestion) -> str:
        return self.brief


async def try_one(name, question, config, folder: Path, reuse: Path | None) -> dict:
    cli = ClaudeCli()
    bot = (ReusedResearchBot if reuse else ClaudeForecastBot)(cli, config)
    if reuse:
        bot.brief = json.loads((reuse / f"{name}.json").read_text())["research"]
    row = {"type": name, "valid": False}
    try:
        report = await bot.forecast_question(question)
        check_ready_to_post(question, report.prediction, report.explanation, config)
        row["valid"] = True
        saved = {"research": report.research, "report": report.explanation}
        (folder / f"{name}.json").write_text(json.dumps(saved, indent=1))
        (folder / f"{name}.md").write_text(report.explanation)
    except Exception as error:
        row["error"] = repr(error)[:300]
    row["calls"] = len(cli.records)
    for field in ("seconds", "input_tokens", "cached_tokens", "output_tokens"):
        row[field] = round(sum(getattr(record, field) for record in cli.records))
    for purpose in ("research", "forecast"):
        costs = [record.cost_usd for record in cli.records if record.purpose == purpose]
        row[f"{purpose}_usd"] = round(sum(costs), 3)
    if cli.quota:
        row["weekly_used"] = cli.quota.weekly_used
        row["five_hour_used"] = cli.quota.five_hour_used
    return row


async def main() -> int:
    questions = invented_questions()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--types", default=",".join(questions))
    parser.add_argument("--calls", type=int, default=1)
    parser.add_argument("--forecast-model")
    parser.add_argument("--reuse", type=Path, help="folder with earlier research")
    args = parser.parse_args()

    config = load_config()
    models = config.models
    if args.forecast_model:
        models = dataclasses.replace(models, forecast=args.forecast_model)
    forecast = dataclasses.replace(config.forecast, calls=args.calls)
    config = dataclasses.replace(config, models=models, forecast=forecast)

    folder = RUNS / f"invented-{datetime.now():%H%M%S}-{models.forecast}"
    folder.mkdir(parents=True)
    names = args.types.split(",")
    rows = await asyncio.gather(
        *[try_one(n, questions[n], config, folder, args.reuse) for n in names]
    )
    for row in rows:
        print(json.dumps(row))
    (folder / "summary.json").write_text(json.dumps(rows, indent=1))
    print(f"Saved in {folder}")
    return 0 if all(row["valid"] for row in rows) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
