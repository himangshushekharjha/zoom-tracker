"""UiaReader against fake controls (no real Zoom or UI Automation call is made)."""
import pytest

from zt import uia_reader
from zt.sampler import WindowNotFound

ROW_A = "# Priya Sharma,(Host), Computer audio muted,Video on, Press tab for more options"
ROW_B = "^ Ravi Kumar, Computer audio unmuted,Video off, Press tab for more options"


class Ctl:
    def __init__(self, name="", kind="", children=(), header=None):
        self.Name, self.ControlTypeName, self._children, self._header = name, kind, list(children), header
        self.ProcessId = 1
        self.NativeWindowHandle = 1
        self.BoundingRectangle = type("R", (), dict(left=0, right=10, top=0, bottom=10))()

    def Exists(self, maxSearchSeconds=0):
        return True

    def GetChildren(self):
        return self._children

    def GetPattern(self, pattern_id):
        return None

    def ListControl(self, searchDepth=20):
        return self._list

    def TextControl(self, searchDepth=20, RegexName=""):
        return self._header if self._header is not None else NoCtl()


class NoCtl:
    Name = ""

    def Exists(self, maxSearchSeconds=0):
        return False


def window(rows, header=None):
    win = Ctl("Zoom Meeting", header=header)
    win._list = Ctl(kind="ListControl", children=[Ctl(r, "ListItemControl") for r in rows])
    return win


@pytest.fixture
def zoom(monkeypatch):
    def install(win):
        root = Ctl(children=[win])
        monkeypatch.setattr(uia_reader.auto, "GetRootControl", lambda: root)
        monkeypatch.setattr(uia_reader, "_is_zoom", lambda pid: True)
        monkeypatch.setattr(uia_reader, "_post_message", lambda *a: None)
        monkeypatch.setattr(uia_reader, "TOP_SETTLE_S", 0)
        monkeypatch.setattr(uia_reader, "SETTLE_TIMEOUT_S", 0)
    return install


def test_read_records_expected_from_header(zoom):
    zoom(window([ROW_A, ROW_B], header=Ctl("Participants (67)")))
    reader = uia_reader.UiaReader()
    assert len(reader.read()) == 2 and reader.expected == 67


def test_expected_is_none_without_header(zoom):
    zoom(window([ROW_A, ROW_B]))
    reader = uia_reader.UiaReader()
    reader.expected = 5
    reader.read()
    assert reader.expected is None


def test_empty_list_is_not_a_panel(zoom):
    zoom(window([]))
    with pytest.raises(WindowNotFound):
        uia_reader.UiaReader().read()


def test_rooms_reader_max_depth_default_and_config():
    assert uia_reader.UiaRoomsReader.from_config({}).max_depth == 12
    assert uia_reader.UiaRoomsReader.from_config({"max_depth": 20}).max_depth == 20


# --- wheel scrolling -------------------------------------------------------

class Rect:
    left, right, top, bottom = 100, 300, 200, 600


class ScrollingList:
    """A virtualized list: shows `view` rows starting at `offset`; wheel messages move it 1 row."""
    ControlTypeName = "ListControl"
    BoundingRectangle = Rect()

    def __init__(self, rows, view=5):
        self.rows, self.view, self.offset, self.max_offset = rows, view, 0, len(rows) - view

    def Exists(self, maxSearchSeconds=0):
        return True

    def GetChildren(self):
        return [Ctl(r, "ListItemControl") for r in self.rows[self.offset:self.offset + self.view]]

    def wheel(self, wparam):
        down = (wparam >> 16) == (-120 & 0xFFFF)
        self.offset = max(0, min(self.max_offset, self.offset + (1 if down else -1)))


def scrolling_zoom(monkeypatch, n, title="Zoom Meeting", header=None, view=5):
    rows = [f"Person {i:02d}, Computer audio muted,Video off, Press tab for more options" for i in range(n)]
    lst = ScrollingList(rows, view=view)
    win = Ctl(title, header=header)
    win._list = lst
    win.NativeWindowHandle = 4242
    root = Ctl(children=[win])
    posts = []

    def post(hwnd, msg, wparam, lparam):
        posts.append((hwnd, msg, wparam, lparam))
        lst.wheel(wparam)

    monkeypatch.setattr(uia_reader.auto, "GetRootControl", lambda: root)
    monkeypatch.setattr(uia_reader, "_is_zoom", lambda pid: True)
    monkeypatch.setattr(uia_reader, "_post_message", post)
    monkeypatch.setattr(uia_reader, "TOP_SETTLE_S", 0)
    monkeypatch.setattr(uia_reader, "SETTLE_TIMEOUT_S", 0)
    return lst, posts


def test_count_from_window_title_and_pages_merged_without_duplicates(monkeypatch):
    lst, posts = scrolling_zoom(monkeypatch, 23, title="Participants (23)")
    lst.offset = 7  # the user had scrolled down
    reader = uia_reader.UiaReader()
    rows = reader.read()
    assert reader.expected == 23
    assert [r.name for r in rows] == [f"Person {i:02d}" for i in range(23)]
    assert all(h == 4242 and m == uia_reader.WM_MOUSEWHEEL for h, m, _, _ in posts)
    assert {(l & 0xFFFF, l >> 16) for *_, l in posts} == {(200, 400)}  # list centre
    assert lst.offset == 0  # restored to the top


def test_count_from_header_text(monkeypatch):
    scrolling_zoom(monkeypatch, 12, header=Ctl("Participants (12)"))
    reader = uia_reader.UiaReader()
    assert len(reader.read()) == 12 and reader.expected == 12


def test_stops_at_the_bottom_when_header_overstates(monkeypatch):
    lst, posts = scrolling_zoom(monkeypatch, 11, title="Participants (40)")
    rows = uia_reader.UiaReader().read()
    assert len(rows) == 11
    assert len(posts) < 200  # terminated, did not spin until max_pages of big steps
    assert lst.offset == 0


def test_no_scrolling_when_everything_is_visible(monkeypatch):
    lst, posts = scrolling_zoom(monkeypatch, 5, title="Participants (5)")
    assert len(uia_reader.UiaReader().read()) == 5
    assert posts == []


def test_reads_110_people_through_a_4_row_panel(monkeypatch):
    scrolling_zoom(monkeypatch, 110, title="Participants (110)", view=4)
    reader = uia_reader.UiaReader()
    assert reader.max_pages >= 120
    assert [r.name for r in reader.read()] == [f"Person {i:02d}" if i < 100 else f"Person {i}" for i in range(110)]
