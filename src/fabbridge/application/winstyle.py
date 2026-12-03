"""Native window chrome. Windows 11 paints the title bar in the user's accent colour (orange on some machines), which fights the
dark interface. DWM lets an application choose the caption colours while keeping the real, accessible window controls."""
from __future__ import annotations

import sys

from . import theme


def _bgr(hex_colour: str) -> int:
    h = hex_colour.lstrip("#")
    return int(h[4:6] + h[2:4] + h[0:2], 16)


def style_title_bar(widget) -> bool:
    """Dark caption in the app's own colours (Windows 11 build 22000+; harmless no-op elsewhere). Returns whether it was applied."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi

        def set_attr(attr: int, value: int) -> int:
            v = ctypes.c_int(value)
            return dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), ctypes.c_uint(attr), ctypes.byref(v), ctypes.sizeof(v))
        set_attr(20, 1)                                   # DWMWA_USE_IMMERSIVE_DARK_MODE
        ok = set_attr(35, _bgr(theme.BG1)) == 0           # DWMWA_CAPTION_COLOR
        set_attr(36, _bgr(theme.TEXT))                    # DWMWA_TEXT_COLOR
        set_attr(34, _bgr(theme.BORDER))                  # DWMWA_BORDER_COLOR
        return ok
    except Exception:
        return False
