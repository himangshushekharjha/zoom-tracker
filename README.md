# Zoom Seminar Tracker

Tracks who attended a Zoom seminar, for how long, and who had their camera on, spoke, raised a hand or
chatted. It gives you a live dashboard during the session and an HTML + Excel report at the end.

It runs on one Windows PC that has joined the meeting as a normal participant, and **only reads the text
Zoom shows on screen** (through Windows UI Automation). No audio or video is recorded, and no Zoom
admin access, API key or bot is needed.

> **Privacy:** the data contains real people's names and chat messages. Tell participants what is measured.
> Never commit anything from `data/`, `config.toml` or a class list. They are gitignored.

## Quick start

You need Windows, Python 3.13 and the Zoom desktop app.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[windows,dev]"
```

Join the meeting in Zoom, open the **Participants** panel, then:

```powershell
.venv\Scripts\python tools\session.py --seminar "My Seminar" --until 22:00 --no-share
```

`--seminar` is required: it names the report and picks the class list. This starts the recorders and the live dashboard, stops at 22:00 and writes the final report.
**Command-line times are IST** (India Standard Time). A report shows times in the time zone saved with its session: IST for
sessions started from the command line and for recordings in plain date folders.

- `--until` earlier than now means tomorrow. Without `--until` it stops 12 hours after you start it.
- Each run gets its own folder, `data/raw/<session>/`, where `<session>` is `<date>-<HHMM>-<seminar>`.
  If a run is cut off (crash, power cut), starting the same seminar again within 12 hours continues it. Starting it
  again within an hour after it ended (Stop or its stop time) also carries on: same folder, one rebuilt report. The
  web page says so before you press Start.
- One session at a time. While a runner is still alive, including while it keeps the share link up after
  stopping, a second start is refused: run `stop_session.ps1` first.
- The PC is kept from sleeping while the session runs.
- Closing the runner's window ends the recording and the share link at once, with no final report. Start the
  same seminar again to continue it, or rebuild the report.

To stop early, press Ctrl+C in that window or run `powershell -File tools\stop_session.ps1`.
Stop before you end the Zoom meeting, so the last chat messages are saved.

People still in Zoom's waiting room don't count as present or joined; they count from when they are let in.
Whoever Zoom marks as host or co-host counts as a host, unless the class list gives them another role or their
Zoom-name symbol already shows one (a co-host who is a group's communicator stays its communicator).

## Before you start: Zoom checklist

- **Participants** panel open and tall.
- Zoom **not minimised**. It can sit behind other windows.
- PC plugged in and unlocked.
- **Chat** panel open, if you want chat in the report.
- Speaker view un-pinned, so Zoom shows who is speaking.
- During breakouts: **Breakout Rooms** window open, with **every room expanded by hand**.

Only programs named `Zoom` are read. A second meeting inside Citrix or another remote desktop is ignored.

## What the web page tells you while recording

One message at a time, the most serious first. It goes away by itself once solved, and the browser tab says
**NOT RECORDING** or **CHECK ZOOM** meanwhile. There is no sound or pop-up, so look at the tab now and then.

| When | The page says |
| --- | --- |
| The recording process is gone | Recording has stopped. Press Stop, then Start again. |
| The list recorder gave up after its restarts | Names stopped being recorded at 19:40. Press Stop, then Start again. |
| No complete list for 2 minutes, and the last two readings failed | why: the meeting seems to have ended, Zoom is minimised, the list is closed or hides people, or far fewer rows can be read than Zoom counts (under 80 %, and at least 4 short) |
| No complete list for 2 minutes, but only one reading failed | Zoom is slow to read. Still trying. (A chat or rooms message is shown instead; if the chat recorder gave up, both are said.) |
| A breakout room isn't expanded | Some breakout rooms are closed up. In the Breakout Rooms window, click the arrow next to each room. |
| Chat closed for 5 minutes | Chat is not being recorded. Open Chat in Zoom. |
| The numbers on the page are over 3 minutes old | Numbers are from 19:04. Recording goes on. |
| The chat recorder gave up | Chat stopped recording at 19:40. Everything else is still recorded. |

Five minutes before a stop time the page says "Stops at 21:30."

A time of more than 3 minutes without a complete reading of the list is named at the top of the report and under the
finished session ("Not recorded: 19:40-20:00.", with "the PC was asleep" when that was seen). It isn't counted as
time present, and nobody is marked as having left because of it. Someone first seen after it is shown as "Joined
between 19:01 and 19:20", and not as late if the gap began in the first 10 minutes. Breakout rooms are only claimed
when someone was seen in a room. In a reading more than 3 rows short, whoever is listed is there; whoever isn't
stays as before. A full reading settles at once that they left. So do 3 short readings in a row, but only if the rows
missing from all 3 are no more than the number by which Zoom's own count is below the people taken to be present
("left between 19:20 and 19:21"); if Zoom's count isn't below the number taken to be present, nobody is marked as
left. When it can't tell, people are kept as present until the next full reading. More than 3 minutes of only short readings is
named at the top and under the finished session ("Only part of the list could be read: 19:30-20:00."). Rows without a name are ignored.

## Class list (roster)

Optional. Without it you still get everyone's stats, but no "Not joined" list or groups.

Save it as `data/rosters/<seminar>.csv`, where `<seminar>` is the name in lower case with `-` for anything
that isn't a letter or digit. `"My Seminar"` becomes `data/rosters/my-seminar.csv`.

```csv
group,communicator,name,role,aliases,listed
1,Asha Rao,Asha Rao,communicator,,yes
1,Asha Rao,Ravi Kumar,member,Ravi K|R Kumar,yes
,,Priya Sharma,member,,yes
,Hosts & staff,Sam Host,staff,,yes
```

| Column | Meaning |
| --- | --- |
| `group`, `communicator` | Group number and its communicator; blank if there are none |
| `name` | Name as on the class list |
| `role` | `member`, `communicator` or `staff` |
| `aliases` | Other Zoom names for this person, separated by `\|` |
| `listed` | `yes` if on the official class list |

Small spelling differences match automatically. If someone still shows as "Not on roster", add their Zoom
name to `aliases`. Never add phone numbers. A `Guest / Inviter` name (not pronouns or `w/`) matches only when the part before the slash is
a listed name or alias. The live dashboard re-reads the class list on every refresh.

## Attendance numbers

The web page, the WhatsApp text, the live dashboard, the report, Excel and `people.csv` give the same numbers:

| Number | Who |
| --- | --- |
| Attended | People on the class list who joined, and anyone you marked **Count as participant** |
| Not joined | People on the class list who didn't, except those marked **Don't count** |
| Guests | Names you accepted as **Guest** (renames counted once) |
| Hosts and helpers | Not on the class list, known by a symbol or by Zoom's host mark |
| Not sorted | Names nobody has decided about yet (report and dashboard) |
| In Zoom | Everyone who was in the meeting (report) |

A person with several names or devices has the minutes of all of them joined: one after the other adds up, two at
once count once. A helper known only by a symbol can be moved with the same buttons as an unsorted name. After you
change a choice, the page offers **Rebuild** until the report matches.

## What you get

| Output | Where |
| --- | --- |
| Live dashboard (refreshes every 60 s) | `data/raw/<session>/dashboard.html`; when sharing is on, also at the local address the runner prints |
| Final report | `data/reports/<session>/report-<date>-<HHMM>.html` (`...-final.html` if rebuilt on a later day) |
| Excel workbook | same name, `.xlsx` |
| Copy for email | same name, ending `-email.html` (**Copy to email** on the web page downloads it) |
| CSVs | `people.csv` (one row per person, with what they are counted as), `chat.csv`, `events.csv` in the same folder |
| Live numbers and everyone seen | `live.json` in `data/raw/<session>/` (each refresh) and beside the final report |
| Choices made on the web page about unknown names | `data/rosters/<seminar>.choices.json` (a name matched to a person is also added to that class list as an alias) |
| Raw recordings and logs | `data/raw/<session>/*.jsonl`, `data/raw/<session>/logs/` |

**Sending by Gmail?** Attach the `-email.html` copy and the `.xlsx`. Gmail blocks the full HTML because its
Download Excel button rebuilds a file inside the browser, which looks like malware to mail filters.

### Rebuild a report

The raw recordings are kept, so you can rebuild at any time, for example after fixing the class list:

```powershell
.venv\Scripts\python tools\live_dashboard.py --final --session 2026-01-07-1900-my-seminar --no-email
```

`--date 2026-01-07` works too if there was only one session that day. Recordings made before sessions had their own
folders are in `data/raw/<date>/`; rebuild them with `--date`, `--since` and `--seminar`.

## Sharing the live dashboard

Without `--no-share`, `session.py` publishes the dashboard through a free Cloudflare quick tunnel and prints
the link (also saved in `data/raw/<session>/share_url.txt`).

- **Anyone with the link can see participant names.**
- It needs `cloudflared` on PATH or at `%USERPROFILE%\tools-bin\cloudflared.exe`. Without it, the session
  runs with no link.
- After the session the link shows the final report and closes an hour later (`--share-after MIN`).
- A new link sometimes takes a while to start working (once, about an hour). Recording isn't affected.

## Emailing the report

1. `Copy-Item config.example.toml config.toml`, then set `[email] to` and `auto`.
2. Turn on 2-Step Verification for the sending Gmail account and create an **app password**, then:
   ```powershell
   setx ZT_GMAIL_USER "your.address@gmail.com"
   setx ZT_GMAIL_APP_PASSWORD "the16charapppassword"
   ```
   Open a new terminal afterwards.
3. Test it: `.venv\Scripts\python tools\live_dashboard.py --test-email`

With `auto = true` the report is emailed when a session ends. `--email` forces it, `--no-email` skips it, and
`--to a@example.com,b@example.com` changes the recipients for one run.

## How people are counted

- **Attended** means joined at any point. There is no minimum stay.
- **The class list decides roles.** For anyone not on it, the symbol before their Zoom name is used:

| Symbol | Role |
| --- | --- |
| `%` | Host |
| `^` or `*`, used by exactly one person | Leader |
| The most common symbol other than `%` and `#`, if at least 30% of people use it | Participant |
| `#`, and any other symbol | Assisting group |
| None | Participant |

- **`Guest / Inviter` names** (with a slash) are never treated as team, whatever symbol they start with.
- **Breakout rooms:** each participant is placed in the room they were seen in most often.

## Known limits

- Zoom's window layout can change with an update and break the reading. `tools/probe_zoom.py` shows what Zoom exposes.
- If a breakout room's title is missed in one reading, its people briefly show under the room above.
- A guest whose name is the same as a class-list name is matched to that person. Check guest counts by eye.
- Suggestions in Notes are only a help: two people can have similar names.
- The live dashboard loads its code once. Restart the session to see code changes there.

## Troubleshooting

| Problem | Try |
| --- | --- |
| Nobody is recorded | Open Participants, un-minimise Zoom, then check `data/raw/<session>/logs/record_raw.log` |
| No breakout data | Open the Breakout Rooms window and expand every room |
| No chat | Open the Chat panel. It is read at the start, every 20 minutes, when you open it after it was closed, and at the end |
| Share link doesn't open | Wait, or use the local address the runner printed, on the same PC |
| Someone shows as "Not on roster" or in Notes | Press **Same person** on the web page (or add their Zoom name to `aliases`), then rebuild the report |

## Scheduled weekly mode (older)

The `zt` package in `src/` is the original unattended version: it samples the Participants panel on a schedule,
merges volunteer "scribe" forms for discussion rooms, and emails a report. For most sessions use
`tools/session.py` above.

```powershell
Copy-Item config.example.toml config.toml     # then edit it
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1   # Wednesdays 18:55, local time
.venv\Scripts\python -m zt --config config.toml run                   # what the scheduler runs
.venv\Scripts\python -m zt --config config.toml report --session 2026-01-07 --no-email
.venv\Scripts\python -m zt --config config.toml import-raw --session 2026-01-07 [--with-rooms]
```

- It uses a separate, optional `roster.csv` next to `config.toml`, with columns `id,name`.
- Its own breakout-room reading is off (`[rooms] enabled = false`) because it hasn't been verified in a live meeting.
- `python -m zt sample --room room-7 --until 22:00` lets a team member record one room. Each laptop needs a
  unique `observer` in its `config.toml`.

### Scribe form (Google Forms, free)

Create a form with these questions; the titles must match exactly:

| Question | Type | Validation |
| --- | --- | --- |
| Session date | Short answer | Regex `^\d{4}-\d{2}-\d{2}$` (e.g. 2026-11-04), required |
| Room number | Short answer | Number, required |
| Your ID | Short answer | Number, required |
| IDs present | Paragraph | "Comma-separated IDs (the number after each name)" |
| IDs who spoke | Paragraph | same |
| IDs with camera on | Paragraph | same |

Responses → Link to Sheets. In the Sheet: File → Share → Publish to web → choose the responses
tab → **CSV** → Publish, tick "Automatically republish". Paste the link into `scribe.csv_url`.
The published CSV is readable by anyone with the link; it holds only IDs, no names.

## Project layout

| Path | What it is |
| --- | --- |
| `tools/session.py` | Runs a whole session: start here |
| `tools/record_raw.py`, `tools/record_chat.py` | Read-only recorders |
| `tools/live_dashboard.py` | Live page, final report and Excel content |
| `tools/roster.py`, `tools/rawnames.py` | Class-list matching and Zoom name parsing |
| `tools/xlsx.py`, `tools/serve_file.py` | Excel writer and local web server |
| `src/zt/` | Scheduled mode, plus the shared config and email code |
| `scripts/register_task.ps1` | Registers the weekly Windows task |
| `tests/` | Test suite |

Want to help? See [CONTRIBUTING.md](CONTRIBUTING.md). Using an AI coding agent? See [AGENT.md](AGENT.md).
