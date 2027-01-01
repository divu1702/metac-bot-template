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
- **Tests:** all pass, here and in GitHub Actions.
- **Usage per question:** 4 calls, 60 to 95 seconds, 125,000 to 198,000 tokens in and 14,000
  to 23,000 out. Research is over half of it.
- **Quota:** these 5 questions did not move the weekly limit by a full point. Even a heavy
  week of about 85 questions should fit well within half.
- **Known limit:** in cloud sessions Claude can search the web but cannot open most pages,
  because of the network rules. GitHub Actions does not have this limit.
- **Failed on the way:** nothing that is still open.

## Phase 3: Post to the testing area. Passed on 31 Dec 2026

- **Works:** both GitHub secrets, and posting from GitHub Actions. All 10 open questions in
  the testing area were answered: yes/no, multiple choice, numeric, discrete and date.
- **Checked on Metaculus itself:** each question has exactly one forecast and its own private
  comment. The bot asks for these counts with its own login, and prints only IDs and counts.
- **Second run:** it found nothing left to do and used no Claude calls.
- **Failed on the way:** the first version of that check was refused by Metaculus (error 403),
  so one Test Bot run shows as failed. Its 9 forecasts had posted. The check is fixed.
- **Not tested:** posting from outside GitHub Actions, since the bot only runs there.
- **Quota:** 1 to 2 minutes per question. Nine questions used about 1% of the weekly limit.

## Phase 4: MiniBench. Ready, waiting for the next round

- **Starts by itself:** since 1 Jan 2027 a Timer workflow starts the bot every 20 minutes. Its
  first three starts were 20 minutes apart, and each bot run worked and found no open questions.
- **Why not GitHub's schedule:** it fired only 3 times in its first 22 hours, 5 to 7 hours
  apart. MiniBench questions close after about 3 hours. It stays on as a spare.
- **Next round:** Monday 11 Jan 2027. The rules page says to add two weeks to the current
  round's start, which was 28 Dec. All questions in the current round have closed.
- **Entry:** the owner has the account, the bot and the participation form. Metaculus shows no
  separate step for joining. The rules were read again on 31 Dec and the bot fits them.
- **Quota cap:** the bot stops at half of the weekly limit. A round of about 60 questions
  should use roughly 7%, going by Phase 3.
- **Passes when:** one full round has run without manual fixes.
- **Checks planned:** 9 Jan, that the timer is still going, and 11 Jan, that the round is being
  answered.
