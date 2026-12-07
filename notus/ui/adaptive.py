"""Window sizing rules (plain functions, no Qt, so they can be tested): how big the window starts and when the side
panels fold away. The Qt side lives in main_window.py / chat_page.py."""
from __future__ import annotations

WANT_W, WANT_H = 1320, 840          # comfortable size on a big screen
MIN_W, MIN_H = 640, 480             # the window can be shrunk this far; pages scroll instead of overflowing

# sidebar modes by window width
FULL_FROM = 1100                    # >= : full sidebar with the chat list (250 px)
NARROW_FROM = 760                   # >= : narrower sidebar (200 px); below: icons only (64 px)
SIDEBAR_WIDTH = {"full": 250, "narrow": 200, "compact": 64}

PARAMS_MIN_PAGE_WIDTH = 820         # the chat page hides the parameters panel when it is narrower than this


def fit_window(avail_w: int, avail_h: int) -> tuple[int, int]:
    """Initial window size: the comfortable one, but never more than ~92 % of the usable screen (and never off-screen)."""
    w = max(min(MIN_W, avail_w), min(WANT_W, int(avail_w * 0.92)))
    h = max(min(MIN_H, avail_h), min(WANT_H, int(avail_h * 0.92)))
    return w, h


def min_size(avail_w: int, avail_h: int) -> tuple[int, int]:
    """Minimum window size: small, but never bigger than the screen itself."""
    return min(MIN_W, avail_w), min(MIN_H, avail_h)


def sidebar_mode(window_width: int) -> str:
    if window_width >= FULL_FROM:
        return "full"
    if window_width >= NARROW_FROM:
        return "narrow"
    return "compact"


def params_visible(user_wants: bool, page_width: int) -> bool:
    """The parameters panel (320 px) shows only if the person wants it AND the chat page is wide enough for it."""
    return bool(user_wants) and page_width >= PARAMS_MIN_PAGE_WIDTH
