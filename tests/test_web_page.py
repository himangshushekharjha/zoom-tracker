"""The page files (tools/web). Read as text: the browser behaviour is checked by hand."""
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import web_app  # noqa: E402

WEB = TOOLS / "web"
FILES = ("index.html", "app.css", "app.js")


def read(name):
    return (WEB / name).read_text(encoding="utf-8")


class Tags(HTMLParser):
    """Every start tag with its attributes, and whether it sits inside a <label>."""

    def __init__(self, text):
        super().__init__()
        self.tags, self.text_of, self._open, self._labels = [], {}, [], 0
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs), self._labels > 0))
        self._labels += tag == "label"
        self._open.append(tag)

    def handle_endtag(self, tag):
        self._labels -= tag == "label"

    def handle_data(self, data):
        if self._open and self._open[-1] in ("script", "style") and data.strip():
            self.text_of[self._open[-1]] = data


def test_page_uses_no_outside_resources():
    for name in FILES:
        assert not re.search(r"https?://|(?:src|href)=[\"']//|@import", read(name)), name


def test_no_inner_html():
    for name in FILES:
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert banned not in read(name), (name, banned)


def test_no_inline_script_or_style():
    page = Tags(read("index.html"))
    assert page.text_of == {}
    for tag, attrs, _ in page.tags:
        assert tag != "style", "a <style> block is blocked by the page's CSP"
        assert tag != "script" or attrs.get("src"), "inline script"
        assert not [a for a in attrs if a == "style" or a.startswith("on")], (tag, attrs)
    assert not re.search(r"\.style\b|setAttribute\(\s*['\"](?:style|on)", read("app.js"))


def test_every_input_has_a_label():
    page = Tags(read("index.html"))
    labelled = {attrs.get("for") for tag, attrs, _ in page.tags if tag == "label"}
    inputs = [(attrs, inside) for tag, attrs, inside in page.tags if tag in ("input", "textarea", "select")]
    assert len(inputs) >= 4  # seminar, pasted list, file, stop time
    for attrs, inside in inputs:
        assert inside or attrs.get("id") in labelled, attrs
    script = read("app.js")
    assert not re.search(r"(?:createElement|make)\(\s*['\"](?:input|textarea)", script)
    # the attendance panel's name pickers: made in one place, which names them
    assert len(re.findall(r"(?:createElement|make)\(\s*['\"]select", script)) == 1
    assert "select.setAttribute('aria-label', label)" in script


def test_every_route_used_exists():
    script = read("app.js")
    used = {(method.upper(), path) for method, path in re.findall(r"\b(get|post)\(\s*'(api/[^'?]*)", script)}
    used = {(method, "/" + path) for method, path in used}
    assert used <= set(web_app.ROUTES), used - set(web_app.ROUTES)
    assert {path for _, path in used} == {"/" + p for p in re.findall(r"'(api/[^'?]*)", script)}  # no other way
    assert {("GET", "/api/state"), ("GET", "/api/sessions"), ("GET", "/api/class-list"),
            ("POST", "/api/class-list/preview"), ("POST", "/api/class-list"), ("POST", "/api/start"),
            ("POST", "/api/stop"), ("POST", "/api/session/rebuild"), ("POST", "/api/session/delete"),
            ("GET", "/api/session/attendance"), ("POST", "/api/choice")} <= used
    for kind in ("html", "xlsx", "live", "email"):
        assert web_app._REPORT_RE.fullmatch(f"/report/2026-01-07-1500-demo-seminar/{kind}")
        assert f"reportUrl(id, '{kind}')" in script or f", '{kind}')" in script
    assert "'report/' + encodeURIComponent(id) + '/' + kind" in script
    referenced = re.findall(r"(?:src|href)=\"([^\"]+)\"", read("index.html"))
    assert referenced and {"/" + name for name in referenced} <= set(web_app.PAGE_FILES)
    # the page sits in a folder made up at each start: an address from the root would miss it
    for name in ("app.js", "index.html", "app.css"):
        assert not re.search(r"""['"`(]/(?:api|report|app\.|ping)""", read(name)), name


def test_every_id_the_script_uses_is_on_the_page():
    ids = [attrs["id"] for _, attrs, _ in Tags(read("index.html")).tags if "id" in attrs]
    assert len(ids) == len(set(ids))
    used = set(re.findall(r"\$\('([\w-]+)'\)", read("app.js")))
    assert used and used <= set(ids), used - set(ids)


def test_one_page_in_a_fixed_order():
    page = read("index.html")
    assert 'id="view-' not in page
    places = [page.index(f'id="{i}"') for i in ("seminar", "paste", "zoom", "locked", "action", "past")]
    assert places == sorted(places)
    assert "notice" not in page + read("app.js") + read("app.css")  # a cut-off recording is said once


def _luminance(colour):
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def test_one_light_look_with_readable_text():
    css = read("app.css")
    assert "color-scheme: light" in css and "prefers-color-scheme" not in css
    colours = dict(re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{6})", css))
    pairs = [(text, ground) for text in ("text", "text2", "muted", "accent", "good", "danger")
             for ground in ("bg", "surface")]
    pairs += [("onaccent", "accent"), ("onaccent", "danger"), ("warntext", "warnbg"), ("danger", "dangerbg"),
              ("text", "dangerbg")]
    for text, ground in pairs:
        high, low = sorted((_luminance(colours[text]), _luminance(colours[ground])), reverse=True)
        assert (high + 0.05) / (low + 0.05) >= 4.5, (text, ground)


@pytest.mark.parametrize("name", FILES)
def test_page_files_are_the_ones_the_server_serves(name):
    assert name in {file for file, _ in web_app.PAGE_FILES.values()}
    assert (WEB / name).is_file()


def test_stop_is_reachable_while_starting_and_the_chat_warning_stays_beside_stop():
    html = (Path(__file__).resolve().parent.parent / "tools" / "web" / "index.html").read_text(encoding="utf-8")
    recording_box = html[html.index('id="box-recording"'):html.index('id="box-building"')]
    line = "Press Stop before you end the Zoom meeting, so the last chat messages are saved."
    assert line in recording_box[:recording_box.index('id="stop-confirm"')]
    assert 'id="start-stop"' in html[html.index('id="box-start"'):html.index('id="box-recording"')]


def test_the_building_box_asks_for_the_meeting_to_stay_open():
    script, html = read("app.js"), (Path(__file__).resolve().parent.parent / "tools" / "web" / "index.html").read_text(
        encoding="utf-8")
    building = html[html.index('id="box-building"'):html.index("Past sessions</h2>")]
    line = "Keep the meeting and Chat open in Zoom until the report appears under Past sessions."
    assert f'<p id="building-keep" class="strong" hidden>{line}</p>' in building
    assert "$('building-keep').hidden = !active.keep_open;" in script


def test_the_page_shows_one_problem_and_marks_the_tab():
    script, page = read("app.js"), read("index.html")
    assert "'api/state?seminar=' + encodeURIComponent(seminarName())" in script
    assert "Carries on this evening's recording." in script
    assert "'Tip: '" not in script and "note($('rec-tip'), a.tip)" in script
    assert "note($('rec-stops'), a.stops)" in script and "CHECK ZOOM" in script
    assert "s.notes" in script
    banner = page[page.index('id="rec-banner"'):page.index('id="rec-alert"')]
    assert 'id="rec-stops"' in banner
