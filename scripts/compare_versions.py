"""
Compares two versions of the bot on the same open questions. Never posts.

    uv run python scripts/compare_versions.py --count       # how many questions are usable
    uv run python scripts/compare_versions.py --questions 30

Each version forecasts the same questions, and the score is how close it gets to the
community forecast. It only takes questions that are in no tournament, and the community
forecast is removed from a question before the bot sees it.

Logs are public, so this prints and saves distances, never a forecast of either side.
A run that stops at a limit carries on where it left off the next time.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import random
import statistics
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from bot_helpers import find_setup_problems, silence_noisy_dependencies  # noqa: E402

silence_noisy_dependencies()

import requests  # noqa: E402
from forecasting_tools import MetaculusQuestion, PredictedOptionList  # noqa: E402
from forecasting_tools.data_models.data_organizer import DataOrganizer  # noqa: E402

import ledger as status  # noqa: E402
from bot_config import BotConfig, load_config, with_switches  # noqa: E402
from claude_bot import ClaudeForecastBot, check_ready_to_post  # noqa: E402
from claude_cli import ClaudeCli, ClaudeUsageLimitError, Quota  # noqa: E402
from ledger import Entry, Ledger  # noqa: E402
from runner import PostingClient, describe_error  # noqa: E402

logger = logging.getLogger("bot")

TYPES = ("binary", "multiple_choice", "numeric", "discrete", "date")
DAY = 24 * 60 * 60
MIN_FORECASTERS = 15  # a smaller crowd is not much of a yardstick
MIN_DAYS_LEFT = 3
AT_ONCE = 3
SAVED = ROOT / "state" / "comparison.json"


@dataclass(frozen=True)
class Item:
    question: MetaculusQuestion  # without any trace of the community forecast
    kind: str
    crowd: list[float]


@dataclass(frozen=True)
class Result:
    question_id: int
    kind: str
    version: str
    gap: float  # 0 is the same as the crowd, 1 is as far away as possible
    points_lost: (
        float  # expected score lost to the crowd's own forecast, if it is right
    )
    calls: int
    searches: int
    pages: int
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    cost_usd: float
    seconds: float


################################ CHOOSING QUESTIONS ################################


def fetch_posts(client: PostingClient, **filters: Any) -> list[dict[str, Any]]:
    posts: list[dict[str, Any]] = []
    while True:
        client._sleep_between_requests()
        response = requests.get(
            f"{client.base_url}/posts/",
            params={
                "forecast_type": ",".join([*TYPES, "group_of_questions"]),
                "with_cp": "true",
                "limit": 100,
                "offset": len(posts),
                **filters,
            },
            **client._get_auth_headers(),  # type: ignore
            timeout=client.timeout,
        )
        response.raise_for_status()
        page = response.json()
        posts += page["results"]
        if not page["next"] or not page["results"]:
            return posts


def tournament_titles(client: PostingClient, config: BotConfig) -> set[str]:
    """Titles in the bot tournaments, since the same question can also be a main one."""
    titles: set[str] = set()
    for project in (config.tournaments.main, config.tournaments.minibench):
        for post in fetch_posts(client, tournaments=project, statuses="open,upcoming"):
            titles.add(_plain(post["title"]))
    return titles


def usable(post: dict[str, Any], banned_titles: set[str], now: float) -> bool:
    question = post.get("question")
    if not question or question["type"] not in TYPES or question["status"] != "open":
        return False
    # Only the ordinary main site: no tournament, question series or community.
    allowed = {"site_main", "category", "topic", "leaderboard_tag", "default_project"}
    if set(post["projects"]) - allowed:
        return False
    if post["projects"]["default_project"]["type"] != "site_main":
        return False
    if _plain(post["title"]) in banned_titles:
        return False
    closes = _timestamp(question["scheduled_close_time"])
    return closes - now > MIN_DAYS_LEFT * DAY


def crowd_forecast(
    question: dict[str, Any], min_forecasters: int = MIN_FORECASTERS
) -> list[float] | None:
    """The current community forecast as a list of probabilities, if it is visible."""
    aggregations = question.get("aggregations") or {}
    methods = [question.get("default_aggregation_method"), "recency_weighted"]
    for method in methods:
        latest = (aggregations.get(method) or {}).get("latest") or {}
        values = latest.get("forecast_values")
        if not values or None in values:
            continue
        if (latest.get("forecaster_count") or 0) < min_forecasters:
            continue
        if question["type"] == "multiple_choice":
            return values if len(values) == len(question["options"]) else None
        return values if question["type"] == "binary" else _steps(values)
    return None


def make_item(post: dict[str, Any]) -> Item:
    crowd = crowd_forecast(post["question"])
    assert crowd is not None
    question = DataOrganizer.get_question_from_post_json(post)
    # The bot never gets the original data, which holds the community forecast.
    hidden: dict[str, Any] = {
        name: None
        for name in type(question).model_fields
        if name.startswith(("num_", "community_"))
    }
    hidden["api_json"] = {}
    return Item(question.model_copy(update=hidden), post["question"]["type"], crowd)


##################################### SCORING ######################################


def as_probabilities(prediction: Any, question: MetaculusQuestion) -> list[float]:
    if isinstance(prediction, float):
        return [1 - prediction, prediction]
    if isinstance(prediction, PredictedOptionList):
        given = prediction.to_dict()
        return [given[option] for option in question.options]  # type: ignore
    return _steps([point.percentile for point in prediction.get_cdf()])


def distance(kind: str, ours: list[float], crowd: list[float]) -> tuple[float, float]:
    """(gap, expected points lost). Both are 0 when the forecasts are the same."""
    if len(ours) != len(crowd):
        raise ValueError("The two forecasts have different shapes.")
    if kind in ("binary", "multiple_choice"):
        gap = sum(abs(a - b) for a, b in zip(ours, crowd)) / 2
    else:
        ours_so_far, crowd_so_far, gaps = 0.0, 0.0, []
        for a, b in zip(ours, crowd):
            ours_so_far, crowd_so_far = ours_so_far + a, crowd_so_far + b
            gaps.append(abs(ours_so_far - crowd_so_far))
        gap = statistics.fmean(gaps)
    # Metaculus's log score, where continuous questions count half.
    weight = 100 if kind in ("binary", "multiple_choice") else 50
    lost = sum(b * math.log(b / max(a, 1e-9)) for a, b in zip(ours, crowd) if b > 0)
    return round(gap, 4), round(weight * lost, 2)


def _steps(cdf: Sequence[float]) -> list[float]:
    """Turns a cumulative distribution into the probability of each step."""
    return [max(0.0, after - before) for before, after in zip([0.0, *cdf], [*cdf, 1.0])]


##################################### RUNNING ######################################


class Comparison:
    def __init__(
        self, config: BotConfig, ledger: Ledger, saved: Path, command=("claude",)
    ) -> None:
        self.config = config
        self.ledger = ledger
        self.saved = saved
        self.command = command
        data = json.loads(saved.read_text()) if saved.exists() else {}
        self.sample: list[int] = data.get("sample", [])
        self.results = [Result(**result) for result in data.get("results", [])]
        self.blocks: list[dict[str, Any]] = data.get("blocks", [])
        self.quota: Quota | None = None

    def save(self) -> None:
        self.saved.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "sample": self.sample,
            "results": [asdict(result) for result in self.results],
            "blocks": self.blocks,
        }
        self.saved.write_text(json.dumps(data))

    def stop_reason(self, bot_use_before: float, weekly_before: float) -> str:
        """The same limits as a live run, apart from the daily count."""
        limits = self.config.limits
        if self.quota is None:
            return ""
        weekly = self.quota.weekly_used or 0
        if weekly >= limits.stop_above_weekly_use:
            return "the plan's weekly limit is nearly used up"
        if (self.quota.five_hour_used or 0) >= limits.stop_above_five_hour_use:
            return "the five-hour limit is nearly used up"
        if bot_use_before + weekly - weekly_before >= limits.bot_weekly_share:
            return "the bot's weekly share is used up"
        return ""

    async def run_version(
        self, name: str, switches: list[str], items: list[Item]
    ) -> str:
        """Forecasts what is still missing. Returns why it stopped early, if it did."""
        finished = {r.question_id for r in self.results if r.version == name}
        waiting = [i for i in items if i.question.id_of_question not in finished]
        if not waiting:
            return ""
        probe = ClaudeCli(self.command)
        await probe.check_quota(self.config.models.probe)
        before = self.quota = probe.quota
        start, count = time.time(), len(self.results)
        weekly_before = (before.weekly_used if before else None) or 0
        bot_use_before = self.ledger.bot_weekly_use(start)
        config = with_switches(self.config, switches)
        reason = ""

        async def worker() -> None:
            nonlocal reason
            while waiting and not reason:
                if stop := self.stop_reason(bot_use_before, weekly_before):
                    reason = stop
                elif await self._forecast(name, config, waiting.pop(0)):
                    reason = "the plan's usage limit is reached"

        await asyncio.gather(*[worker() for _ in range(AT_ONCE)])
        self._record_block(name, before, start, len(self.results) - count)
        return reason

    async def _forecast(self, name: str, config: BotConfig, item: Item) -> bool:
        """Adds one result. Returns True if the plan's limit was hit."""
        question, question_id = item.question, item.question.id_of_question or 0
        cli, start = ClaudeCli(self.command), time.time()
        try:
            report = await ClaudeForecastBot(cli, config).forecast_question(question)
            check_ready_to_post(question, report.prediction, report.explanation, config)
            ours = as_probabilities(report.prediction, question)
            gap, lost = distance(item.kind, ours, item.crowd)
        except Exception as error:
            logger.info(f"{name}, question {question_id}: {describe_error(error)}")
            return any(r.status == ClaudeUsageLimitError.kind for r in cli.records)
        finally:
            self.quota = cli.quota or self.quota

        def total(field: str) -> Any:
            return sum(getattr(record, field) for record in cli.records)

        result = Result(
            question_id=question_id,
            kind=item.kind,
            version=name,
            gap=gap,
            points_lost=lost,
            calls=len(cli.records),
            searches=total("searches"),
            pages=total("pages"),
            input_tokens=total("input_tokens"),
            cached_tokens=total("cached_tokens"),
            output_tokens=total("output_tokens"),
            cost_usd=round(total("cost_usd"), 4),
            seconds=round(time.time() - start, 1),
        )
        self.results.append(result)
        self.save()
        logger.info(
            f"{name}, question {question_id} ({item.kind}): done, {result.calls} calls, "
            f"{result.pages} pages read, {result.seconds:.0f}s"
        )
        return False

    def _record_block(
        self, name: str, before: Quota | None, start: float, count: int
    ) -> None:
        after = self.quota
        if before is None or after is None:
            return
        block = {
            "version": name,
            "questions": count,
            "weekly": (after.weekly_used or 0) - (before.weekly_used or 0),
            "five_hour": (after.five_hour_used or 0) - (before.five_hour_used or 0),
        }
        self.blocks.append(block)
        self.save()
        # One line in the usage record, so that this counts towards the bot's share.
        self.ledger.add(
            Entry(
                time=start,
                question_id=0,
                post_id=0,
                question_type="several",
                tournament="comparison",
                status=status.DRY_RUN,
                weekly_before=before.weekly_used,
                weekly_after=after.weekly_used,
                weekly_resets_at=after.weekly_resets_at,
            )
        )


