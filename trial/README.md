# Trial copies

An experiment that changes how she talks, a new thing to do together, or the turn engine is tried in a copy that is
installed **next to** the real app. This branch is the common start for such experiments. It is not meant for `main`.

| File | What it is for |
|---|---|
| `which` | The copy this branch builds: `her`, `table`, `live` or `chatgpt`. Set it in the first commit: the budget follows from it, and `live` has none |
| `her.json`, `table.json`, `live.json`, `chatgpt.json`, `whole.json` | Name and identifier of each copy. `whole` holds everything worth trying at once; its switches are in 角色与对话 |
| `spend.py` | The limit on what an experiment may spend at DeepSeek. Every real request goes through it |
| `world.py` | Makes a library that holds years of use, or a written past as it stands on any day of it, in seconds |
| `past/` | Written pasts. `photo.json` and `photo-held.json` are one small story with two endings, and show the form. A past with `asks` says what has to be found again; `everyday.json` is two months of other talk |
| `one/` | Small pasts to find again among two months of other talk, each with a line that goes on with it and one that only shares a word. `find.py` counts how often she finds the right one, and nothing where there is nothing |
| `story.py` | Follows these stories through the product and prints which parts of them she still has. A new file in `past/` is followed too |
| `probe.py` | Finds out in at most 15 requests what the ChatGPT plan accepts; `--fake` rehearses it for free |
| `thirty.py` | Thirty rounds with her on the ChatGPT plan, with a restart and an hour in between; `--fake` rehearses it for free |
| `plan.py` | Shows how many requests were made on the ChatGPT plan |
| `talk.py` | Says something to her on any library without the app, with a played or the real model |

## What a trial copy cannot touch

- **The data of the real app.** Its directory is `%LOCALAPPDATA%\com.amadeus.trial.<name>`, and it ignores `AMADEUS_DATA_DIR`.
- **Its keys.** Each copy keeps its own in Windows, under `AmadeusTrial/<name>/`. A key entered in one copy is unknown to the others.
- **Its updates.** A trial copy never looks for one and is not signed as one.

The installer closes a running Amadeus, because both have the same program name. Nothing is lost, but close it first.

## Begin

Python 3.14, as for the backend.

```bash
python3.14 -m venv backend/.venv && . backend/.venv/bin/activate && pip install -r backend/requirements.txt
python trial/world.py /tmp/year --days 365                 # copy a library to try the same line twice
python trial/talk.py /tmp/year "在干嘛"                    # a played model, free
python trial/talk.py /tmp/year "在干嘛" --real              # the real one, within the budget of `which`
python trial/world.py /tmp/day40 --past trial/past/photo.json --day 40     # a written past, forty days in
python trial/talk.py /tmp/day40 --new --real               # sit down and talk
python trial/story.py                                      # what is left of one shared afternoon
python trial/spend.py                                      # what is spent so far, and the limit
```

The limit is hard. Before a request leaves, the most it could cost is set aside: DeepSeek may write 64K tokens when the
request names no limit, so the last yuan or two stay unspent. Requests are never shortened to fit. `TRIAL_CAP=5` lowers
the limit for one run. A request that breaks off brings no bill and counts as the most it could have cost: before a large
batch, or to interrupt her on purpose, name a generous `max_tokens`, 16000 say. Commit `ledger.json` after every batch: a new machine goes on counting from it. Spend on one
machine at a time.

`TRIAL_VIA=plan` sends the same talk to DeepSeek V4.1 Flash on a Command Code plan (key in `COMMANDCODE_API_KEY`). It
takes from the plan's monthly allowance and not from the money: `ledger-plan.json` counts it in US dollars, at most $15,
less with `TRIAL_PLAN_CAP`. At the limit requests are refused, never paid for at DeepSeek instead. Another model and
DeepSeek's own search still go to DeepSeek. Every request asks for zero data retention, which the Fast
variant does not offer. The first word takes about 2.4 s instead of 1.1 s (8 requests each, 2026-12-25). It is another route
to the model: do not switch in the middle of a comparison, and write down which one a result came from.

A branch that goes to `main` is made from `main`, not from here. To try it next to the real app, merge it and this
branch into a third one that is only built, never merged.

## Perfect memory first

`talk.py --beside page.txt` lays a page of your own beside one line of the person: a message of its own before the line,
gone with the next one, stored nowhere. Write by hand what she should have on her mind just then, and hear what the best
memory would be worth before building any of it. `--script` gives every line its own page or none, so the same talk can
be had with and without; `/page FILE` does it by hand.

## The page she finds by herself

She looks for one on every line (`backend/app/services/one_page.py`); `talk.py` shows it after the answer, `--no-page` goes without.

```bash
python trial/one/find.py /tmp/first first --build                          # twelve small pasts in two months of other talk, free
python trial/talk.py /tmp/first --new --real --max-tokens 16000            # try a `today` or a `trap` of trial/one/first.json
python trial/spend.py run trial/one/find.py /tmp/first first --times 3     # count, without answers
```

A path in place of `first` takes a file of your own in the same form. `--quiet trial/one/same-kind-first.json` asks about other things of the same kind. The first run on a
library reads all of it with the local embedder, some 30 ms an exchange.

## The ChatGPT plan

This branch lets at most 200 requests go to the plan, all together (`backend/app/services/trial_requests.py`). Every POST
to `api.openai.com` counts before it leaves: her words, subtitles, memory, titles, retries, and those that fail. At the
limit the caller gets a 429 with the code `trial_request_limit`. Scripts and the installed copy share one count,
`%LOCALAPPDATA%\amadeus-trial-openai-requests.json`; reinstalling or a fresh library does not reset it.

- Send real requests only from a branch that contains this one, over HTTP, with the backend's `httpx`. Another client or a
  WebSocket is not seen. After the first request, look whether the count moved.
- `python trial/plan.py` prints the count by purpose. `AMADEUS_TRIAL_REQUESTS=15` lowers the
  limit for one run.

`python trial/probe.py` is the first thing to run after signing in, on the Windows computer of the person, with the
sign-in of the installed copy. It carries its own limit of 15, makes the person set the weekly cap to 10% and look at the
credits before anything but one shortest request leaves, and writes what it found to
`%LOCALAPPDATA%\amadeus-trial-probe.json`, without tokens, addresses or the account. Started again, it goes on where it stopped.

`python trial/thirty.py` comes after that. It starts the backend of this checkout on a library of its own and talks thirty
rounds: eight looks back at old talks, two interruptions, one killed and restarted backend, one hour that ends the first
token. It counts to 180 with everything sent before. A subtitle is one request for each sentence or few, so how far 180
go depends on how much she says: everything but the plain talk of the last rounds is over by round 24. What it found lies in
`%LOCALAPPDATA%\amadeus-trial-thirty\result.json`, also when it stopped earlier; start it again to go on.
## The table

A fresh `table` copy opens with three working sheets left half way (`backend/app/services/trial_table.json`, played with the real
model): one waits for your guess, one hangs on two figures, on one she proposes another way. 图纸 → 出一道题，一起估 begins an empty
one. In a development backend, `AMADEUS_TRIAL=table` with a new data directory does the same.

## Libraries

The person in a trial copy is always `trial`, so a library made here opens in the installed copy when it is put into its `data` directory. In a browser, set
`VITE_AMADEUS_SESSION_ID=trial` for the same.

## Build the installer

Run the workflow "Windows release" on the branch. It builds the copy named in `which`, installs it, logs in, and checks
that the data directory of the real app was left alone. The installer is in the artifact `amadeus-windows-x64-<version>`.

Only made-up people belong in these experiments. No keys, no real conversations, no material of the original work.
