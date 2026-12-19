"""Animated, refracting glass for the floating desktop orb."""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from PyQt6.QtWidgets import QStyle, QWidget
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient

from . import ROOT


@lru_cache(maxsize=1)
def _mark() -> QPixmap:
    return QPixmap(str(ROOT / "assets" / "opendive_mark_white.png"))


@lru_cache(maxsize=4)
def _lens(size: int):
    """Precompute the lens distortion, reflected light and specular highlights."""
    axis = (np.arange(size, dtype=np.float32) + 0.5) * (2 / size) - 1
    x, y = np.meshgrid(axis, axis)
    radius = np.hypot(x, y)
    z = np.sqrt(np.maximum(0, 1 - radius**2))
    refract = 1.52 - 0.62 * z
    rim = np.exp(-(((radius - 0.97) / 0.025) ** 2))
    light = 0.78 + 0.21 * z - 0.09 * y - 0.21 * np.exp(-(((radius - 0.87) / 0.12) ** 2))
    shine = 0.8 * np.exp(-((x + 0.39) ** 2 / 0.051 + (y + 0.67) ** 2 / 0.016))
    sheen = np.exp(-(((radius - 0.91) / 0.042) ** 2)) * np.maximum(0, -0.62 * x - 0.84 * y) ** 5
    glow = np.exp(-(((radius - 0.83) / 0.14) ** 2)) * np.maximum(0, 0.4 * x + 0.92 * y) ** 4
    glints = (shine + 0.75 * sheen + 0.76 * rim + 0.22 * (1 - z) ** 3)[:, :, None] * np.array(
        [255, 247, 255], np.float32
    )
    glints += glow[:, :, None] * np.array([130, 94, 162], np.float32)
    return x * refract, y * refract, light[:, :, None], glints


# Orb color presets: degrees of hue rotation applied to the original violet liquid.
ORB_COLORS = {"purple": 0, "blue": -52, "teal": -100, "green": -140, "pink": 48, "orange": 128}
DEFAULT_ORB_COLOR = "purple"
_orb_color = DEFAULT_ORB_COLOR


@lru_cache(maxsize=8)
def _hue_matrix(degrees: float) -> np.ndarray:
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return np.array([
        [0.213 + 0.787 * c - 0.213 * s, 0.715 - 0.715 * c - 0.715 * s, 0.072 - 0.072 * c + 0.928 * s],
        [0.213 - 0.213 * c + 0.143 * s, 0.715 + 0.285 * c + 0.140 * s, 0.072 - 0.072 * c - 0.283 * s],
        [0.213 - 0.213 * c - 0.787 * s, 0.715 - 0.715 * c + 0.715 * s, 0.072 + 0.928 * c + 0.072 * s],
    ], np.float32)


def set_orb_color(name: str) -> str:
    """Select an orb color preset by name; unknown names fall back to purple."""
    global _orb_color
    _orb_color = name if name in ORB_COLORS else DEFAULT_ORB_COLOR
    return _orb_color


def orb_color() -> str:
    return _orb_color


def tint(r: int, g: int, b: int, a: int = 255, *, name: str | None = None) -> QColor:
    """Shift one of the orb's violet design colors to the selected (or named) preset."""
    rgb = _hue_matrix(ORB_COLORS.get(name or _orb_color, 0)) @ np.array([r, g, b], np.float32)
    return QColor(*(int(v) for v in np.clip(rgb, 0, 255)), a)


@lru_cache(maxsize=8)
def _colors(name: str) -> np.ndarray:
    return np.clip(_COLORS @ _hue_matrix(ORB_COLORS[name]).T, 0, 255).astype(np.float32)


def _spectrum():
    # Violet pools, lavender edges and a white reflection on the liquid.
    stops = [
        (0, (54, 14, 111)),
        (0.19, (73, 23, 149)),
        (0.34, (126, 60, 226)),
        (0.405, (174, 126, 253)),
        (0.429, (224, 204, 255)),
        (0.46, (159, 85, 251)),
        (0.53, (87, 17, 178)),
        (0.62, (124, 43, 221)),
        (0.745, (172, 105, 253)),
        (0.787, (243, 235, 255)),
        (0.813, (211, 175, 255)),
        (0.90, (171, 104, 252)),
        (1, (131, 56, 216)),
    ]
    positions, colors = zip(*stops)
    return np.stack([np.interp(np.linspace(0, 1, 1024), positions, c) for c in zip(*colors)], axis=1).astype(np.float32)