##################################### REPORTING ####################################


def report(results: list[Result], blocks: list[dict], old: str, new: str) -> str:
    """A table with averages only. Safe for a public page."""
    by_version = {
        version: {r.question_id: r for r in results if r.version == version}
        for version in (old, new)
    }
    shared = sorted(set(by_version[old]) & set(by_version[new]))
    if not shared:
        return "No question has been forecast by both versions yet."
    pairs = [(by_version[old][q], by_version[new][q]) for q in shared]

    def row(label: str, field: str, digits: int) -> str:
        first, second = (
            statistics.fmean(getattr(pair[side], field) for pair in pairs)
            for side in (0, 1)
        )
        return f"| {label} | {first:.{digits}f} | {second:.{digits}f} |"

    lines = [
        f"Questions forecast by both: {len(pairs)}",
        "",
        f"| Average per question | {old} | {new} |",
        "|---|---|---|",
        row("Gap to the community forecast (0 to 1)", "gap", 3),
        row("Expected points lost to it", "points_lost", 1),
        row("Calls", "calls", 1),
        row("Web searches", "searches", 1),
        row("Pages read", "pages", 1),
        row("Output tokens", "output_tokens", 0),
        row("Estimated $ at API prices", "cost_usd", 2),
        row("Seconds", "seconds", 0),
        "",
        "| Type | Questions | Gap, old | Gap, new | Points lost, old | Points lost, new |",
        "|---|---|---|---|---|---|",
    ]
    for kind in TYPES:
        some = [pair for pair in pairs if pair[0].kind == kind]
        if some:
            cells = [
                f"{statistics.fmean(getattr(pair[side], field) for pair in some):.3f}"
                for field in ("gap", "points_lost")
                for side in (0, 1)
            ]
            lines.append(f"| {kind} | {len(some)} | {' | '.join(cells)} |")

    closer = sum(new_one.gap < old_one.gap for old_one, new_one in pairs)
    further = sum(new_one.gap > old_one.gap for old_one, new_one in pairs)
    lines += ["", f"New version closer on {closer}, further on {further}."]
    for field, label in (("gap", "gap"), ("points_lost", "points lost")):
        changes = [getattr(b, field) - getattr(a, field) for a, b in pairs]
        low, high = likely_range(changes)
        lines.append(
            f"Change in {label}: {statistics.fmean(changes):+.3f}, likely between "
            f"{low:+.3f} and {high:+.3f}. Below zero means closer to the community."
        )
    for version in (old, new):
        mine = [block for block in blocks if block["version"] == version]
        count = sum(block["questions"] for block in mine)
        if count:
            weekly = sum(block["weekly"] for block in mine)
            five_hour = sum(block["five_hour"] for block in mine)
            lines.append(
                f"Quota, {version}: {weekly:.0%} of the weekly limit for {count} "
                f"questions ({weekly / count:.2%} each), and {five_hour / count:.2%} "
                "of the five-hour limit each."
            )
    return "\n".join(lines)


