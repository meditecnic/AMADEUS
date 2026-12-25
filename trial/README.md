# Trial copies

An experiment that changes how she talks, a new thing to do together, or the turn engine is tried in a copy that is
installed **next to** the real app. This branch is the common start for such experiments. It is not meant for `main`.

| File | What it is for |
|---|---|
| `which` | The copy this branch builds: `her`, `table` or `live`. Set it in the first commit |
| `her.json`, `table.json`, `live.json` | Name and identifier of each copy |
| `spend.py` | The limit on what an experiment may spend at DeepSeek. Every real request goes through it |
| `world.py` | Makes a library that holds years of use, in seconds |
| `talk.py` | Says something to her on any library without the app, with a played or the real model |

## What a trial copy cannot touch

- **The data of the real app.** Its directory is `%LOCALAPPDATA%\com.amadeus.trial.<name>`, and it ignores `AMADEUS_DATA_DIR`.
- **Its keys.** They are kept in Windows under `AmadeusTrial/`, one set for all three copies.
- **Its updates.** A trial copy never looks for one and is not signed as one.

The installer closes a running Amadeus, because both have the same program name. Nothing is lost, but close it first.

## Begin

Python 3.14, as for the backend.

```bash
python3.14 -m venv backend/.venv && . backend/.venv/bin/activate && pip install -r backend/requirements.txt
python trial/world.py /tmp/year --days 365                 # copy a library to try the same line twice
python trial/talk.py /tmp/year "在干嘛"                    # a played model, free
TRIAL_CAP=5 python trial/talk.py /tmp/year "在干嘛" --real    # the real one; without TRIAL_CAP nothing is sent
python trial/spend.py                                      # what is spent so far
```

Commit `ledger.json`: a new machine goes on counting from it. The person in a trial copy is always `trial`, so a library
made here opens in the installed copy when it is put into its `data` directory. In a browser, set
`VITE_AMADEUS_SESSION_ID=trial` for the same.

## Build the installer

Run the workflow "Windows release" on the branch. It builds the copy named in `which`, installs it, logs in, and checks
that the data directory of the real app was left alone. The installer is in the artifact `amadeus-windows-x64-<version>`.

Only made-up people belong in these experiments. No keys, no real conversations, no material of the original work.
