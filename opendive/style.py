"""OpenDive desktop palette, line icons and shared control styling."""

from functools import lru_cache

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QPushButton

# All paths share a 24-unit grid and round line endings.
_PATHS = {
    "panel": "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM9 4v16",
    "compose": "M12 4H6a3 3 0 0 0-3 3v11a3 3 0 0 0 3 3h11a3 3 0 0 0 3-3v-6M18 3a2.12 2.12 0 0 1 3 3L11 16l-4 1 1-4Z",
    "search": "M17.5 10.5a7 7 0 1 0-14 0 7 7 0 1 0 14 0M16 16l5 5",
    "chat": "M21 11.5a9 8.5 0 0 1-9 8.5 9 8.5 0 0 1-4-.85L3 21l1.4-5a9 8.5 0 1 1 16.6-4.5Z",
    "quick": "M13.5 2 4 14h7l-.5 8L20 10h-7Z",
    "moon": "M21 14A9 9 0 0 1 10 3a9 9 0 1 0 11 11Z",
    "sun": "M17 12a5 5 0 1 0-10 0 5 5 0 1 0 10 0M12 1v3m0 16v3M1 12h3m16 0h3M4 4l2 2m12 12 2 2M4 20l2-2M18 6l2-2",
    "sliders": "M3 7h3m6 0h9M3 17h9m6 0h3M12 7a3 3 0 1 0-6 0 3 3 0 1 0 6 0M18 17a3 3 0 1 0-6 0 3 3 0 1 0 6 0",
    "down": "M6 9l6 6 6-6",
    "up": "M12 20V4m-7 7 7-7 7 7",
    "enter": "M19 5v10H4m5-5-5 5 5 5",
    "wave": "M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4",
    "mic": "M9 6a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0ZM5 11v1a7 7 0 0 0 14 0v-1M12 19v3",
    "mute": "M3 3l18 18M9 9v3a3 3 0 0 0 5 2M9.3 5a3 3 0 0 1 5.7 1v5M5 11v1a7 7 0 0 0 12 5M19 11v1l-.3 2M12 19v3",
    "speaker": "M3 9h4l5-4v14l-5-4H3ZM16 8q4 4 0 8M19 5q7 7 0 14",
    "screen": "M5 4h14q2 0 2 2v10q0 1-2 1H5q-2 0-2-1V6q0-2 2-2ZM12 17v3m-4 0h8",
    "note": "M6 3h12q2 0 2 2v10l-6 6H6q-2 0-2-2V5q0-2 2-2ZM14 21v-6h6M8 8h8m-8 4h4",
    "folder": "M3 7q0-3 2-3h5l2 3h7q2 0 2 2v9q0 2-2 2H5q-2 0-2-2ZM3 10h18",
    "arrow": "M6 18 18 6M7 6h11v11",
    "box": "M12 2 3 7v10l9 5 9-5V7ZM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5",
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


def button(label: str, kind: str = "Flat", *, tip: str = "") -> QPushButton:
    btn = QPushButton(label, objectName=kind)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setAccessibleName(tip or label)
    btn.setToolTip(tip)
    btn.setIconSize(QSize(25 if kind in {"Nav", "Idea", "Foot"} else 18, 18))
    return btn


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
    bg, ink, dim, line, tray, hover, selected, composer, accent, secondary = (
        ("#141417", "#f4f3f8", "#b0afbc", "#34343c", "#25252c", "#2d2d36", "#383347", "#212126", "#c3a7ff", "#211a2c")
        if dark
        else (
            "#ffffff",
            "#22222b",
            "#676775",
            "#e6e5eb",
            "#f2f2f6",
            "#eaeaf1",
            "#e4e2f3",
            "#ffffff",
            "#6044ac",
            "#f7f7fa",
        )
    )
    return f"""
    QMainWindow, QDialog, QWidget#Central, QWidget#Feed {{ background: {bg}; }}
    QWidget {{ color: {ink}; font-family: "Segoe UI Variable Text", "Segoe UI"; font-size: 14px; }}
    QLabel {{ background: transparent; border: none; }}
    QLabel#Key {{ font-size: 11px; color: {dim}; }}
    QLabel#Model {{ font-size: 13px; font-weight: 500; }}
    QLabel#Brand {{ font-size: 18px; font-weight: 650; letter-spacing: -0.4px; }}
    QLabel#Heading {{ font-size: 22px; font-weight: 600; }}
    QLabel#Section {{ font-size: 15px; font-weight: 600; }}
    QLabel#MutedText, QLabel#SubText, QLabel#Recent {{ color: {dim}; font-size: 13px; }}
    QLabel#Recent {{ font-weight: 600; font-size: 12px; padding-left: 10px; }}
    QLabel#AccentText {{ color: {accent}; font-size: 13px; padding: 2px 6px; }}
    QLabel#Greeting {{ font-family: "Georgia"; font-size: 34px; letter-spacing: -1px; }}
    QFrame#Card {{ background: {secondary}; border: 1px solid {line}; border-radius: 16px; }}
    QFrame#Composer {{ background: {composer}; border: 1px solid {line}; border-radius: 26px; }}
    QFrame#Composer[focused="true"] {{ border-color: {"#6f5f92" if dark else "#c7bee1"}; }}
    QFrame#Rule {{ background: {line}; max-height: 1px; min-height: 1px; }}
    QTextEdit#UserBubble, QTextEdit#AssistantBubble {{ padding: 11px 16px; border-radius: 17px; font-size: 15px; }}
    QTextEdit#UserBubble {{ background: #7536c4; color: white; border-bottom-right-radius: 5px; }}
    QTextEdit#AssistantBubble {{ background: {tray}; border-bottom-left-radius: 5px; }}
    QLineEdit {{ background: {bg}; border: 1px solid {line}; border-radius: 9px; padding: 8px 10px;
        color: {ink}; selection-background-color: #7352b1; selection-color: white; }}
    QLineEdit:focus {{ border-color: #9f8acb; }}
    QLineEdit#PromptInput {{ background: transparent; border: none; font-size: 15px; padding: 0 4px; }}
    QPushButton {{ background: {tray}; border: 1px solid {line}; border-radius: 10px; padding: 7px 13px; font-size: 13px; }}
    QPushButton#Flat, QPushButton#Nav, QPushButton#Idea, QPushButton#Voice, QPushButton#Foot {{
        background: transparent; border: none; padding: 0; border-radius: 9px; }}
    QPushButton#Nav, QPushButton#Idea, QPushButton#Foot {{ text-align: left; font-size: 14px; padding-left: 10px; }}
    QPushButton#Idea {{ padding-left: 12px; }}
    QPushButton#Foot {{ color: #fff; font-weight: 500; }}
    QPushButton#Foot[iconOnly="true"] {{ padding: 0; }}
    QPushButton#Foot:hover {{ background: rgba(255,255,255,0.13); }}
    QPushButton#Voice {{ color: {dim}; padding: 5px 10px; border-radius: 15px; }}
    QPushButton:hover, QPushButton#Flat:hover, QPushButton#Idea:hover, QPushButton#Voice:hover,
    QPushButton#Nav:hover {{ background: {hover}; }}
    QPushButton:pressed, QPushButton#Nav:pressed {{ background: {selected}; }}
    QPushButton:focus {{ border: 1px solid #987ec7; }}
    QPushButton#Nav:focus, QPushButton#Flat:focus, QPushButton#Idea:focus, QPushButton#Voice:focus {{ background: {selected}; }}
    QPushButton:disabled {{ color: {dim}; }}
    QPushButton#PrimaryBtn {{ background: #7536d0; color: #fff; border: none; font-weight: 600; padding: 9px 16px; }}
    QPushButton#PrimaryBtn:hover {{ background: #6228b5; }}
    QPushButton#Send, QPushButton#Stop {{ background: #7536c4; border: none; border-radius: 18px; padding: 0; }}
    QPushButton#Send:hover {{ background: #874bda; }}
    QPushButton#Stop {{ background: #572098; }}
    QListWidget, QScrollArea, QScrollArea > QWidget > QWidget {{ border: none; background: transparent; }}
    QListWidget {{ outline: none; font-size: 13px; }}
    QListWidget::item {{ height: 36px; padding-left: 9px; border-radius: 8px; }}
    QListWidget::item:hover {{ background: {hover}; }}
    QListWidget::item:selected {{ color: {ink}; background: {selected}; }}
    QScrollBar:vertical {{ width: 6px; background: transparent; }}
    QScrollBar::handle:vertical {{ background: {"#454552" if dark else "#d6d5df"}; border-radius: 3px; min-height: 28px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QMenu {{ background: {composer}; padding: 5px; border: 1px solid {line}; }}
    QMenu::item {{ padding: 6px 20px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {selected}; }}
    QMenu::separator {{ height: 1px; background: {line}; margin: 4px; }}
    QToolTip {{ background: {ink}; color: {bg}; padding: 5px; border: none; }}
    """
