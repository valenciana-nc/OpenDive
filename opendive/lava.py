"""The floating desktop orb: violet smoke drifting inside a frosted glass ball.

The smoke is domain-warped Perlin noise sampled on a turning sphere and mapped through
white, lilac, violet and indigo, with a pink plume. A frosted shell fades the colour into
white towards the rim and the lit top. One turn per 12 s of flow keeps the loop seamless.

The smoke is soft, so it is computed on a small grid and scaled up; only the rim and
the edge are drawn at full resolution. Each frame of the loop is computed once and then
reused, which keeps an orb that sits on the desktop all day cheap.
"""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from PyQt6.QtWidgets import QStyle, QWidget
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap, QRadialGradient

from . import ROOT

_SMOKE_GRID = 48
_SMOKE_STEPS = 240  # different frames of smoke in one loop

_P = np.random.default_rng(5).permutation(256).astype(np.int32)
_P = np.concatenate([_P, _P])
_H = _P % 12
_G = np.array([[1, 1, 0], [-1, 1, 0], [1, -1, 0], [-1, -1, 0], [1, 0, 1], [-1, 0, 1],
               [1, 0, -1], [-1, 0, -1], [0, 1, 1], [0, -1, 1], [0, 1, -1], [0, -1, -1]], np.float32)
_GX, _GY, _GZ = _G[_H, 0], _G[_H, 1], _G[_H, 2]  # one gradient per hash value

_MILK = np.array([248, 246, 255], np.float32)
_LIGHT = np.array([204, 184, 255], np.float32)
_MID = np.array([132, 84, 246], np.float32)
_DEEP = np.array([72, 46, 224], np.float32)
_PLUME = np.array([244, 118, 214], np.float32)
_GLOW = (128, 88, 246)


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


@lru_cache(maxsize=1)
def _mark() -> QPixmap:
    return QPixmap(str(ROOT / "assets" / "opendive_mark_white.png"))


def _fade(f):
    return f * f * f * (f * (f * 6 - 15) + 10)


def _perlin(x, y, z):
    x0, y0, z0 = np.floor(x), np.floor(y), np.floor(z)
    fx, fy, fz = x - x0, y - y0, z - z0
    xi, yi, zi = x0.astype(np.int32) & 255, y0.astype(np.int32) & 255, z0.astype(np.int32) & 255
    u, v, w = _fade(fx), _fade(fy), _fade(fz)
    a, b = _P[xi] + yi, _P[xi + 1] + yi
    aa, ab, ba, bb = _P[a] + zi, _P[a + 1] + zi, _P[b] + zi, _P[b + 1] + zi

    def dot(h, dx, dy, dz):
        return _GX[h] * (fx - dx) + _GY[h] * (fy - dy) + _GZ[h] * (fz - dz)

    x00 = dot(aa, 0, 0, 0)
    x00 = x00 + u * (dot(ba, 1, 0, 0) - x00)
    x10 = dot(ab, 0, 1, 0)
    x10 = x10 + u * (dot(bb, 1, 1, 0) - x10)
    x01 = dot(aa + 1, 0, 0, 1)
    x01 = x01 + u * (dot(ba + 1, 1, 0, 1) - x01)
    x11 = dot(ab + 1, 0, 1, 1)
    x11 = x11 + u * (dot(bb + 1, 1, 1, 1) - x11)
    near = x00 + v * (x10 - x00)
    return near + w * (x01 + v * (x11 - x01) - near)


def _fbm(x, y, z):
    """Two soft octaves, each turned so their grids never line up."""
    total = 0.6 * _perlin(x, y, z)
    return total + 0.18 * _perlin(2.0 * (0.8 * x - 0.6 * z), 2.0 * y + 1.7, 2.0 * (0.6 * x + 0.8 * z))


def _smooth(e0, e1, x):
    k = np.clip((x - e0) / (e1 - e0), 0, 1)
    return k * k * (3 - 2 * k)


def _mix(a, b, k):
    k = k[..., None] if np.ndim(k) else k
    return a * (1 - k) + b * k


