"""OpenDive desktop palette, line icons and shared control styling.

Neutral surfaces, type scale and component shapes (pill buttons, raised icon
buttons, cards, the floating composer) take inspiration from OpenAgent's
components; the purple accent and branding are OpenDive's own.
"""

from functools import lru_cache

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QPushButton

# Light and dark tokens.
TOKENS = {
    False: {
        "surface": "#ffffff", "ink": "#232329", "muted": "#76747e", "line": "#ecebf0",
        "hover": "rgba(0,0,0,0.04)", "selected": "rgba(0,0,0,0.07)", "sidebar": "#f0f1f4",
        "composer": "#ffffff", "tray": "#f1f0f3", "raised": "#ffffff", "accent": "#7536c4",
        "accent_soft": "rgba(117,54,196,0.08)", "danger": "#bb3b52", "primary": "#7536c4",
        "primary_ink": "#ffffff", "control": "#ededed", "user_bubble": "#7536c4",
    },
    True: {
        "surface": "#181818", "ink": "#ffffff", "muted": "#a1a1a1", "line": "#3a3a3a",
        "hover": "rgba(255,255,255,0.045)", "selected": "rgba(255,255,255,0.09)", "sidebar": "#202020",
        "composer": "#2c2c2c", "tray": "#282828", "raised": "#262626", "accent": "#a781fa",
        "accent_soft": "rgba(167,129,250,0.1)", "danger": "#f3919f", "primary": "#7536c4",
        "primary_ink": "#ffffff", "control": "#2e2e2e", "user_bubble": "#7536c4",
    },
}

# All paths share a 24-unit grid and round line endings.
_PATHS = {
    "up": "M12 20V4m-7 7 7-7 7 7",
    "wave": "M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4",
    "mic": "M9 6a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0ZM5 11v1a7 7 0 0 0 14 0v-1M12 19v3",
    "mute": "M3 3l18 18M9 9v3a3 3 0 0 0 5 2M9.3 5a3 3 0 0 1 5.7 1v5M5 11v1a7 7 0 0 0 12 5M19 11v1l-.3 2M12 19v3",
    "stop": "M7 7h10v10H7Z",
    "close": "M6 6l12 12M18 6 6 18",
}


@lru_cache(maxsize=128)
def icon(name: str, color: str, size: int = 18, *, gap: int = 0) -> QIcon:
    path = _PATHS[name]
    fill = color if name == "stop" else "none"
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path d="{path}" fill="{fill}" stroke="{color}" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )
    # Space icons with transparent pixels, keeping the text and accessible label identical.
    pixmap = QPixmap((size + gap) * 3, size * 3)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(svg.encode()).render(painter, QRectF(0, 0, size * 3, size * 3))
    painter.end()
    pixmap.setDevicePixelRatio(3)
    return QIcon(pixmap)


class IconButton(QPushButton):
    """An icon-only control retaining its native text for assistive technology."""

    def __init__(self, label: str, size: int = 34):
        super().__init__(label, objectName="Flat")
        self.setProperty("iconOnly", True)
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(19, 19))

    def set_action(self, label: str, symbol: str, color: str):
        self.setText(label)
        self.setToolTip(label)
        self.setAccessibleName(label)
        self.setIcon(icon(symbol, color, self.iconSize().width()))

    def paintEvent(self, event):
        from PyQt6.QtWidgets import QStyle, QStyleOptionButton, QStylePainter

        painter = QStylePainter(self)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)


def theme_qss(dark: bool) -> str:
    t = TOKENS[dark]
    bg, ink, dim, line = t["surface"], t["ink"], t["muted"], t["line"]
    hover, selected, accent, raised = t["hover"], t["selected"], t["accent"], t["raised"]
    return f"""
    QDialog {{ background: {bg}; }}
    QWidget {{ color: {ink}; font-family: "Segoe UI Variable Text", "Segoe UI"; font-size: 14px; }}
    QLabel {{ background: transparent; border: none; }}
    QLabel#Heading {{ font-family: "Segoe UI Variable Display", "Segoe UI"; font-size: 24px; font-weight: 600; }}
    QLabel#Section {{ font-size: 15px; color: {ink}; font-weight: 600; }}
    QLabel#MutedText {{ color: {dim}; font-size: 13px; }}
    QFrame#Card {{ background: {raised}; border: 1px solid {line}; border-radius: 12px; }}
    QLineEdit {{ background: {raised}; border: 1px solid {line}; border-radius: 10px; padding: 7px 10px;
        color: {ink}; selection-background-color: {accent}; selection-color: white; }}
    QLineEdit:focus {{ border-color: {dim}; }}
    QPushButton {{ background: {t["control"]}; border: none; border-radius: 17px; padding: 8px 16px; font-size: 14px; }}
    QPushButton#Flat {{ background: transparent; border: none; padding: 0; border-radius: 10px; }}
    QPushButton#Flat[iconOnly="true"] {{ border-radius: 15px; }}
    QPushButton:hover, QPushButton#Flat:hover {{ background: {hover}; }}
    QPushButton:pressed {{ background: {selected}; }}
    QPushButton:focus {{ outline: none; }}
    QPushButton:disabled {{ color: {dim}; }}
    QPushButton#PrimaryBtn {{ background: {t["primary"]}; color: {t["primary_ink"]}; font-weight: 500; }}
    QPushButton#PrimaryBtn:hover {{ background: #6228b5; }}
    QScrollBar:vertical {{ width: 6px; background: transparent; }}
    QScrollBar::handle:vertical {{ background: {"#4a4a4a" if dark else "#d9d8de"}; border-radius: 3px; min-height: 28px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QMenu {{ background: {raised}; padding: 5px; border: 1px solid {line}; border-radius: 10px; }}
    QMenu::item {{ padding: 6px 20px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {selected}; }}
    QMenu::separator {{ height: 1px; background: {line}; margin: 4px; }}
    QToolTip {{ background: {ink}; color: {bg}; padding: 5px; border: none; }}
    """
