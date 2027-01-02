"""
Runs the forecasting bot.

    uv run python main.py                                 # testing area, posts nothing
    uv run python main.py --publish                       # testing area, posts
    uv run python main.py --read-back                     # checks what was posted there
    uv run python main.py --mode tournament --check       # only counts what is waiting
    uv run python main.py --mode tournament --publish     # the live tournaments

Tournament runs always post, and never show a forecast. Nobody may look at output
from a live question and then change the bot, so there is no tournament dry run.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

import dotenv

from bot_helpers import find_setup_problems, silence_noisy_dependencies

silence_noisy_dependencies()

import ledger as status  # noqa: E402
from bot_config import SWITCH_NAMES, load_config, with_switches  # noqa: E402
from claude_cli import ClaudeCli, ClaudeError  # noqa: E402
from ledger import Ledger  # noqa: E402
from runner import (  # noqa: E402
    PostingClient,
    Runner,
    describe_error,
    find_tasks,
    read_back,
    summarise,
)

ROOT = Path(__file__).parent
logger = logging.getLogger("bot")


def parse_arguments(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--mode", choices=["test_questions", "tournament"], default="test_questions"
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--publish", action="store_true", help="post to Metaculus")
    action.add_argument(
        "--dry-run", action="store_true", help="post nothing (this is the default)"
    )
    action.add_argument(
        "--check", action="store_true", help="only count waiting questions"
    )
    action.add_argument(
        "--read-back",
        action="store_true",
        help="count this account's forecasts and comments on open questions",
    )
    testing = parser.add_argument_group("testing area only")
    testing.add_argument("--max-questions", type=int, metavar="N")
    testing.add_argument("--types", help="for example binary,numeric")
    testing.add_argument(
        "--reforecast", action="store_true", help="include answered questions"
    )
    testing.add_argument(
        "--switches",
        metavar="NAMES",
        help=f"try the bot with exactly these on: {', '.join(SWITCH_NAMES)}, or none",
    )
    args = parser.parse_args(arguments)
    if args.mode == "tournament":
        if not (args.publish or args.check or args.read_back):
            parser.error("tournament mode needs --publish, --check or --read-back")
        testing_only = (args.max_questions, args.switches, args.types or None)
        if args.reforecast or any(option is not None for option in testing_only):
            parser.error("those options are for the testing area only")
    return args


def main(arguments: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")
    logging.getLogger("bot").setLevel(logging.INFO)
    args = parse_arguments(arguments)
    dotenv.load_dotenv()

    problems = find_setup_problems(needs_claude=not (args.check or args.read_back))
    for problem in problems:
        logger.error(f"Setup problem: {problem}")
    if problems:
        return 1

    config = load_config()
    if args.switches is not None:
        names = args.switches.replace(",", " ").split()
        config = with_switches(config, [name for name in names if name != "none"])
    ledger = Ledger(ROOT / "state" / "usage.jsonl")
    client = PostingClient()
    testing = args.mode == "test_questions"
    tournaments = ["testing"] if testing else config.tournaments.order
    try:
        if args.read_back:
            wrong: list[str] = []
            for name in tournaments:
                project = getattr(config.tournaments, name)
                questions = client.get_all_open_questions_from_tournament(project)
                wrong += read_back(client, questions, only_once=not testing)
            for line in wrong:
                logger.error(f"Not as expected: {line}")
            return 1 if wrong else 0
        if args.publish:
            client.get_current_user_id()  # fails now, before any quota is used
        tasks = find_tasks(client, config, tournaments, ledger, args.reforecast)
    except Exception as error:
        logger.error(f"Metaculus did not accept the request: {describe_error(error)}")
        return 1
    if args.types:
        wanted = args.types.split(",")
        tasks = [t for t in tasks if t.question.question_type in wanted]
    tasks = tasks[: args.max_questions]

    if args.check:
        logger.info(f"{len(tasks)} questions are waiting.")
        _append_to_github_file("GITHUB_OUTPUT", f"waiting={len(tasks)}")
        return 0

    cli = ClaudeCli()
    runner = Runner(
        config,
        client,
        cli,
        ledger,
        publish=args.publish,
        details_folder=ROOT / "runs" / "testing-area" if testing else None,
    )
    try:
        entries = runner.run(tasks)
    except ClaudeError as error:
        logger.error(f"Could not start: {error}")
        return 1

    summary = summarise(entries, ledger, cli)
    print(summary)
    _append_to_github_file("GITHUB_STEP_SUMMARY", summary)
    bad = (status.FAILED, status.COMMENT_MISSING)
    return 1 if any(entry.status in bad for entry in entries) else 0


def _append_to_github_file(variable: str, text: str) -> None:
    path = os.getenv(variable)
    if path:
        with open(path, "a") as file:
            file.write(text + "\n")


if __name__ == "__main__":
    sys.exit(main())
