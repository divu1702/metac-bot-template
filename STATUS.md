# Status

## Phase 1: Claude wrapper. Passed on 31 Dec 2026

- **Works:** `claude_cli.py` runs `claude -p` on the Claude plan, with no API key set.
- **Real calls:** one research call and one forecast call on invented questions both returned
  valid structured data. `claude -p` does work inside a cloud session.
- **Tests:** success, error, missing output, timeout and usage limit all behave, using a fake
  `claude` command.
- **Better than planned:** Claude Code reports how full the five-hour and weekly limits are,
  so the bot can enforce its share directly instead of guessing.

## Phase 2: Full pipeline, dry run. Built, not passed yet

- **Works:** all six question types gave valid forecasts on invented questions with real
  Claude calls. 89 automated tests pass.
- **Not done:** no run on the bot testing area yet. That needs access to Metaculus and the
  bot's token.
- **Usage per question:** 4 calls, 1 to 2 minutes, about 130,000 to 220,000 tokens in and
  13,000 to 20,000 out. Research is over half of it. About 10 questions' worth of testing
  moved the weekly limit by about 1 point, so 55 a week should fit well within half.
- **Known limit:** in cloud sessions Claude can search the web but cannot open most pages,
  because of the network rules. GitHub Actions does not have this limit.
- **Next:** dry run on the testing area, then post there (Phase 3).
