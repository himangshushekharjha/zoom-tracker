# Notes for AI coding agents

Zoom Tracker reads the Zoom desktop app's on-screen text on Windows and turns it into attendance reports.
[README.md](README.md) covers usage; this file covers what an agent needs to run and change it safely.

## Hard rules

- **Never commit or publish real participant data:** nothing from `data/`, no `config.toml`, no class lists, no
  names copied from a recording. Use made-up names in tests, comments, docs, issues and PRs.
- **The recorders stay read-only.** They may read UI Automation and post wheel messages to scroll. They must never
  click, type, send, take focus or move the cursor.
- **Don't delete or rewrite raw recordings** (`data/raw/`, or `%LOCALAPPDATA%\ZoomTrackerData\raw\` when installed).
  Reports can be rebuilt from them; the recordings can't be recreated.
- **Don't email or share without being asked.** Use `--no-email` when rebuilding. `session.py` publishes a public link
  unless `--no-share` is given, and emails if `config.toml` has `auto = true`.
- **The page stays local.** The server binds 127.0.0.1 only and the page loads nothing from the internet.
- **Runtime dependencies are `uiautomation` and `psutil`.** Don't add one without agreement.

## Commands

```powershell
.venv\Scripts\python -m pip install -e ".[windows,dev]"
.venv\Scripts\python -m pytest -q
.venv\Scripts\python tools\app.py                                          # the web page, from source
.venv\Scripts\python tools\session.py --seminar "<Name>" --until HH:MM --no-share   # long-running: run in the background
powershell -File tools\stop_session.ps1
.venv\Scripts\python tools\live_dashboard.py --final --session <session> --no-email
```

Command-line times are IST; sessions started from the page use the PC's time zone. Timestamps in the raw files are
UTC.

## Starting a session for someone

1. Check that Zoom is in the meeting and the class list exists (`data/rosters/<slug>.csv`).
2. Start `session.py` in the background.
3. Confirm it works: the newest line of `data/raw/<session>/panel.jsonl` should have `"status": "ok"` and about as
   many `items` as `expected`. A single failed read is normal.
4. If sharing was asked for, the link is in `data/raw/<session>/share_url.txt`. Open it before saying it works.

## How it fits together

```
app.py -> web_app.py (server, web/) -> recording.py -> session.py
session.py -> record_raw.py     -> panel.jsonl, tiles.jsonl, rooms.jsonl
           -> record_chat.py    -> chat.jsonl
           -> live_dashboard.py -> dashboard.html, then (--final) reports/<session>/
```

- `session_store.py` owns the data folders: `raw/<session>/` (with `session.json`), `reports/<session>/`,
  `rosters/`. `<session>` is `<date>-<HHMM>-<seminar>`; old recordings are in plain `<date>` folders. The data folder
  is `%LOCALAPPDATA%\ZoomTrackerData` for an installed copy (`installed.marker` beside `tools`), else `data/`.
- `attendance.summarise` alone counts. The page, report, Excel, CSV and `live.json` all take its answer; don't count
  anywhere else.
- `roster.py` matches Zoom names to the class list: same name, alias, same words reordered or run together. A name
  that is only similar is left open with a note for the user. `class_list.py` reads pasted or uploaded lists.
- `rawnames.py` parses Zoom's row text. It is stdlib-only so that the dashboard and tests don't need Zoom.
- `zoom_check.py` says whether Zoom is ready; `xlsx.py` writes Excel; `serve_file.py` is the shared page's server.
- `src/zt/` is the older scheduled mode. The live tools use only its config and email modules.

## The page's server

- `app.py` runs one copy at a time and writes `app.json` (port, path, token) in the data folder. Everything except
  `/ping` sits under a random path made at each start, and needs the token or its cookie.
- API routes are in `web_app.ROUTES`: `GET /api/state`, `/api/sessions`, `/api/class-list`,
  `/api/session/attendance`; `POST /api/class-list/preview`, `/api/class-list`, `/api/choice`, `/api/start`,
  `/api/stop`, `/api/session/rebuild`, `/api/session/delete`, `/api/open-data`, `/api/quit`. Reports are at
  `/report/<session>/<html|xlsx|live|email>`.
- Seminar names and Zoom names are untrusted text: keep the escaping in the page, report and CSV.

## Installer and workflows

- `packaging/build.ps1` builds `ZoomTrackerSetup.exe` from the last commit; `installer.iss` is per user.
  Versions are pinned in `packaging/versions.json` and `requirements.lock`.
- `app.py --quit` and its exit codes are what a newer installer asks an older copy; keep them stable.
- `.github/workflows/test.yml` runs the tests; `release.yml` makes a draft release from a `v*` tag.

## Things that are easy to get wrong

- **Room rows vary.** Zoom may add `, Press Tab for more options.` or `(not joined)` to a name. Always go through
  `parse_member`. The dashboard re-parses the raw `nodes`, so a parser fix also repairs old recordings.
- **Room titles go missing** in some reads. Trust the most-seen room across reads, not a single read.
- **During breakouts the Participants panel lists only the main room.** A sudden drop is not people leaving.
- **Symbols have no fixed meaning.** `infer_symbol_roles` works them out per session; class-list roles win.
- **`Guest / Inviter` names are guests**, whatever symbol they start with. Guests often rename themselves, so merge by
  the part before the slash when counting.
- **The email copy must have no embedded workbook or Blob download**, or Gmail blocks it. A test covers this.
- **The live page keeps the code it started with.** The final report runs in a new process and gets the latest code.

## Before you finish

Run the full test suite, add a test for any bug you fixed, and update the README if usage changed.
Contribution rules are in [CONTRIBUTING.md](CONTRIBUTING.md).
