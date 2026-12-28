import importlib.util
import pathlib


def _load_probe():
    path = pathlib.Path(__file__).parents[1] / "tools" / "probe_zoom.py"
    spec = importlib.util.spec_from_file_location("probe_zoom", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe = _load_probe()


def test_verdict_good_when_states_are_in_row_names():
    items = [("Asha Rao, Computer audio muted, Video off", []), ("Ravi, Video on", [])]
    assert probe.verdict(items) == "GOOD"


def test_verdict_partial_when_states_are_in_children():
    assert probe.verdict([("Asha Rao", ["Asha Rao", "Muted", "Video off"])]) == "PARTIAL"


def test_verdict_no():
    assert probe.verdict([]) == "NO"
    assert probe.verdict([("", [])]) == "NO"
    assert probe.verdict([("Asha Rao", ["Asha Rao"])]) == "NO"


def test_mask_hides_names_and_ids_keeps_states():
    masked = probe.mask("Asha Rao – 1042 (Host), Computer audio muted, Video off")
    assert masked == "A*** R** – #### (Host), Computer audio muted, Video off"


def test_expected_count_from_window_title():
    assert probe.expected_count(["Zoom Meeting", "Participants (212)"]) == 212
    assert probe.expected_count(["Zoom Meeting"]) is None