@lru_cache(maxsize=4)
def _sphere(size: int):
    axis = (np.arange(size, dtype=np.float32) + 0.5) * (2 / size) - 1
    sx, sy = np.meshgrid(axis, axis)
    r = np.hypot(sx, sy)
    z = np.sqrt(np.maximum(0, 1 - r**2))
    return sx, sy, r, z


def _turn(sx, z, angle):
    ca, sa = math.cos(angle), math.sin(angle)
    return sx * ca + z * sa, -sx * sa + z * ca


@lru_cache(maxsize=2 * _SMOKE_STEPS)  # 7 KB each, enough for two whole loops
def _smoke(step: int, energy: float, muted: bool, color: str) -> QImage:
    """The ball's colour on a small grid: smoke inside, frosted white towards the shell."""
    t = math.tau * step / _SMOKE_STEPS
    sx, sy, _, z = _sphere(_SMOKE_GRID)
    # Sample a little inside the shell, so the smoke sits in the ball rather than on it.
    depth = 0.75 * z
    px, pz = _turn(sx, depth, t)
    churn = 0.6 + 0.5 * energy
    w1 = _perlin(px * 0.7 + 0.5 * math.cos(t), sy * 0.7 + 0.5 * math.sin(t), pz * 0.7)
    w2 = _perlin(px * 0.7 + 5.2, sy * 0.7 + 1.3 + 0.5 * math.cos(2 * t), pz * 0.7 + 0.5 * math.sin(2 * t))
    smoke = 0.5 + 1.05 * _fbm(px * 0.85 + churn * w1, sy * 0.85 + churn * w2, pz * 0.85 + 2.4)
    qx, qz = _turn(sx, depth, -t)
    plume = 0.5 + 1.05 * _fbm(qx * 0.75 + 7.3 + 0.5 * w2, sy * 0.75 - 2.1, qz * 0.75 + 1.9)

    # White where the smoke thins, through lilac and violet, to indigo where it is dense.
    col = _mix(_MILK, _LIGHT, _smooth(0.15, 0.45, smoke))
    col = _mix(col, _MID, _smooth(0.32, 0.7, smoke))
    col = _mix(col, _DEEP, 0.85 * _smooth(0.55, 0.95, smoke))
    col = _mix(col, _PLUME, 0.85 * _smooth(0.45, 0.85, plume) * (1 - 0.5 * _smooth(0.6, 0.95, smoke)))
    if energy:
        col = _mix(col, col * 1.12, energy)

    col = col @ _hue_matrix(ORB_COLORS[color]).T

    # Frosted shell: colour scatters into white towards the rim and the lit top.
    top = _smooth(0.1, -0.95, sy) * (0.55 + 0.45 * z)
    frost = np.clip(0.05 + 0.86 * (1 - z) ** 1.7 + 0.5 * top - 0.12 * energy, 0, 0.94)
    rgb = _mix(col, _MILK, frost) * (1 - 0.07 * _smooth(0.15, 1.0, sy)[..., None])
    if muted:
        rgb = rgb.mean(axis=2, keepdims=True).repeat(3, axis=2) * 0.9
    pixels = np.ascontiguousarray(np.clip(rgb, 0, 255).astype(np.uint8))
    return QImage(pixels.data, _SMOKE_GRID, _SMOKE_GRID, pixels.strides[0], QImage.Format.Format_RGB888).copy()


@lru_cache(maxsize=4)
def _shell(size: int) -> tuple[QImage, QImage]:
    """Full-resolution pieces: a bright soft lip at the rim, and the ball's antialiased edge."""
    _, _, r, _ = _sphere(size)
    rgba = np.full((size, size, 4), 255, np.uint8)
    rgba[..., 3] = np.exp(-(((r - 0.965) / 0.035) ** 2)) * 0.45 * 255
    lip = QImage(rgba.data, size, size, size * 4, QImage.Format.Format_RGBA8888).copy()
    rgba[..., 3] = np.clip((1 - r) * size / 2 + 0.5, 0, 1) * 255
    edge = QImage(rgba.data, size, size, size * 4, QImage.Format.Format_RGBA8888).copy()
    return lip, edge


