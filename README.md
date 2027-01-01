# Zoom Tracker

Zoom Tracker records who came to your Zoom seminar, and for how long. It runs on your own PC and reads only
what Zoom shows on screen. It records no sound or video.

You get:

- **Attendance:** who attended and who didn't join, with a text you can copy for WhatsApp.
- **A report:** a page with each person's time, camera, speaking, raised hands and chat.
- **An Excel file** with the same numbers.

## What you need

64-bit Windows 10 or 11, and the Zoom desktop app in English

## Install

1. Download `ZoomTrackerSetup.exe` from this repository's [Releases page](../../releases). Don't use a copy from
   anywhere else.
2. Run it. Windows will probably warn you that the app is unknown ("Windows protected your PC"). Click
   **More info**, then **Run anyway**.
3. Follow the setup steps. You get a **Zoom Tracker** icon on the desktop and in the Start menu.

Why the warning? The installer isn't signed, because that needs a paid certificate. If Windows blocks it and
there is no **Run anyway**, your PC may have Smart App Control on, which has no way to allow a single app.

**Check the download (optional).** Also download `SHA256SUMS.txt` from the same release. Open PowerShell and run:

```powershell
Get-FileHash $HOME\Downloads\ZoomTrackerSetup.exe -Algorithm SHA256
```

The long code under **Hash** must be the same as the one in `SHA256SUMS.txt`. Capitals and small letters don't
matter. If it differs, delete the file and don't run it.

## Record a seminar

1. **Get Zoom ready.** Join the meeting. Open **Participants** and **Chat**, and leave both open. Make the
   Participants list tall. Other windows can sit on top, but don't minimise Zoom. In speaker view, don't pin a
   video, or it can't be seen who is speaking. If you use breakout rooms, keep the **Breakout Rooms** window
   open with every room expanded.
2. **Open Zoom Tracker** from its icon. A page opens in your web browser. In **1. Seminar name**, type the name.
3. **Add the class list** in **2. Class list** (optional). Paste the names, one per line, or upload a `.csv`,
   `.txt` or `.xlsx` file. Press **Save list**. It is saved for that seminar name.
4. **Press Start recording** when **3. Zoom** says **Zoom is ready.** If it isn't ready, the button says
   **Start anyway**. **Stop at (optional)** takes a time such as 21:30. Without one, recording stops by itself
   after 12 hours.
5. **Press Stop, then Yes, stop, before you end the meeting.** Keep the meeting and **Chat** open until the
   report appears under **Past sessions**: the last chat messages are read after Stop. There you get **Report**,
   **Excel**, and **Copy to email** (only a download for you to attach; nothing is sent). For the WhatsApp text,
   press **Attendance**, then **Copy for WhatsApp**.

While it records, keep the PC plugged in, unlocked, with the lid open; Zoom Tracker keeps it from going to sleep.
You can close the page: recording carries on. Look at it now and then: it says what is wrong, and its browser tab
shows **NOT RECORDING** or **CHECK ZOOM**. There is no sound or pop-up.

With the report ready, the same seminar name carries that recording on for an hour after Stop. A recording cut
off before Stop carries on if it started less than 12 hours ago.

## What the numbers and Notes mean

| Number | Meaning |
| --- | --- |
| Here now | In the meeting at the last reading |
| Joined | While recording: how many count as Attended so far |
| Attended | People on the class list who joined, and anyone you marked **Count as participant**. There is no minimum time |
| Not joined | People on the class list who didn't join |
| Guests | Names you marked as **Guest** |
| Hosts and helpers | Not on the class list: Zoom's hosts, and team members known by a symbol before their Zoom name, such as `# Hema Demo` |
| Not sorted | Names nobody has decided about yet (the page says they are **still open**) |
| In Zoom | Everyone who was in the meeting (in the report) |

Without a class list there is no **Not joined**, and **Attended** is everyone except hosts, helpers, names written
as `Guest / Inviter` (such as `Meena / Ravi Demo`: Meena, invited by Ravi), and names you marked **Guest** or
**Don't count**.

