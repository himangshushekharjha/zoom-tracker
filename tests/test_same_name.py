"""Only the same name is counted by itself; a similar one goes to Notes. Made-up names."""
import pytest

from test_attendance import SEMINAR, aliases, now, people, save_list
from attendance import choose, whatsapp_text


def test_a_short_name_is_not_the_longer_one(tmp_path):
    save_list(tmp_path, "Asharani Demo", "Ravi Test")
    a = now(tmp_path, people("Asha"))
    assert a.attended == [] and a.not_joined == ["Asharani Demo", "Ravi Test"]
    assert a.unknown == [{"name": "Asha", "suggest": ["Asharani Demo"], "maybe_guest": False,
                          "note": "Asha joined, but isn't on the class list. Asharani Demo is on the list and "
                                  "hasn't joined. Same person?"}]
    assert "Asha" not in whatsapp_text(a, SEMINAR, "7 Jan 2026")


def test_the_longer_one_came_too(tmp_path):
    save_list(tmp_path, "Asharani Demo")
    a = now(tmp_path, people("Asha", "Asharani Demo"))
    assert a.attended == ["Asharani Demo"] and a.not_joined == []
    assert a.unknown[0]["note"] == ("Asha joined, but isn't on the class list. Asharani Demo is already in. "
                                    "Same person?")


def test_at_most_three_candidates_those_not_joined_first(tmp_path):
    save_list(tmp_path, "Asha Demo", "Asharani Demo", "Ashank Test", "Ashavari Test", "Ashapurna Test")
    (u,) = now(tmp_path, people("Asha Demo", "Ash")).unknown
    assert len(u["suggest"]) == 3 and "Asha Demo" not in u["suggest"]
    assert u["note"].endswith("are on the list and haven't joined. Same person as one of them?")


@pytest.mark.parametrize("zoom, listed", [("Lakshmi R", "Lakshmi K"), ("Asha Rao", "Asha Ram"),
                                          ("Suresh Kumar", "Suresh Kumari"), ("Asha Dmo", "Asha Demo")])
def test_a_similar_name_is_never_counted(tmp_path, zoom, listed):
    save_list(tmp_path, listed)
    a = now(tmp_path, people(zoom))
    assert a.attended == [] and a.not_joined == [listed]
    assert a.unknown[0]["suggest"] == [listed] and listed in a.unknown[0]["note"]


def test_nothing_close_has_no_note(tmp_path):
    save_list(tmp_path, "Asha Rao", "Ravi Kumar")
    a = now(tmp_path, people("Meena Kumar", "Office phone"))  # a shared surname alone is not close
    assert [(u["name"], u["suggest"], u["note"]) for u in a.unknown] == [
        ("Meena Kumar", [], ""), ("Office phone", [], "")]


def test_a_guest_name_keeps_its_rules_and_has_no_note(tmp_path):
    save_list(tmp_path, "Asha Demo")
    a = now(tmp_path, people("Asha Dmo / Ravi"))
    assert a.attended == [] and a.unknown[0]["maybe_guest"] and a.unknown[0]["note"] == ""


@pytest.mark.parametrize("zoom", [
    "asha rao", "ASHA  RAO", "  Asha   Rao ", "Asha.Rao", "Asha_Rao", "Asha-Rao", "AshaRao", "Rao, Asha",
    "# Asha Rao", "*02 Asha Rao", "12. Asha Rao", "Asha Rao (Host)", "Asha Rao (Co-host, me)", "Asha Rao (she/her)",
    "Asha Rao \u2764\ufe0f", "Asha\u200d Rao",
])
def test_the_same_name_matches_by_itself(tmp_path, zoom):
    save_list(tmp_path, "Asha Rao")
    assert now(tmp_path, people(zoom)).attended == ["Asha Rao"]


@pytest.mark.parametrize("zoom", ["Asha Rao (iPad)", "Asha Rao w/ iPad", "Dr Asha Rao", "Asha Rao K"])
def test_anything_added_to_the_name_is_asked_about(tmp_path, zoom):
    save_list(tmp_path, "Asha Rao")
    a = now(tmp_path, people(zoom))
    assert a.attended == [] and a.unknown[0]["suggest"] == ["Asha Rao"]


@pytest.mark.parametrize("listed, zoom", [
    ("राम", "रोम"), ("राम", "रमा"), ("आशा", "आश"), ("மாலா", "மலை"), ("José", "Jose"), ("Zoë Demo", "Zoe Demo"),
])
def test_marks_and_accents_keep_different_names_apart(tmp_path, listed, zoom):
    save_list(tmp_path, listed)
    assert now(tmp_path, people(zoom)).attended == []


