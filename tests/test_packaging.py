"""The installer build and the GitHub workflows. No Inno Setup, GitHub or Zoom."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PACKAGING = REPO / "packaging"
WORKFLOWS = REPO / ".github" / "workflows"


def build(tmp_path, *options):
    """build.ps1 into tmp_path/out."""
    downloads = os.environ.get("ZT_BUILD_DOWNLOADS") or str(tmp_path / "downloads")
    return subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PACKAGING / "build.ps1"), *options,
         "-Out", str(tmp_path / "out"), "-Downloads", downloads, "-Python", sys.executable],
        capture_output=True, text=True, errors="replace", timeout=600,
        # inherited from PowerShell 7 (the shell of a GitHub step), it hides Windows PowerShell's own modules
        env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"})


def test_actions_are_pinned_to_commits():
    uses = [m for f in WORKFLOWS.glob("*.yml") for m in re.findall(r"uses:\s*(.+)", f.read_text(encoding="utf-8"))]
    assert uses
    for line in uses:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", line.strip()), line


def test_lock_has_hashes_for_every_package():
    text = (PACKAGING / "requirements.lock").read_text(encoding="utf-8").replace("\\\n", " ")
    lines = [x.strip() for x in text.splitlines() if x.strip() and not x.startswith("#")]
    for line in lines:
        assert re.fullmatch(r"[a-z]+==[\d.]+(\s+--hash=sha256:[0-9a-f]{64})+", line), line
    assert sorted(x.split("==")[0] for x in lines) == ["comtypes", "psutil", "uiautomation"]


def test_versions_have_sha256():
    versions = json.loads((PACKAGING / "versions.json").read_text(encoding="utf-8"))
    hosts = {"python": "https://www.python.org/ftp/python/",
             "innosetup": "https://github.com/jrsoftware/issrc/releases/download/"}
    assert set(versions) == set(hosts)
    for name, entry in versions.items():
        assert re.fullmatch(r"\d+\.\d+\.\d+", entry["version"])
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        assert entry["url"].startswith(hosts[name]) and entry["version"].split(".")[-1] in entry["url"]
    assert versions["python"]["version"].startswith("3.13.")
    assert versions["python"]["url"].endswith("-embed-amd64.zip")


def test_only_release_job_can_write():
    assert {p.name for p in WORKFLOWS.glob("*.yml")} == {"release.yml", "test.yml"}
    for path in WORKFLOWS.glob("*.yml"):
        head, jobs = path.read_text(encoding="utf-8").split("\njobs:\n")
        assert "\npermissions:\n  contents: read\n" in head, path.name
        blocks = re.split(r"(?m)^(?=  [\w-]+:$)", jobs)
        writers = [b for b in blocks if re.search(r":\s*write\b|write-all", b)]
        if path.name == "release.yml":
            assert writers == [blocks[-1]] and "contents: write" in blocks[-1]
            assert "--draft" in blocks[-1] and "uses: actions/checkout" not in blocks[-1]
        else:
            assert not writers, path.name


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("git"), reason="the build is for Windows")
def test_payload_has_no_data_or_docs(tmp_path):
    """Downloads Python and the wheels, unless ZT_BUILD_DOWNLOADS already holds them."""
    out = tmp_path / "out"
    built = build(tmp_path, "-PayloadOnly")
    assert built.returncode == 0, built.stdout + built.stderr
    payload = out / "payload"
    assert sorted(p.name for p in payload.iterdir()) == [
        "README.md", "icon.ico", "installed.marker", "python", "src", "tools"]
    tracked = subprocess.run(["git", "ls-tree", "-r", "--name-only", "HEAD", "tools", "src"], cwd=REPO,
                             capture_output=True, text=True, check=True).stdout.split()
    shipped = [p.relative_to(payload).as_posix() for d in ("tools", "src") for p in (payload / d).rglob("*")
               if p.is_file()]
    assert sorted(shipped) == sorted(tracked)
    paths = (payload / "python" / "python313._pth").read_bytes().split()
    assert paths == [b"python313.zip", b".", b"Lib\\site-packages", b"..\\tools", b"..\\src"]
    ran = subprocess.run([str(payload / "python" / "python.exe"), "-c",
                          "import app, web_app, session, zt.config, psutil, uiautomation; print(app.__file__)"],
                         cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stderr
    assert Path(ran.stdout.strip()) == payload / "tools" / "app.py"


@pytest.mark.skipif(sys.platform != "win32", reason="the build is for Windows")
def test_build_refuses_a_version_the_project_does_not_have(tmp_path):
    built = build(tmp_path, "-PayloadOnly", "-Version", "9.9.9")
    assert built.returncode != 0 and "pyproject.toml" in built.stdout + built.stderr
    assert not (tmp_path / "out" / "payload").exists()


def test_no_one_line_run_holds_a_colon_and_a_space():
    """Unquoted, such a value is not YAML, and GitHub rejects the whole file."""
    for path in WORKFLOWS.glob("*.yml"):
        for value in re.findall(r"(?m)^\s*(?:- )?run:[ \t]+(.+)$", path.read_text(encoding="utf-8")):
            assert value[0] in "|>\"'" or ": " not in value, f"{path.name}: {value}"
