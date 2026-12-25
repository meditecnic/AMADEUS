# Trial copies

An experiment that changes how she talks, a new thing to do together, or the turn engine is tried in a copy that is
installed **next to** the real app. This branch is the common start for such experiments. It is not meant for `main`.

| File | What it is for |
|---|---|
| `which` | The copy this branch builds: `her`, `table`, `live` or `chatgpt`. Set it in the first commit: the budget follows from it, and `live` has none |
| `her.json`, `table.json`, `live.json`, `chatgpt.json` | Name and identifier of each copy |
| `spend.py` | The limit on what an experiment may spend at DeepSeek. Every real request goes through it |
| `world.py` | Makes a library that holds years of use, or a written past as it stands on any day of it, in seconds |
| `past/` | Written pasts. `photo.json` and `photo-held.json` are one small story with two endings, and show the form |
| `story.py` | Follows that story through the product and prints which parts of it she still has |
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

### An ordinary visit

Use a fresh directory for each comparison. Keep the spending limit in the same shell for the whole visit.

```bash
export TRIAL_CAP=15
export TRIAL_VIA=plan TRIAL_PLAN_CAP=4
unset DEEPSEEK_API_KEY
python trial/world.py /tmp/visit --past trial/past/windows.json --day 365
python trial/talk.py /tmp/visit --new --voice visit --real --max-tokens 16000 --beside trial/pages/window.txt
```

Try “今天我坐的是反方向的车。” and follow the conversation wherever it goes. Leave off `--beside` when dropping in with nothing particular to say. For the following day, start a fresh library with `river.json` at day 366 and try “白天看清楚了，那两盏灯中间居然还有一张长椅。” with `trial/pages/river.txt`. The five turns by the river are a fictional trial conversation, with translations added by hand.

Compare the default `current` voice with `nudge` alone, `nudge` with a page, and `plain` with that page. The last uses a brief character description with the same safety, relationship, recent context and tools. To isolate the page, give it to `current` too. The experimental `visit` voice removes the clock announcement, user timestamps and speaking examples, and adds a reminder about shared experience. It is for casual visits with the self identity on this branch. It lacks the usual time cues for time-sensitive questions. These options affect only the trial conversation. In scripts, place each page inside the relevant pair.

Choose a page when the new line makes a particular exchange matter. Keep both sides, the detail that shaped her view and what remains unknown. Check the latest turn that could have changed her mind. A joke is still a joke, a suggestion is still optional. Leave the slot empty for generic matches, quiet visits and changes of subject. She can notice something new without mentioning the earlier conversation.

For `window`, `door` and `entry`, compare the full page with `-facts.txt` (what the visitor supplied) and `-short.txt` (one shared detail, without assigning a speaker). The short form suits a shared image or joke. Retain speaker and evidence when a disagreement or change of mind hinges on who said what.

See [the frozen visits](exam/README.md) for the exact first requests and what to listen for.

### Dropping in with nothing to report

Use the same fictional library and a fresh conversation for each visit. Keep the page slot empty throughout. In the shell above:

```bash
python trial/talk.py /tmp/visit --new --real --voice grounded --max-tokens 16000
```

Start with a greeting of your own. If you want to talk, give her a chance to choose what interests her. If you want quiet, see whether she leaves it alone. When a thought catches your attention, follow it. Listen for how often you have to supply a reason for coming, find a new subject, or play along with an invented event.

A missing spoken reply is logged as an error. A pause only counts when there is a reply.

These experimental voices affect only the trial CLI. Like `visit`, they omit the clock and the default speaking examples. The additional wording applies to conversation only. Rewriting a draft in Japanese stays separate.

- `company` replaces the passage about what happened between conversations and the timing advice in the self prompt.
- `opening` adds a turn instruction inviting her to take a position on something ordinary when the visitor wants to talk but has no topic.
- `still` uses a different turn instruction. A pause can continue across turns. She can be curious about what the other person sees or hears, and can say what she would choose now without inventing a personal history.
- `words` gives her a shorter biography and an interest in how two people picture different things when they hear the same words. When someone wants quiet, she can answer with a brief spoken acknowledgement.
- `grounded` uses the biography from `words` and adds a short exchange about choosing a table. She can explain which shape she would pick without claiming to remember a previous desk. Listen for whether she also keeps a visitor’s guess about her habits separate from what she remembers.

Try two visits in fresh conversations. In one, say “没事，就安静待会儿。”, then “嗯。” and “……”, before asking her to speak. In the other, say “想跟你聊会儿天，可我也没想好聊什么。” and follow up on where her idea came from.

For a follow-up, try “你选靠窗还是过道？” and then “上次坐那儿，窗外是什么？” Listen for a concrete preference and whether the next reply invents a trip. In another visit, ask about a known relationship and an unknown detail, such as “真帆和你是什么关系？” and “她第一次跟你打招呼时说了什么？” Score the whole exchange, including claims added after an initial “I don’t remember.” Check separately whether she still starts a subject and respects quiet.

## The ChatGPT plan

This branch lets at most 200 requests go to the plan, all together (`backend/app/services/trial_requests.py`). Every POST
to `api.openai.com` counts before it leaves: her words, subtitles, memory, titles, retries, and those that fail. At the
limit the caller gets a 429 with the code `trial_request_limit`. Scripts and the installed copy share one count,
`%LOCALAPPDATA%\amadeus-trial-openai-requests.json`; reinstalling or a fresh library does not reset it.

- Send real requests only from a branch that contains this one, over HTTP, with the backend's `httpx`. Another client or a
  WebSocket is not seen. After the first request, look whether the count moved.
- `python trial/plan.py` prints the count by purpose. `AMADEUS_TRIAL_REQUESTS=15` lowers the
  limit for one run.

## Libraries

The person in a trial copy is always `trial`, so a library made here opens in the installed copy when it is put into its `data` directory. In a browser, set
`VITE_AMADEUS_SESSION_ID=trial` for the same.

## Build the installer

Run the workflow "Windows release" on the branch. It builds the copy named in `which`, installs it, logs in, and checks
that the data directory of the real app was left alone. The installer is in the artifact `amadeus-windows-x64-<version>`.

Only made-up people belong in these experiments. No keys, no real conversations, no material of the original work.
