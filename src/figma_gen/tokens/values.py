"""Figma values -> Sass value strings.

Pure helpers, no I/O. Numbers coming out of a `.fig` file are float32 values,
so ``0.33`` is stored as ``0.33000001311302185``; ``number_to_css`` prints the
shortest decimal that still maps back to the same float32, which keeps the
generated files readable without changing what Figma actually holds.
"""

from __future__ import annotations

import json
import math
import struct

_FLOAT32 = struct.Struct("<f")


def to_float32(value: float) -> float:
    """Round a Python float to the nearest float32 value."""
    try:
        return _FLOAT32.unpack(_FLOAT32.pack(value))[0]
    except (OverflowError, struct.error):
        return value


def number_to_css(value: object) -> str:
    """Format a number the way JavaScript's ``String(value)`` would."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if not isinstance(value, float):
        return "null" if value is None else str(value)
    if not math.isfinite(value):
        return str(value)
    if value.is_integer():
        return str(int(value))
    return _short_float(value)


def _short_float(number: float) -> str:
    """Shortest fixed-point decimal that round-trips through float32."""
    exact = to_float32(number)
    for digits in range(1, 10):
        text = f"{exact:.{digits}f}".rstrip("0").rstrip(".")
        if text and to_float32(float(text)) == exact:
            return text
    return repr(number)


def color_to_css(color: dict) -> str:
    """COLOR value -> ``#rrggbb`` when fully opaque, otherwise ``rgba(r, g, b, a)``."""
    channels = []
    for key in ("r", "g", "b"):
        raw = color.get(key)
        channel = float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else 0.0
        channels.append(math.floor(to_float32(channel) * 255 + 0.5))
    alpha = color.get("a")
    if not isinstance(alpha, (int, float)) or isinstance(alpha, bool):
        alpha = 1
    if alpha >= 1:
        return "#" + "".join(f"{channel:02x}" for channel in channels)
    return f"rgba({channels[0]}, {channels[1]}, {channels[2]}, {number_to_css(alpha)})"


def value_to_css(value: object, resolved_type: str | None) -> str:
    """Convert a plain (non-alias) variable value according to its resolved type."""
    if resolved_type == "COLOR":
        return color_to_css(value if isinstance(value, dict) else {})
    if resolved_type == "BOOLEAN":
        return "true" if value else "false"
    if resolved_type == "STRING":
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return number_to_css(value)
    return "null" if value is None else str(value)