A Zoom name matches the class list only if it is the same name (capitals, symbols, numbers and pronouns don't matter),
a name you matched before, the same words in another order, or the words run together.

Press **Attendance** on a session to see the names still open (for a report that is just ready they already
show). The heading says **Notes** (names that look like someone on the class list), **Unsorted names**, or **Notes
and unsorted names**. To correct names:

- **Same person:** first choose who in **Pick from the class list…** (needs a class list).
- **Guest** or **Don't count:** press it beside the name.
- A helper: **Count as participant**, under **Hosts and helpers**, or under **Notes** if they have a note there.
- Someone counted by mistake: **Don't count**, under **Attended**.
- A guest who changed their name: under **Guests**, choose in **Same guest as…**, then press **Merge**.

**Undo**, under **Your choices**, takes a choice back. Then press **Rebuild**, so the report matches.

A report may say **Not recorded** with two times: the list couldn't be read then, that time isn't counted, and
nobody is marked as having left because of it. **Only part of the list could be read** means some names were out
of reach then: those listed are counted as there, the others stay as they were.

**What it can't do:**

- It knows only what Zoom shows on screen.
- Two people with the same Zoom name, or names that differ only in numbers or symbols, may be counted as one.
- A guest with the same name as someone on the class list is counted as that person.
- A Zoom update can change the screen and stop the reading.

## Privacy

- **Tell participants that their attendance and chat are recorded.**
- Everything stays on this PC, in `%LOCALAPPDATA%\ZoomTrackerData`.
- The page sends nothing out.
- Recordings stay until you press **Delete** on a session, or choose **Yes** when you uninstall. **Delete**
  removes that recording and its report. The class list and your choices about names are kept, and copies you
  downloaded stay in Downloads.

## Update or uninstall

- **Update:** download the new `ZoomTrackerSetup.exe` and run it. Your data is kept.
- **Uninstall:** in Windows Settings, open the list of installed apps and uninstall **Zoom Tracker**. It asks
  whether to delete your recordings, reports and class lists too. Your data is kept unless you choose **Yes**.

Press Stop and wait for the report before you do either.

## If something goes wrong

| You see | Do this |
| --- | --- |
| In Zoom, click Participants so the list is showing. | Click **Participants** in Zoom |
| Zoom is minimised. Bring its window back; it can sit behind other windows. | Bring the Zoom window back |
| Zoom is open, but its text can't be read. Zoom's language must be English. | Set Zoom's language to English |
| The Participants list is closed. Open it in Zoom. | Open **Participants** again |
| Chat is not being recorded. Open Chat in Zoom. | Open **Chat** |
| Some breakout rooms are closed up. | In the Breakout Rooms window, click the arrow next to each room |
| The meeting seems to have ended. Press Stop to get your report. | Press **Stop** |
| Recording has stopped. Press Start recording to carry on. | Press **Start recording** |
| Names stopped being recorded at 19:40. Press Stop, then Start again. | Do that |
| The recording was cut off. | Press **Finish the report**. Don't press **Delete** |
| The report couldn't be built. | Press **Finish the report**. Don't press **Delete** |
| Zoom Tracker isn't running. Open it from its icon. | Open it from the icon. A recording that was running is still going |
| Open Zoom Tracker from its icon. | Use the icon, not a bookmark: the page's address changes at each start |

The app closes by itself after 10 minutes without use, but not while it is recording or building a report.

---

## For developers / command line

The same recorders run from the command line. You need Python 3.13.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[windows,dev]"
.venv\Scripts\python tools\app.py      # the web page, from source; data goes to data\
.venv\Scripts\python tools\session.py --seminar "My Seminar" --until 22:00 --no-share
```

Never commit anything from `data/`, `config.toml` or a class list. They are gitignored.

### Sessions

- `--seminar` is required (unless `--session-id` is given): it names the report and picks the class list.
- **Command-line times are IST** (India Standard Time). A report shows times in the time zone saved with its
  session: IST for command-line sessions and plain date folders, the PC's own for sessions started from the page.
- `--until` earlier than now means tomorrow. Without it the session stops 12 hours after you start it.
- Each run gets its own folder, `data/raw/<session>/`, where `<session>` is `<date>-<HHMM>-<seminar>`. If a run
  is cut off while recording, starting the same seminar again continues it if it started less than 12 hours ago. Starting it again
  within an hour after it ended carries on in the same folder, with one rebuilt report.
- One session at a time. While a runner is alive, including while it keeps the share link up after stopping, a
  second start is refused: run `stop_session.ps1` first.
- To stop early, press Ctrl+C or run `powershell -File tools\stop_session.ps1`. Closing the runner's window ends
  the recording and the share link at once, with no final report.
- Only programs named `Zoom` are read. A meeting inside Citrix or another remote desktop is ignored.

People in Zoom's waiting room, and invitees listed as not joined, don't count. Whoever Zoom marks as host or
co-host counts as a host, unless the class list gives them another role or their Zoom-name symbol already shows one.

### Class list file

`data/rosters/<seminar>.csv`, where `<seminar>` is the name in lower case with `-` for anything that isn't a
letter or digit: `"My Seminar"` becomes `data/rosters/my-seminar.csv`.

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

A `Guest / Inviter` name (not pronouns or `w/`) matches only when the part before the slash is a listed name or
alias. Never add phone numbers. The live dashboard re-reads the class list on every refresh.

### Roles from symbols

The class list decides roles. For anyone not on it, the symbol before their Zoom name is used:

| Symbol | Role |
| --- | --- |
| `%` | Host |
| `^` or `*`, used by exactly one person | Leader |
| The most common symbol other than `%` and `#`, if at least 30% of people use it | Participant |
| `#`, and any other symbol | Assisting group |
| None | Participant |

`Guest / Inviter` names are never treated as team. In breakout rooms each person is placed in the room they
were seen in most often. A person with several names or devices has all their minutes joined; two at once count
once.

### Short readings and gaps

A stretch of more than 3 minutes without a complete reading of the list is named at the top of the report and
under the finished session. Someone first seen after it is shown as "Joined between ... and ...". In a reading
more than 3 rows short, whoever is listed is there and whoever isn't stays as before. A person is marked as
left after a full reading, or after 3 short readings that agree with Zoom's own count.

### Outputs

| Output | Where |
| --- | --- |
| Live dashboard (refreshes every 60 s) | `data/raw/<session>/dashboard.html`; when sharing is on, also at the local address the runner prints |
| Final report | `data/reports/<session>/report-<date>-<HHMM>.html` (`...-final.html` if rebuilt on a later day) |
| Excel workbook | same name, `.xlsx` |
| Copy for email | same name, ending `-email.html` |
| CSVs | `people.csv`, `chat.csv`, `events.csv` in the same folder |
| Live numbers and everyone seen | `live.json` in `data/raw/<session>/` and beside the final report |
| Choices about unknown names | `data/rosters/<seminar>.choices.json` (a matched name is also added to the class list as an alias) |
| Raw recordings and logs | `data/raw/<session>/*.jsonl`, `data/raw/<session>/logs/` |

An installed copy uses `%LOCALAPPDATA%\ZoomTrackerData` instead of `data/`.

### Rebuild a report

```powershell
.venv\Scripts\python tools\live_dashboard.py --final --session 2026-01-07-1900-my-seminar --no-email
```

`--date 2026-01-07` works too if there was only one session that day. Recordings in plain date folders
(`data/raw/<date>/`) need `--date`, `--since` and `--seminar`.

### Sharing the live dashboard

Without `--no-share`, `session.py` publishes the dashboard through a free Cloudflare quick tunnel and prints the
link (also in `data/raw/<session>/share_url.txt` until the link closes).

- **Anyone with the link can see participant names.**
- It needs `cloudflared` on PATH or at `%USERPROFILE%\tools-bin\cloudflared.exe`. Without it there is no link.
- After the session the link shows the final report and closes an hour later (`--share-after MIN`).
- A new link sometimes takes a while to start working (once, about an hour). Recording isn't affected.

### Emailing the report

1. `Copy-Item config.example.toml config.toml`, then set `[email] to` and `auto`.
2. Turn on 2-Step Verification for the sending Gmail account, create an **app password**, then:
   ```powershell
   setx ZT_GMAIL_USER "your.address@gmail.com"
   setx ZT_GMAIL_APP_PASSWORD "the16charapppassword"
   ```
   Open a new terminal afterwards.
3. Test it: `.venv\Scripts\python tools\live_dashboard.py --test-email`

With `auto = true` the report is emailed when a command-line session ends. `--email` forces it, `--no-email`
skips it, and `--to a@example.com,b@example.com` changes the recipients for one run.

By hand in Gmail, attach the `-email.html` copy and the `.xlsx`. Gmail blocks the full HTML because its
Download Excel button rebuilds a file inside the browser, which looks like malware to mail filters.

### Troubleshooting

| Problem | Try |
| --- | --- |
| Nobody is recorded | Open Participants, un-minimise Zoom, then check `data/raw/<session>/logs/record_raw.log` |
| No breakout data | Open the Breakout Rooms window and expand every room |
| No chat | Open the Chat panel. It is read at the start, every 20 minutes, when you open it after it was closed, and at the end |
| Share link doesn't open | Wait, or use the local address the runner printed, on the same PC |

`tools/probe_zoom.py` shows what Zoom exposes. The live dashboard loads its code once: restart the session to
see code changes there.

### Building the installer

`powershell -ExecutionPolicy Bypass -File packaging\build.ps1` builds `build\ZoomTrackerSetup.exe` from the last
commit (needs Inno Setup 6.3 or newer). Pushing a `v*` tag runs the release workflow, which leaves a draft release. See
[CONTRIBUTING.md](CONTRIBUTING.md).

### Scheduled weekly mode (older)

The `zt` package in `src/` is the original unattended version: it samples the Participants panel on a schedule,
merges volunteer "scribe" forms for discussion rooms, and emails a report. For most sessions use the page or
`tools/session.py`.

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

#### Scribe form (Google Forms, free)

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

### Project layout

| Path | What it is |
| --- | --- |
| `tools/app.py`, `tools/web_app.py`, `tools/web/` | The app, its local server and the page |
| `tools/session.py` | Runs a whole session |
| `tools/record_raw.py`, `tools/record_chat.py` | Read-only recorders |
| `tools/live_dashboard.py` | Live page, final report and Excel content |
| `tools/attendance.py` | The one place that counts |
| `tools/roster.py`, `tools/class_list.py`, `tools/rawnames.py` | Name matching, class-list reading, Zoom name parsing |
| `tools/session_store.py` | Session folders |
| `packaging/`, `.github/workflows/` | Installer, tests and releases |
| `src/zt/` | Scheduled mode, plus the shared config and email code |
| `tests/` | Test suite |

Want to help? See [CONTRIBUTING.md](CONTRIBUTING.md). Using an AI coding agent? See [AGENT.md](AGENT.md).
