from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass


user32 = ctypes.windll.user32

SW_RESTORE = 9


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    left: int
    top: int
    width: int
    height: int


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _get_window_text(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, len(buf))
    return str(buf.value).strip()


def _get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = RECT()
    ok = user32.GetWindowRect(hwnd, ctypes.byref(rect))
    if not ok:
        return None
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if width <= 0 or height <= 0:
        return None
    return int(rect.left), int(rect.top), width, height


def _get_window_class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, len(buf))
    return str(buf.value).strip()


def get_window_info(hwnd: int) -> WindowInfo | None:
    if not hwnd:
        return None
    title = _get_window_text(hwnd)
    if not title:
        return None
    class_name = _get_window_class_name(hwnd)
    rect = _get_window_rect(hwnd)
    if rect is None:
        return None
    left, top, width, height = rect
    return WindowInfo(
        hwnd=int(hwnd),
        title=title,
        class_name=class_name,
        left=left,
        top=top,
        width=width,
        height=height,
    )


def list_visible_windows(title_query: str = "") -> list[WindowInfo]:
    query = title_query.strip().lower()
    results: list[WindowInfo] = []

    @WNDENUMPROC
    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.IsIconic(hwnd):
            return True
        info = get_window_info(hwnd)
        if info is None:
            return True
        if query and query not in info.title.lower():
            return True
        results.append(info)
        return True

    user32.EnumWindows(_callback, 0)
    results.sort(key=lambda item: item.title.lower())
    return results


def get_foreground_window_info() -> WindowInfo | None:
    hwnd = int(user32.GetForegroundWindow())
    return get_window_info(hwnd)


def focus_window(hwnd: int) -> bool:
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    return bool(user32.SetForegroundWindow(hwnd))
