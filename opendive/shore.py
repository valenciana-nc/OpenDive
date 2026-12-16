"""A small, resolution-independent twilight scene at the base of the chat list."""

import math
import random

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PyQt6.QtWidgets import QWidget


def _skyline(p: QPainter, dark: bool):
    rng = random.Random(12)
    sky = QLinearGradient(0, 0, 0, 310)
    pairs = [
        (0, "#f8f6fc", "#211a2c"),
        (0.24, "#ebe2fc", "#301e48"),
        (0.43, "#d6b9f9", "#563185"),
        (0.54, "#e2cefb", "#885ec4"),
        (0.63, "#f4ebff", "#c7a6f7"),
        (0.74, "#c6aaeb", "#714ba4"),
        (1, "#503475", "#27163b"),
    ]
    for pos, light, night in pairs:
        sky.setColorAt(pos, QColor(night if dark else light))
    p.fillRect(QRectF(0, 0, 240, 310), sky)
    p.setPen(Qt.PenStyle.NoPen)
    for _ in range(52):
        r = rng.uniform(0.3, 0.98)
        p.setBrush(QColor(255, 255, 255, rng.randint(65, 220)))
        p.drawEllipse(QPointF(rng.random() * 240, rng.uniform(56, 162)), r, r)
    sun = QPointF(151, 152)
    glow = QRadialGradient(sun, 70)
    glow.setColorAt(0, QColor(255, 255, 255, 202))
    glow.setColorAt(1, QColor(255, 255, 255, 0))
    p.setBrush(glow)
    p.drawEllipse(sun, 70, 70)
    p.setBrush(QColor("#ffffff"))
    p.drawEllipse(sun, 16, 16)

    # Irregular ridgelines break into a narrow channel at the horizon.
    for ridge, light, night in [
        ([140, 148, 160, 156, 167, 160, 171, 178, 177, 164, 158, 155, 163], "#bfa1e7", "#845cbb"),
        ([164, 159, 169, 178, 181, 177, 182, 186, 184, 180, 174, 165, 158], "#a381d3", "#674094"),
        ([176, 182, 183, 188, 194, 198, 201, 205, 201, 195, 181, 179, 171], "#8258b4", "#4e2d79"),
    ]:
        path = QPainterPath(QPointF(0, 208))
        for i in range(240):
            k, f = divmod(i, 20)
            y = ridge[k] + (ridge[k + 1] - ridge[k]) * f / 20 + rng.uniform(-1, 1) + math.sin(i * 0.5) * 0.5
            path.lineTo(i, y)
        path.lineTo(240, 208)
        p.fillPath(path, QColor(night if dark else light))
    for _ in range(155):
        x, y = rng.uniform(0, 240), rng.uniform(208, 263)
        color = QColor(255, 255, 255, rng.randint(20, 67))
        p.fillRect(QRectF(x, y, rng.uniform(1, 28), 0.6), color)
    for _ in range(50):
        y = rng.uniform(208, 251)
        p.fillRect(
            QRectF(rng.gauss(146, (y - 198) / 3), y, rng.uniform(1, 14), 0.8),
            QColor(255, 255, 255, rng.randint(60, 200)),
        )
    # Three fine bird silhouettes above the lake.
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#dcc8fa" if dark else "#794d9e"), 1))
    for x, y, size in [(52, 123, 4), (66, 120, 3), (72, 131, 2.5)]:
        bird = QPainterPath(QPointF(x - size, y - 1))
        bird.quadTo(x - 1, y - 1, x, y + 1)
        bird.quadTo(x + 1, y - 1, x + size, y - 1)
        p.drawPath(bird)
    p.setPen(Qt.PenStyle.NoPen)
    # A tiny sail and its reflection.
    p.setBrush(QColor("#ffffff"))
    sail = QPainterPath(QPointF(126, 225))
    sail.lineTo(126, 212)
    sail.quadTo(125, 216, 119, 225)
    sail.closeSubpath()
    sail.moveTo(127, 225)
    sail.lineTo(127, 216)
    sail.lineTo(131, 225)
    p.drawPath(sail)
    p.setPen(QPen(QColor("#544678"), 1.5))
    p.drawLine(QPointF(119, 227), QPointF(131, 227))
    p.setPen(Qt.PenStyle.NoPen)
    for x, h in [(121, 8), (123, 5), (122, 4)]:
        p.fillRect(QRectF(x, 229 + (8 - h), h, 0.8), QColor(255, 255, 255, 154))
    # Pine silhouettes on the two banks form a dark base for the controls.
    for layer, (light, night) in enumerate([("#613e92", "#371d55"), ("#3a235b", "#1f102e")]):
        bank = QPainterPath()
        bank.setFillRule(Qt.FillRule.WindingFill)
        ridge = [
            (i, min(255, 211 + 24 * layer + 0.45 * min(i, 260 - i)) + 4 * math.sin(i * 0.06 + layer))
            for i in range(0, 241, 3)
        ]
        for i, y in ridge:
            h = rng.uniform(0.4, 1.25) * (4 + 34 * (abs(i - 120) / 120) ** 3)
            for j in range(3):
                half = h * (0.145 - 0.033 * j)
                base = y - h * j * 0.24
                bank.moveTo(i - half, base)
                bank.lineTo(i, base - 0.52 * h)
                bank.lineTo(i + half, base)
                bank.closeSubpath()
        bank.moveTo(0, 310)
        for i, y in ridge:
            bank.lineTo(i, y - 1)
        bank.lineTo(240, 310)
        p.fillPath(bank, QColor(night if dark else light))


class Shore(QWidget):
    """Cache the illustration until the palette or screen density changes."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(310)
        self.dark = False
        self._cache_key = None

    def paintEvent(self, event):
        dpr = self.devicePixelRatioF()
        if (self.dark, dpr) != self._cache_key:
            self._art = QPixmap(round(240 * dpr), round(310 * dpr))
            self._art.setDevicePixelRatio(dpr)
            painter = QPainter(self._art)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            _skyline(painter, self.dark)
            painter.end()
            self._cache_key = (self.dark, dpr)
        p = QPainter(self)
        p.drawPixmap(0, self.height() - 310, self._art)
        if self.height() < 310:
            fade = QLinearGradient(0, 0, 0, min(80, self.height() - 50))
            fade.setColorAt(0, QColor("#211a2c" if self.dark else "#f8f6fc"))
            fade.setColorAt(1, QColor(0, 0, 0, 0))
            p.fillRect(self.rect(), fade)
        p.end()
