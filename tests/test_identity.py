import pytest
from factories import smp

from zt.identity import (
    Identity, duplicate_names_in_cycle, identity_for_id, load_roster, parse_display_name, resolve,
)


@pytest.mark.parametrize("display,expected", [
    ("Priya Sharma – 1042", ("Priya Sharma", "1042")),
    ("Priya Sharma — 1042", ("Priya Sharma", "1042")),
    ("Priya Sharma-1042", ("Priya Sharma", "1042")),
    ("  Priya   Sharma  -  01042 ", ("Priya Sharma", "1042")),
    ("Jean-Paul Roy - 77", ("Jean-Paul Roy", "77")),
    ("Priya Sharma", ("Priya Sharma", None)),
    ("Priya's iPhone", ("Priya's iPhone", None)),
    ("1042", ("1042", None)),
])
def test_parse_display_name(display, expected):
    assert parse_display_name(display) == expected


def test_resolve_merges_spellings_of_same_id():
    ids = resolve(["Priya Sharma – 1042", "priya sharma-1042"], {})
    assert ids["Priya Sharma – 1042"].key == ids["priya sharma-1042"].key == "id:1042"
    assert ids["Priya Sharma – 1042"].flags == ()


def test_no_roster_means_no_naming_flag():
    ids = resolve(["# Priya Sharma"], {})
    assert ids["# Priya Sharma"] == Identity("name:# priya sharma", "# Priya Sharma", None, ())


def test_resolve_flags():
    roster = {"1042": "Priya Sharma", "7": "John Doe"}
    ids = resolve(["Priya Sharma – 1042", "Johnny - 7", "Ravi - 99", "Ravi", "Asha - 5", "Meera - 5"], roster)
    assert ids["Priya Sharma – 1042"].flags == ()
    assert ids["Johnny - 7"].flags == ("name_differs_from_roster",)
    assert ids["Johnny - 7"].name == "John Doe"
    assert ids["Ravi - 99"].flags == ("id_not_in_roster",)
    assert ids["Ravi"].flags == ("nonconforming_name",) and ids["Ravi"].key == "name:ravi"
    assert ids["Asha - 5"].flags == ("id_not_in_roster", "id_used_by_multiple_names")


def test_load_roster_handles_bom_zeros_and_bad_rows(tmp_path):
    path = tmp_path / "roster.csv"
    path.write_text("﻿id,name\n0042,  Asha  Rao \nabc,Bad\n", encoding="utf-8")
    assert load_roster(path) == {"42": "Asha Rao"}


def test_load_roster_missing(tmp_path):
    assert load_roster(tmp_path / "nope.csv") == {}
    assert load_roster(None) == {}


def test_identity_for_id():
    assert identity_for_id("7", {"7": "John Doe"}) == Identity("id:7", "John Doe", "7", ())
    assert identity_for_id("8", {"7": "John Doe"}).flags == ("id_not_in_roster",)
    assert identity_for_id("8", {}).name == "(ID 8)"


def test_duplicate_names_in_cycle():
    samples = [smp(0, 0, "Rahul"), smp(0, 0, "Rahul"), smp(1, 5, "Rahul"), smp(0, 0, "Asha - 5")]
    assert duplicate_names_in_cycle(samples) == {"Rahul"}
