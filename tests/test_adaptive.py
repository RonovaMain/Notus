"""Window sizing rules (no Qt): the window fits small screens and the side panels fold away in narrow windows."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from notus.ui import adaptive as a  # noqa: E402


def main() -> None:
    # starts inside the screen, never bigger than the comfortable size
    assert a.fit_window(3840, 2160) == (1320, 840)
    w, h = a.fit_window(1366, 768)
    assert w <= 1366 and h <= 768 and h < 768 and w > 1000, (w, h)
    for aw, ah in ((1280, 720), (1024, 600), (800, 600), (640, 480), (500, 400)):
        w, h = a.fit_window(aw, ah)
        assert w <= aw and h <= ah, (aw, ah, w, h)             # never off-screen
        mw, mh = a.min_size(aw, ah)
        assert mw <= w and mh <= h and mw <= aw and mh <= ah
    print("PASS  the window starts inside the screen (1366x768, 1280x720, 1024x600 ...) and can shrink to a small size")

    # sidebar: full -> narrow -> icons only; boundaries are stable
    assert a.sidebar_mode(1320) == "full" and a.sidebar_mode(a.FULL_FROM) == "full"
    assert a.sidebar_mode(a.FULL_FROM - 1) == "narrow" and a.sidebar_mode(a.NARROW_FROM) == "narrow"
    assert a.sidebar_mode(a.NARROW_FROM - 1) == "compact" and a.sidebar_mode(640) == "compact"
    assert a.SIDEBAR_WIDTH["compact"] < a.SIDEBAR_WIDTH["narrow"] < a.SIDEBAR_WIDTH["full"]
    print("PASS  sidebar folds: full / narrow / icons only")

    # the chat page keeps >= 500 px for the conversation next to the 320 px parameters panel
    assert a.PARAMS_MIN_PAGE_WIDTH - 320 >= 500
    assert a.params_visible(True, 1100) and not a.params_visible(True, a.PARAMS_MIN_PAGE_WIDTH - 1)
    assert not a.params_visible(False, 2000)
    # at every window width the page is wide enough for its own minimum: window - sidebar >= 560
    for win in range(640, 1400, 20):
        page = win - a.SIDEBAR_WIDTH[a.sidebar_mode(win)]
        assert page >= 560 - 1 or win < 640, (win, page)
    print("PASS  the parameters panel folds below %d px; the conversation always gets at least 500 px" % a.PARAMS_MIN_PAGE_WIDTH)


if __name__ == "__main__":
    main()
