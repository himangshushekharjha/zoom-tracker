import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
spec = importlib.util.spec_from_file_location("tools_record_raw", TOOLS / "record_raw.py")
rr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rr)


def test_person_strips_after_first_comma():
    assert rr._person("# Meera Pillai,(Host), Computer audio muted") == "# Meera Pillai"
    assert rr._person("Solo") == "Solo"


def test_parse_rooms_members_and_flags():
    nodes = [
        [3, "TreeItemControl", "Level 0, Room 1, 6 participants"],
        [4, "TreeItemControl", "Level 1, # Chitralekha, (not joined)"],
        [4, "TreeItemControl", "Level 1, Meera Pillai, "],
        [3, "TreeItemControl", "Level 0, Room 2, 0 participants"],
        [3, "ButtonControl", "Close"],
    ]
    assert rr.parse_rooms(nodes) == [
        {"room": "Room 1", "count": 6, "members": [
            {"name": "# Chitralekha", "joined": False},
            {"name": "Meera Pillai", "joined": True}]},
        {"room": "Room 2", "count": 0, "members": []},
    ]


def test_parse_rooms_singular_and_empty():
    assert rr.parse_rooms([[1, "TreeItemControl", "Level 0, Room 9, 1 participant"]]) == [
        {"room": "Room 9", "count": 1, "members": []}]
    assert rr.parse_rooms([]) == []


def test_parse_rooms_orphan_member_ignored():
    assert rr.parse_rooms([[1, "TreeItemControl", "Level 1, X, "]]) == []


def test_classify_panel():
    c = rr.classify_panel
    assert c(None, 5, 5) == "ok"
    assert c(100, 98, 20) == "ok"            # within tolerance of 3
    assert c(100, 97, 20) == "ok"
    assert c(100, 96, 20) == "ok"
    assert c(100, 79, 20) == "partial"
    assert c(110, 2, 2) == "panel_collapsed"
    assert c(10, 3, 3) == "panel_collapsed"
    assert c(9, 3, 3) == "partial"           # below the collapsed threshold of 10
    assert c(10, 4, 4) == "partial"


def test_person_keeps_comma_names_apart():
    a = rr._person("Raghavan, Sarala, Computer audio muted,Video off, Press tab for more options")
    b = rr._person("Raghavan, Ravi,(Host), Computer audio unmuted,Video on")
    assert (a, b) == ("Raghavan, Sarala", "Raghavan, Ravi")
    assert len(rr._unique(["Raghavan, Sarala, Computer audio muted", "Raghavan, Ravi, Computer audio muted"])) == 2


def test_parse_rooms_comma_names():
    nodes = [[3, "TreeItemControl", "Level 0, Room 1, 3 participants"],
             [4, "TreeItemControl", "Level 1, Raghavan, Sarala, "],
             [4, "TreeItemControl", "Level 1, Raghavan, Ravi, (not joined)"],
             [4, "TreeItemControl", "Level 1, Solo"]]
    assert rr.parse_rooms(nodes)[0]["members"] == [
        {"name": "Raghavan, Sarala", "joined": True},
        {"name": "Raghavan, Ravi", "joined": False},
        {"name": "Solo", "joined": True}]


def test_append_survives_oserror(tmp_path, capsys):
    assert rr.append(tmp_path / "ok.jsonl", {"a": 1}) is True
    assert rr.append(tmp_path / "missing" / "x.jsonl", {"a": 1}) is False
    assert "append to x.jsonl failed" in capsys.readouterr().out


def test_session_dir_is_used_as_given(tmp_path, monkeypatch):
    mod = rr
    folder, used = tmp_path / "2026-01-07-1940-demo-seminar", []
    monkeypatch.setattr(mod, "tiles_step", lambda out, verbose: used.append(out) or [])
    monkeypatch.setattr(mod, "panel_step", lambda out, verbose, last: used.append(out))
    monkeypatch.setattr("sys.argv", ["record_raw.py", "--session-dir", str(folder), "--once",
                                     "--until", "2026-01-07T23:00:00+05:30"])
    assert mod.main() == 0
    assert used == [folder, folder] and folder.is_dir()


@pytest.mark.parametrize("with_dir", [False, True])
def test_a_past_stop_time(tmp_path, monkeypatch, with_dir):
    """Without --session-dir a past HH:MM stops at once, as before; with it, it means tomorrow."""
    reads = []

    def sleep(seconds):
        raise RuntimeError("still recording")

    monkeypatch.setattr(rr, "tiles_loop", lambda *a: None)
    monkeypatch.setattr(rr, "panel_step", lambda *a: reads.append(1))
    monkeypatch.setattr(rr.time, "sleep", sleep)
    where = ["--session-dir", str(tmp_path / "s")] if with_dir else ["--out", str(tmp_path)]
    monkeypatch.setattr("sys.argv", ["record_raw.py", "--until", "00:00", "--stop-file", str(tmp_path / "STOP"), *where])
    if with_dir:
        with pytest.raises(RuntimeError, match="still recording"):
            rr.main()
    else:
        assert rr.main() == 0
    assert reads == [1]


def test_read_panel_without_scroll_leaves_the_list_alone(monkeypatch):
    row = SimpleNamespace(ControlTypeName="ListItemControl", Name="Asha Demo, Computer audio muted")
    lst = SimpleNamespace(Exists=lambda maxSearchSeconds: True, GetChildren=lambda: [row])
    header = SimpleNamespace(Exists=lambda maxSearchSeconds: True, Name="Participants (30)")
    win = SimpleNamespace(Name="Zoom Meeting", ListControl=lambda searchDepth: lst,
                          TextControl=lambda searchDepth, RegexName: header)
    monkeypatch.setattr(rr, "wheel_collect", lambda *a: pytest.fail("scrolled"))
    panel = rr.read_panel([win], scroll=False)
    assert panel["status"] == "panel_collapsed" and panel["scrolled"] is False and panel["items"] == [row.Name]


def test_half_an_emoji_does_not_lose_a_read(tmp_path):
    path = tmp_path / "panel.jsonl"
    assert rr.append(path, {"items": ["Asha Demo \ud83d"]})
    assert json.loads(path.read_text(encoding="utf-8")) == {"items": ["Asha Demo ?"]}
