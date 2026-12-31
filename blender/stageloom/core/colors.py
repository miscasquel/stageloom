"""Explicit linear ↔ sRGB conversion for the Rhino byte/sRGB colour boundary.

Wire colours are raw scene-linear RGBA. Rhino/Grasshopper 8-bit colours use
sRGB-encoded bytes; these functions are the one conversion contract (protocol
§5.3, §7), shared through ``protocol/color-vectors.json``.
"""

from __future__ import annotations


def linear_to_srgb(value):
    value = min(1.0, max(0.0, float(value)))
    if value <= 0.0031308:
        return 12.92 * value
    return 1.055 * (value ** (1.0 / 2.4)) - 0.055


def srgb_to_linear(value):
    value = min(1.0, max(0.0, float(value)))
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def linear_to_srgb_bytes(rgba):
    values = list(rgba or ())[:4]
    while len(values) < 4:
        values.append(1.0)
    rgb = [int(round(linear_to_srgb(item) * 255.0)) for item in values[:3]]
    alpha = int(round(min(1.0, max(0.0, float(values[3]))) * 255.0))
    return rgb + [alpha]


def srgb_bytes_to_linear(rgba):
    values = list(rgba or ())[:4]
    while len(values) < 4:
        values.append(255)
    rgb = [srgb_to_linear(float(item) / 255.0) for item in values[:3]]
    return rgb + [min(1.0, max(0.0, float(values[3]) / 255.0))]