def _ball(size: int, t: float, energy: float, muted: bool) -> QImage:
    lip, edge = _shell(size)
    out = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    q = QPainter(out)
    q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    step = round(t * _SMOKE_STEPS / math.tau) % _SMOKE_STEPS
    q.drawImage(QRectF(0, 0, size, size), _smoke(step, energy, muted, _orb_color))
    q.drawImage(0, 0, lip)
    q.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    q.drawImage(0, 0, edge)
    q.end()
    return out


def _blur(a, radius, passes=3):
    """Box blur three times along each axis, which is close to a Gaussian."""
    k = 2 * radius + 1
    for axis in (0, 1):
        for _ in range(passes):
            widths = [(0, 0), (0, 0)]
            widths[axis] = (radius + 1, radius)
            c = np.cumsum(np.pad(a, widths, mode="edge"), axis=axis, dtype=np.float32)
            n = c.shape[axis]
            a = (np.take(c, range(k, n), axis=axis) - np.take(c, range(0, n - k), axis=axis)) / k
    return a


@lru_cache(maxsize=8)
def _mark_shadow(rgb: tuple) -> QImage:
    """A soft, blurred copy of the arrow, padded by a quarter of its size on each side."""
    mark = _mark()
    if mark.isNull():
        return QImage()
    src = mark.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    src = src.scaled(128, 128, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    bits = src.constBits()
    if bits is None or src.sizeInBytes() == 0:
        return QImage()
    bits.setsize(src.sizeInBytes())
    a = np.frombuffer(bits, np.uint8).reshape(128, src.bytesPerLine() // 4, 4)[:, :128, 3].astype(np.float32)
    a = _blur(np.pad(a, 32), 5)
    out = np.zeros((192, 192, 4), np.uint8)
    out[..., :3] = rgb
    out[..., 3] = np.clip(a * 0.45, 0, 255).astype(np.uint8)
    return QImage(out.data, 192, 192, 192 * 4, QImage.Format.Format_RGBA8888).copy()


def paint_orb(painter: QPainter, rect: QRectF, seconds: float, *, energy: float = 0.0, muted: bool = False) -> None:
    """Paint the frosted orb at the device's pixel density, with the white arrow on top.

    ``energy`` (0 to 1) churns the smoke, deepens the colour and lifts the glow.
    ``muted`` drains the colour, for a microphone that is off.
    """
    r = min(rect.width(), rect.height()) / 2
    if r <= 0:
        return
    p = painter
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.translate(rect.center())
    p.scale(r, r)
    t = math.tau * (seconds % 12) / 12
    p.setPen(Qt.PenStyle.NoPen)
    gr, gg, gb = (150, 150, 160) if muted else tint(*_GLOW).getRgb()[:3]
    glow = QRadialGradient(QPointF(0, 0.05), 1.34)
    glow.setColorAt(0.68, QColor(gr, gg, gb, round(46 + 90 * energy)))
    glow.setColorAt(1, QColor(gr, gg, gb, 0))
    p.setBrush(glow)
    p.drawEllipse(QPointF(0, 0.05), 1.34, 1.34)
    shadow = QRadialGradient(QPointF(0, 0.16), 1.05)
    shadow.setColorAt(0.82, QColor(30, 20, 70, 40))
    shadow.setColorAt(1, QColor(30, 20, 70, 0))
    p.setBrush(shadow)
    p.drawEllipse(QPointF(0, 0.16), 1.05, 1.05)
    size = min(240, max(64, round(2 * r * p.device().devicePixelRatioF())))
    p.drawImage(QRectF(-1, -1, 2, 2), _ball(size, t, energy, muted))
    # A small mark keeps the smoke the main thing you see; a soft shadow lifts it off the frost.
    mark = _mark()
    if not mark.isNull():
        s = 0.34 if r > 40 else 0.38
        shadow_img = _mark_shadow((60, 60, 70) if muted else tint(36, 23, 112).getRgb()[:3])
        if not shadow_img.isNull():
            p.drawImage(QRectF(-1.5 * s, -1.5 * s + 0.04, 3 * s, 3 * s), shadow_img)
        p.drawPixmap(QRectF(-s, -s, s * 2, s * 2), mark, QRectF(mark.rect()))
    p.restore()


def animation_enabled(widget: QWidget) -> bool:
    return bool(widget.style().styleHint(QStyle.StyleHint.SH_Widget_Animate))
