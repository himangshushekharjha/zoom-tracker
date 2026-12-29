"""Zoom-name symbol roles inferred per session (live_dashboard.infer_symbol_roles)."""
import importlib.util
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("tools_live_dashboard_symroles", TOOLS / "live_dashboard.py")
ld = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ld)

T0 = datetime(2026, 11, 4, 14, 15, tzinfo=timezone.utc)
SINCE = T0 - timedelta(minutes=5)


def test_bhn_like():
    syms = ["^"] + ["*"] * 63 + ["#"] * 11 + [""] * 20
    assert ld.infer_symbol_roles(syms) == {"^": "leader", "*": "participant", "#": "assistant"}


def test_star_leader_like():
    syms = ["*"] + ["%"] * 2 + ["#"] * 10 + [""] * 60
    assert ld.infer_symbol_roles(syms) == {"*": "leader", "%": "host", "#": "assistant"}


def test_both_singletons_caret_leads():
    r = ld.infer_symbol_roles(["^", "*"] + [""] * 30)
    assert r == {"^": "leader", "*": "assistant"}


def test_caret_with_three_people_is_assistant_no_leader():
    r = ld.infer_symbol_roles(["^"] * 3 + [""] * 40)
    assert r == {"^": "assistant"} and "leader" not in r.values()


def test_other_symbols_assistant():
    r = ld.infer_symbol_roles(["@", "$"] + [""] * 30)
    assert r == {"@": "assistant", "$": "assistant"}


def test_symbol_kind_strongest_with_roles():
    roles = {"^": "participant", "#": "assistant", "%": "host", "*": "leader"}
    assert ld.symbol_kind("# A", "^ A", roles=roles) == "assistant"
    assert ld.symbol_kind("# A", "*A", "% A", roles=roles) == "leader"
    assert ld.symbol_kind("^ A", roles=roles) == "participant"
    assert ld.symbol_kind("@ A", roles=roles) == "participant"


def test_strip_any_leading_symbol():
    assert ld.chat_key("@ Asha") == ld.chat_key("$Asha") == "asha"
    assert ld.rostermod.norm("&Asha K") == ld.rostermod.norm("Asha K")


def ts(sec):
    return (T0 + timedelta(seconds=sec)).isoformat()


def test_no_roster_final_build_uses_inferred_roles(tmp_path):
    d = tmp_path / "raw"
    d.mkdir()
    plain = [f"Plain{c}" for c in "ABCDEFGHIJ"]
    items = ["* Asha, Video on, Audio unmuted", "#Ravi, Video on", "# Ravi2, Video on", "#Ravi3, Video on",
             "% Staffer, Video on"] + [f"{n}, Video on" for n in plain]
    (d / "panel.jsonl").write_text("".join(json.dumps({"ts": ts(i * 30), "status": "ok", "items": items,
                                                       "expected": len(items)}) + "\n" for i in range(6)), encoding="utf-8")
    (d / "tiles.jsonl").write_text("".join(json.dumps({"ts": ts(i * 5), "status": "ok",
                                                       "tiles": ["PlainA, Active speaker"]}) + "\n" for i in range(18)),
                                   encoding="utf-8")
    page = ld.build(d, SINCE, final=True, export={}, seminar="X")
    body = re.sub(r"<(script|style).*?</(script|style)>", " ", page, flags=re.S)
    text = " ".join(re.sub(r"<[^>]+>", " ", body).split())
    team = text[text.index("Team ·"):]
    assert "Leader: Asha" in team and "Staff: Staffer" in team
    assert "Assisting group: Ravi, Ravi2, Ravi3" in team
    nums = {k: int(n) for k, n in re.findall(r"<button type=button class='nb[^']*' data-f='(\w+)'><b>(\d+)</b>", page)}
    assert (nums["att"], nums["team"], nums["zoom"]) == (10, 5, 15)  # the symbol people are hosts and helpers
