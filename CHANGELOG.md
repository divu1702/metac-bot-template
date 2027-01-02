# Changelog

What changed in the bot and why. Newest first.

## 2 Jan 2027: upgrade, switched off until tested

The owner approved this, which overrides the brief on research depth. Each part has its own
switch in `bot_config.toml`.

- **`double_research`:** two separate research passes with the forecast model instead of one
  lighter pass. They read whole pages through `page_reader.py`, because Claude Code's own page
  tool only passes on a summary. If one pass fails, the other is used.
- **`spread_forecasts`:** still three forecasts. One sees both briefs and the other two see one
  each. They are combined as before.
- **Lighter research when the five-hour limit fills up:** above 60%, a question gets version 1's
  research. In a simulation of the last MiniBench round, with the owner using 40% of each
  window, this cut missed questions from about 5 to 0.
- **Kalshi data: not built.** Kalshi's data terms forbid any use with AI, and its developer
  agreement limits the API to members' own trading.
- **Comparing versions:** `scripts/compare_versions.py` measures how close two versions get to
  the community forecast, on open questions that are in no tournament.

Also changed for version 1:

- **Blocked sites:** the block on Metaculus pages did not cover `www.metaculus.com`. It does
  now. Polymarket and Kalshi are blocked too, and the prompt says to leave out market odds.
- **Read-back check:** it raised a false alarm when one of several questions on a page had
  closed. It now counts the closed ones too.

## 31 Dec 2026: version 1

- **Timer:** a small workflow starts the bot every 20 minutes, because GitHub's own schedule
  did not fire. The waiting is a repo setting, so it keeps no machine busy.
- **Read-back:** `--read-back` counts the forecasts and comments that are really on Metaculus.
- **One usage record:** testing runs and live runs share it, so testing counts towards the cap.

Choices that the brief left open, or where this differs from it:

- **Models:** Opus for forecasts, Sonnet for research. On the same invented research, both
  gave valid output. An Opus forecast costs about 5 cents at API prices against 3 for Sonnet,
  while research costs 18 to 43, so the stronger model adds little.
- **Effort:** high for forecasts, because it cost only about 5% more than medium.
- **Output format:** `stream-json` instead of `json`. It carries the same result, plus how
  full the plan's limits are.
- **Daily cap:** 45 questions instead of 8. The brief's 8 was for the case where the limit
  cannot be read. It can, so the weekly share is the real limit and the cap is a backstop.
  The MiniBench round of 28 December opened 39 of its 60 questions within one day.
- **Multiple choice** uses the average of the three forecasts, not the median, because that
  is what the library does. Medians would not add up to 1.
- **Conditional questions** forecast only the two branches that get posted, which halves the
  calls compared with the template.
- **No dry run in tournament mode**, so nobody can look at live output and tune on it.
- **Posting is opt-in** with `--publish`. Everything else is a dry run.
- **A failed comment** is retried by itself. The forecast is never redone, because the rules
  ask for one forecast per question.
- **Removed** the Metaculus Cup workflow and the paid-key settings from the template.

To look at once questions have resolved: the three forecasts are nearly identical (for
example 31%, 31%, 31%), so one call, or three different prompts, may do as well or better.