@pytest.mark.parametrize("listed, zoom", [
    ("आशा डेमो", "* आशा  डेमो"), ("மாலா", "# மாலா (me)"), ("José Demo", "Jose\u0301 Demo"),
])
def test_names_in_other_scripts_match(tmp_path, listed, zoom):
    save_list(tmp_path, listed)
    assert now(tmp_path, people(zoom)).attended == [listed]


def test_two_people_with_the_same_name_are_asked_about(tmp_path):
    save_list(tmp_path, "Anil Shah", "Zara Shah", aliases="Shah family")
    a = now(tmp_path, people("Shah family"))
    assert a.attended == []
    assert a.unknown[0]["note"] == ("Shah family joined. Anil Shah and Zara Shah on the class list both go by that "
                                    "name. Same person as one of them?")


def test_same_person_is_remembered(tmp_path):
    save_list(tmp_path, "Asharani Demo")
    choose(tmp_path, SEMINAR, "Asha", "person", "Asharani Demo")
    assert aliases(tmp_path, "Asharani Demo") == "Asha"
    a = now(tmp_path, people("Asha"))  # next time
    assert a.attended == ["Asharani Demo"] and a.unknown == []


# ---- hosts and helpers known only by a symbol ----------------------------------------------------------

def test_a_symbol_helper_can_be_counted_and_undone(tmp_path):
    save_list(tmp_path, "Ravi Kumar")
    zoom = people("# Asha Demo", zoom_kind="assistant", marked=False) + people("Hari Host", zoom_kind="host", marked=True)
    a = now(tmp_path, zoom)
    assert a.team == ["Asha Demo", "Hari Host"]
    assert a.helpers == [{"name": "# Asha Demo", "shown": "Asha Demo", "suggest": [], "note": ""}]
    choose(tmp_path, SEMINAR, "# Asha Demo", "count")
    a = now(tmp_path, zoom)
    assert a.attended == ["Asha Demo"] and a.team == ["Hari Host"] and a.not_joined == ["Ravi Kumar"]
    assert "1. Asha Demo" in whatsapp_text(a, SEMINAR, "7 Jan 2026")
    choose(tmp_path, SEMINAR, "# Asha Demo", "undo")
    assert now(tmp_path, zoom).team == ["Asha Demo", "Hari Host"]


def test_a_symbol_helper_like_someone_on_the_list_has_a_note(tmp_path):
    save_list(tmp_path, "Asha Demo")
    a = now(tmp_path, people("# Asha Dmo", zoom_kind="assistant"))
    assert a.attended == [] and a.helpers[0]["note"].startswith("Asha Dmo joined, but isn't on the class list.")


@pytest.mark.parametrize("action", ["count", "skip"])
def test_a_choice_about_a_helper_does_not_take_in_a_guest_of_that_name(tmp_path, action):
    save_list(tmp_path, "Asha Rao")
    zoom = people("# Cora Demo", zoom_kind="assistant") + people("Cora Demo / Asha Rao")
    choose(tmp_path, SEMINAR, "# Cora Demo", action)

    def helper(a):
        return a.attended if action == "count" else a.skipped

    a = now(tmp_path, zoom)
    assert helper(a) == ["Cora Demo"] and [u["name"] for u in a.unknown] == ["Cora Demo / Asha Rao"]
    choose(tmp_path, SEMINAR, "Cora Demo / Asha Rao", "guest")  # a different person: the helper's choice stays
    a = now(tmp_path, zoom)
    assert helper(a) == ["Cora Demo"] and a.guests == ["Cora Demo / Asha Rao"]


def test_a_helper_and_a_guest_of_one_name_both_counted_are_two_people(tmp_path):
    zoom = people("# Cora Demo", zoom_kind="assistant") + people("Cora Demo / Asha Rao")
    choose(tmp_path, SEMINAR, "# Cora Demo", "count")
    choose(tmp_path, SEMINAR, "Cora Demo / Asha Rao", "count")
    assert len(now(tmp_path, zoom).attended) == 2


@pytest.mark.parametrize("steps", [
    [("# Cora Demo", "count"), ("Cora Demo / Asha Rao", "guest"), ("# Cora Demo", "undo")],
    [("Cora Demo / Asha Rao", "guest"), ("# Cora Demo", "count")],
])
def test_deciding_about_a_helper_leaves_the_guest_of_that_name_a_guest(tmp_path, steps):
    save_list(tmp_path, "Asha Rao")
    for name, action in steps:
        choose(tmp_path, SEMINAR, name, action)
    zoom = people("# Cora Demo", zoom_kind="assistant") + people("Cora Demo / Asha Rao")
    assert now(tmp_path, zoom).guests == ["Cora Demo / Asha Rao"]
