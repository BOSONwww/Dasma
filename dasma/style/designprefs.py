"""Saved interface overrides (appearance/<key>) applied on top of the theme at start-up.

Kept apart from settings_dialog.py so that start-up does not have to import the whole Settings window.
Send this file for: which design numbers can be overridden / how they are loaded.
"""
from __future__ import annotations

from dasma.style.theme import (DESIGN_LIMITS, body_font, code_font, display_font,
                                  line_height, mono_font, theme, ui_font, wrap_elide)

# design numbers the user can override on top of any theme (stored as appearance/<key>)
DESIGN_FIELDS = ("sidebar_w", "sidebar_side", "gap", "pad", "radius", "font_scale", "row_h", "tool_h",
                 "panel_border", "scroll_w", "depth")
_FLOAT_DESIGN = ("radius", "font_scale", "depth")


def apply_saved_design(settings) -> None:
    """Apply persisted interface overrides (sizes, spacing, roundness …) after a theme is loaded."""
    old_font = theme.d.get("font_scale", 1.0)
    for key in DESIGN_FIELDS:
        value = settings.value(f"appearance/{key}", None)
        if value is None:
            continue
        try:
            if key == "sidebar_side":
                theme.d[key] = "right" if str(value).lower() == "right" else "left"
            else:
                lo, hi = DESIGN_LIMITS[key]
                number = max(lo, min(hi, float(value)))
                theme.d[key] = round(number, 2) if key in _FLOAT_DESIGN else int(round(number))
        except (TypeError, ValueError, KeyError):
            continue
    if old_font != theme.d.get("font_scale", 1.0):
        for fn in (mono_font, ui_font, body_font, display_font, code_font, line_height, wrap_elide):
            getattr(fn, "cache_clear", lambda: None)()  # mono_font is uncached