_COLORS = _spectrum()


def _liquid(size: int, t: float, energy: float) -> QImage:
    x, y, light, reflections = _lens(size)
    # Two nested currents shear the pools in opposite directions behind the lens.
    u = x + 0.32 * np.sin(3.2 * y + t + 1.2 * np.cos(2 * x - t)) + 0.1 * np.cos(4 * y - 2 * t)
    v = y + 0.38 * np.cos(2.6 * x - t + 1.4 * np.sin(2.2 * y + t)) + 0.11 * np.sin(5 * u + t)
    field = 0.49 + 0.24 * np.sin(3.6 * v + 2.3 * u + 2 * t) + 0.19 * np.cos(4.7 * u - 1.9 * v - t)
    field += 0.095 * np.sin(6.2 * v - 3 * u + t) + 0.07 * y + 0.055 * energy
    rgb = _colors(_orb_color)[np.clip(field * 1023, 0, 1023).astype(np.int32)] * light + reflections
    pixels = np.minimum(rgb, 255).astype(np.uint8)
    return QImage(pixels.data, size, size, pixels.strides[0], QImage.Format.Format_RGB888).copy()


def paint_orb(painter: QPainter, rect: QRectF, seconds: float, *, energy: float = 0.0, muted: bool = False) -> None:
    """Paint a glass sphere at the device's pixel density, with the original cursor mark.

    ``muted`` drains the colour, for a microphone that is off.
    """
    p = painter
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    r = min(rect.width(), rect.height()) / 2
    p.translate(rect.center())
    p.scale(r, r)
    t = math.tau * (seconds % 12) / 12
    p.setPen(Qt.PenStyle.NoPen)
    halo = QRadialGradient(QPointF(0, 0.06), 1.28)
    halo.setColorAt(0.66, QColor(70, 70, 80, 60) if muted else tint(132, 54, 231, round(78 + 65 * energy)))
    halo.setColorAt(1, tint(151, 92, 250, 0))
    p.setBrush(halo)
    p.drawEllipse(QPointF(0, 0.06), 1.28, 1.28)
    size = min(240, max(64, round(2 * r * p.device().devicePixelRatioF())))
    p.save()
    circle = QPainterPath()
    circle.addEllipse(QPointF(), 1, 1)
    p.setClipPath(circle, Qt.ClipOperation.IntersectClip)
    liquid = _liquid(size, t, energy)
    if muted:
        liquid = liquid.convertToFormat(QImage.Format.Format_Grayscale8)
    p.drawImage(QRectF(-1, -1, 2, 2), liquid)
    # Tiny points travel through the fluid at varying depths.
    p.setBrush(QColor(255, 253, 255, 186))
    for i in range(13):
        a = i * 2.4 + t + 0.18 * math.sin(2 * t + i)
        d = 0.65 + 0.21 * math.sin(i * 13 + t)
        radius = 0.006 + 0.004 * (i % 3)
        p.drawEllipse(QPointF(d * math.cos(a), d * math.sin(a)), radius, radius)
    shade = QRadialGradient(QPointF(0, 0.04), 0.72)
    shade.setColorAt(0.15, QColor(40, 40, 46, 90) if muted else tint(53, 9, 113, 120))
    shade.setColorAt(1, tint(69, 19, 122, 0))
    p.setBrush(shade)
    p.drawEllipse(QPointF(0, 0.04), 0.72, 0.72)
    mark = _mark()
    # A small mark keeps the liquid the main thing you see.
    s = 0.34 if r > 40 else 0.38
    p.drawPixmap(QRectF(-s, -s, s * 2, s * 2), mark, QRectF(mark.rect()))
    p.restore()
    p.setPen(QPen(QColor(243, 236, 255, 178), 0.014))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(), 0.991, 0.991)
    p.restore()


def animation_enabled(widget: QWidget) -> bool:
    return bool(widget.style().styleHint(QStyle.StyleHint.SH_Widget_Animate))