def likely_range(values: list[float], rounds: int = 5000) -> tuple[float, float]:
    """A 95% range for the average, by resampling the questions."""
    chance = random.Random(1)
    means = sorted(
        statistics.fmean(chance.choices(values, k=len(values))) for _ in range(rounds)
    )
    return means[int(rounds * 0.025)], means[int(rounds * 0.975)]


def _plain(title: str) -> str:
    return " ".join("".join(c if c.isalnum() else " " for c in title).lower().split())


def _timestamp(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--count", action="store_true", help="only count questions")
    parser.add_argument("--questions", type=int, default=30)
    parser.add_argument("--old", default="none", help="switches of the first version")
    parser.add_argument("--new", default="double_research,spread_forecasts")
    parser.add_argument("--fresh", action="store_true", help="forget earlier results")
    args = parser.parse_args(arguments)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")
    logger.setLevel(logging.INFO)

    problems = find_setup_problems(needs_claude=not args.count)
    for problem in problems:
        logger.error(f"Setup problem: {problem}")
    if problems:
        return 1

    config, client, now = load_config(), PostingClient(), time.time()
    try:
        banned = tournament_titles(client, config)
        posts = fetch_posts(client, statuses="open", order_by="-published_at")
    except requests.RequestException as error:
        logger.error(f"Metaculus did not accept the request: {describe_error(error)}")
        return 1
    candidates = [post for post in posts if usable(post, banned, now)]
    visible = [p for p in candidates if crowd_forecast(p["question"]) is not None]
    kinds = Counter(post["question"]["type"] for post in visible)
    logger.info(
        f"{len(posts)} open questions, {len(candidates)} in no tournament, "
        f"{len(visible)} of those with a visible community forecast: {dict(kinds)}"
    )
    if args.count:
        shown = [p for p in posts if crowd_forecast(p.get("question") or {}, 0)]
        ids = {post["id"] for post in candidates}
        small = sum(post["id"] in ids for post in shown) - len(visible)
        logger.info(
            f"A community forecast is visible on {len(shown)} open questions in all: "
            f"{len(shown) - small - len(visible)} are in a tournament or close too "
            f"soon, {small} have fewer than {MIN_FORECASTERS} forecasters"
        )
        grouped = [
            question
            for post in posts
            for question in (post.get("group_of_questions") or {}).get("questions", [])
        ]
        seen = sum(crowd_forecast(question, 0) is not None for question in grouped)
        logger.info(
            f"Pages with several questions are not used. They hold {len(grouped)} "
            f"questions, {seen} with a visible community forecast"
        )
        return 0
    if not visible:
        logger.error("There is nothing to compare with yet.")
        return 1

    if args.fresh:
        SAVED.unlink(missing_ok=True)
    comparison = Comparison(config, Ledger(ROOT / "state" / "usage.jsonl"), SAVED)
    by_id = {post["question"]["id"]: post for post in visible}
    if not comparison.sample:
        size = min(args.questions, len(by_id))
        comparison.sample = random.Random(2027).sample(sorted(by_id), size)
    items = [make_item(by_id[q]) for q in comparison.sample if q in by_id]
    names = [
        (", ".join(switches) or "version 1", switches)
        for switches in (
            [name for name in text.split(",") if name not in ("", "none")]
            for text in (args.old, args.new)
        )
    ]
    for name, switches in names:
        reason = asyncio.run(comparison.run_version(name, switches, items))
        if reason:
            logger.info(f"Stopping: {reason}. Run this again later to carry on.")
            break
    text = report(comparison.results, comparison.blocks, names[0][0], names[1][0])
    print(text)
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(path, "a") as file:
            file.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
