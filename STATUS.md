# Status

## Phase 1: Claude wrapper. Passed on 31 Dec 2026

- **Works:** `claude_cli.py` runs `claude -p` on the Claude plan, with no API key set.
- **Real calls:** one research call and one forecast call on invented questions both returned
  valid structured data. `claude -p` does work inside a cloud session.
- **Tests:** success, error, missing output, timeout and usage limit all behave, using a fake
  `claude` command.
- **Better than planned:** Claude Code reports how full the five-hour and weekly limits are,
  so the bot can enforce its share directly instead of guessing.

## Phase 2: Full pipeline, dry run. Passed on 31 Dec 2026

- **Works:** on the bot testing area, with posting off, every type available there gave a
  valid forecast: yes/no, multiple choice, numeric, discrete and date. Conditional questions
  are not available there, but passed on an invented one.
- **Tests:** 92 pass, here and in GitHub Actions.
- **Usage per question:** 4 calls, 60 to 95 seconds, 125,000 to 198,000 tokens in and 14,000
  to 23,000 out. Research is over half of it.
- **Quota:** these 5 questions did not move the weekly limit by a full point. Even a heavy
  week of about 85 questions should fit well within half.
- **Known limit:** in cloud sessions Claude can search the web but cannot open most pages,
  because of the network rules. GitHub Actions does not have this limit.
- **Failed on the way:** nothing that is still open.

## Phase 3: Post to the testing area. Waiting for access

- **Needs from the owner:** a Metaculus bot account and its token.
- **Rules re-read** on 31 Dec 2026. They match the brief, and they also ask for only one
  forecast per question. Before the first live run they will be read again.
- **Dates seen on Metaculus:** MiniBench rounds start every other Monday. The current one
  started on 28 Dec and its questions have all closed. The next should start on 11 Jan, and
  the main season on 25 Jan.
