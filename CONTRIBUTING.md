# Contributing

Thanks for helping. Bug reports, fixes and documentation improvements are all welcome.

## Privacy comes first

This tool handles real people's names, attendance and chat. In code, tests, commits, issues, PRs and screenshots:

- Use made-up names and data only.
- Never add files from `data/`, a `config.toml`, a class list, a share link or a password.
- If private data slips in, tell the maintainer straight away. Deleting it in a later commit does not remove it from
  the git history.

## Set up

You need Windows and Python 3.13.

```powershell
git clone <repo-url>
cd zoom-tracker
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[windows,dev]"
.venv\Scripts\python -m pytest -q
```

The tests don't need a Zoom meeting.

## Building the installer

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -PayloadOnly   # the files to install: build\payload
powershell -ExecutionPolicy Bypass -File packaging\build.ps1                # build\ZoomTrackerSetup.exe
```

- The build takes the program from the last commit (`git archive HEAD`), so commit first.
- It downloads Python and the libraries and checks their SHA-256. The full build also needs
  [Inno Setup](https://jrsoftware.org/isinfo.php) 6.3 or newer.
- Releases are built only by GitHub Actions: pushing a `v1.2.3` tag, matching the version in `pyproject.toml`, makes a draft release.
- To update Python, Inno Setup or a library, change `packaging/versions.json` or `packaging/requirements.lock`.
- The payload test downloads too. Set `ZT_BUILD_DOWNLOADS` to a folder to keep the downloads between runs.

## Reporting a bug

Open an issue with:

- what you did, what you expected and what happened
- your Windows, Python and Zoom versions
- the relevant log lines, **with names replaced**

If Zoom changed its layout, an example of the row text helps most, such as
`Level 1, Asha Rao , Press Tab for more options.`

## Making a change

1. For anything large, open an issue first so we can agree on the approach.
2. Branch from `main`, for example `fix/room-parsing`.
3. Keep the change to one topic.
4. Add a test. A bug fix needs one that fails without the fix.
5. Run the full test suite.
6. Update the README, and AGENT.md if agents need to know.
7. Open a pull request saying what changed, why, and how you tested it. Mention whether you tried it in a live meeting.

## Ground rules for code

- **Stay read-only.** The recorders must not click, type, send messages, take focus or move the cursor in Zoom.
- **No audio or video capture.**
- **No new runtime dependencies** without discussing it first. Today there are only two: `uiautomation` and `psutil`.
- **Keep raw recordings compatible.** New code must still read old `.jsonl` files.
- Match the style around you: type hints, short docstrings, and comments that explain why.

## AI-assisted contributions

These are fine. Point your agent at [AGENT.md](AGENT.md), and read and test the result yourself before opening a PR.
