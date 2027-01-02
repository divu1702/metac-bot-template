"""Loads bot_config.toml, the one place where the bot's settings live."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Iterable

CONFIG_FILE = Path(__file__).parent / "bot_config.toml"


@dataclass(frozen=True)
class Models:
    research: str
    research_effort: str
    forecast: str
    forecast_effort: str
    probe: str


@dataclass(frozen=True)
class Forecast:
    calls: int
    binary_min: float
    binary_max: float
    option_floor: float


@dataclass(frozen=True)
class Switches:
    double_research: bool
    spread_forecasts: bool  # has no effect without double_research


@dataclass(frozen=True)
class Limits:
    daily_questions: int
    attempts_per_question: int
    max_run_minutes: float
    research_timeout_seconds: float
    forecast_timeout_seconds: float
    bot_weekly_share: float
    stop_above_weekly_use: float
    stop_above_five_hour_use: float
    version_1_above_five_hour_use: float
    drop_minibench_at: float
    single_forecast_at: float


@dataclass(frozen=True)
class Tournaments:
    main: int | str
    minibench: int | str
    testing: int | str
    order: list[str]


@dataclass(frozen=True)
class BotConfig:
    models: Models
    forecast: Forecast
    switches: Switches
    limits: Limits
    tournaments: Tournaments


SWITCH_NAMES = tuple(field.name for field in fields(Switches))


def with_switches(config: BotConfig, turned_on: Iterable[str]) -> BotConfig:
    """The same settings with exactly these switches on, for testing."""
    wanted = set(turned_on)
    if unknown := wanted - set(SWITCH_NAMES):
        raise ValueError(f"Unknown switches: {', '.join(sorted(unknown))}")
    chosen = Switches(**{name: name in wanted for name in SWITCH_NAMES})
    return replace(config, switches=chosen)


def load_config(path: Path = CONFIG_FILE) -> BotConfig:
    data = tomllib.loads(path.read_text())
    return BotConfig(
        models=Models(**data["models"]),
        forecast=Forecast(**data["forecast"]),
        switches=Switches(**data["switches"]),
        limits=Limits(**data["limits"]),
        tournaments=Tournaments(**data["tournaments"]),
    )
