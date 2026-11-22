"""ORBIT visual system: neutral graphite surfaces, one signal accent, DIN-style display type."""
from __future__ import annotations

# Surfaces (neutral, no hue)
BG = "#0A0A0B"
SURFACE = "#101012"
SURFACE_2 = "#16161A"
SURFACE_3 = "#1D1D22"
BORDER = "#222227"
BORDER_STRONG = "#2F2F36"
CODE_BG = "#0E0E11"

# Text
TEXT = "#ECECEE"
TEXT_2 = "#A3A3AB"
MUTED = "#686870"

# Single accent + muted status colors
ACCENT = "#FF6A3D"
SUCCESS = "#46B98A"
DANGER = "#E5534B"
WARN = "#D9A441"

FONT = "Segoe UI Variable Text"
DISPLAY = "Bahnschrift"
MONO = "Cascadia Mono"
MONO_STACK = "'Cascadia Mono', 'Cascadia Code', Consolas, monospace"

STYLESHEET = f"""
* {{ font-family: '{FONT}', 'Segoe UI'; font-size: 10pt; color: {TEXT}; outline: none; }}
QMainWindow, QDialog {{ background: {BG}; }}
QWidget#Sidebar {{ background: {SURFACE}; border-right: 1px solid {BORDER}; }}
QWidget#ActivityPanel {{ background: {SURFACE}; border-left: 1px solid {BORDER}; }}
QWidget#ChatContainer, QScrollArea#ChatScroll, QScrollArea#ChatScroll > QWidget > QWidget {{ background: {BG}; }}
QLabel {{ background: transparent; }}

QLabel#Wordmark {{ font-family: '{DISPLAY}'; font-size: 14pt; font-weight: 600; letter-spacing: 6px; }}
QLabel#Version {{ font-family: '{MONO}'; font-size: 7.5pt; color: {MUTED}; letter-spacing: 1px; }}
QLabel#SectionLabel {{ font-family: '{DISPLAY}'; color: {MUTED}; font-size: 8pt; letter-spacing: 2px; }}
QLabel#Muted {{ color: {MUTED}; }}
QLabel#Secondary {{ color: {TEXT_2}; }}
QLabel#Mono {{ font-family: '{MONO}'; font-size: 8.5pt; color: {TEXT_2}; }}
QLabel#Title {{ font-family: '{DISPLAY}'; font-size: 22pt; font-weight: 300; letter-spacing: 1px; }}
QLabel#Subtitle {{ color: {MUTED}; font-size: 10pt; }}
QLabel#StatusTitle {{ font-family: '{DISPLAY}'; font-size: 12pt; }}

QPushButton {{ background: transparent; border: 1px solid {BORDER_STRONG}; border-radius: 6px;
               padding: 6px 14px; color: {TEXT}; }}
QPushButton:hover {{ background: {SURFACE_3}; border-color: #3A3A42; }}
QPushButton:pressed {{ background: {SURFACE_2}; }}
QPushButton:focus {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ color: {MUTED}; border-color: {BORDER}; }}
QPushButton#Primary {{ background: {TEXT}; border: 1px solid {TEXT}; color: {BG}; font-weight: 600; }}
QPushButton#Primary:hover {{ background: #FFFFFF; }}
QPushButton#Primary:disabled {{ background: {SURFACE_3}; border-color: {SURFACE_3}; color: {MUTED}; }}
QPushButton#Danger {{ border-color: {BORDER_STRONG}; color: {DANGER}; }}
QPushButton#Danger:hover {{ border-color: {DANGER}; background: transparent; }}
QPushButton#Stop {{ background: transparent; border: 1px solid {ACCENT}; color: {ACCENT}; font-weight: 600; }}
QPushButton#Stop:hover {{ background: rgba(255,106,61,0.08); }}
QPushButton#Nav {{ text-align: left; border: none; border-radius: 6px; padding: 7px 10px; color: {TEXT_2}; }}
QPushButton#Nav:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
QPushButton#NewChat {{ text-align: left; padding: 8px 12px; border: 1px solid {BORDER_STRONG}; font-weight: 600; }}
QPushButton#NewChat:hover {{ border-color: {ACCENT}; background: transparent; }}
QPushButton#Ghost {{ border: none; padding: 3px 8px; color: {MUTED}; }}
QPushButton#Ghost:hover {{ color: {TEXT}; background: transparent; }}
QPushButton#Ghost:disabled {{ color: #3E3E45; }}
QPushButton#Suggestion {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px;
                          padding: 14px 16px; text-align: left; color: {TEXT_2}; }}
QPushButton#Suggestion:hover {{ border-color: {BORDER_STRONG}; background: {SURFACE_2}; color: {TEXT}; }}

QListWidget {{ background: transparent; border: none; }}
QListWidget::item {{ padding: 7px 10px; border-radius: 6px; color: {TEXT_2}; border-left: 2px solid transparent; }}
QListWidget::item:hover {{ background: {SURFACE_2}; color: {TEXT}; }}
QListWidget::item:selected {{ background: {SURFACE_3}; color: {TEXT}; border-left: 2px solid {ACCENT};
                              border-top-left-radius: 0; border-bottom-left-radius: 0; }}
QListWidget#Events::item, QListWidget#Plan::item {{ padding: 3px 0px; border: none; }}
QListWidget#Events::item:hover, QListWidget#Plan::item:hover,
QListWidget#Events::item:selected, QListWidget#Plan::item:selected {{ background: transparent; }}

QPlainTextEdit, QLineEdit, QTextEdit, QSpinBox, QComboBox {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 6px; padding: 6px 8px;
    selection-background-color: #3A3A42;
}}
QPlainTextEdit:focus, QLineEdit:focus, QTextEdit:focus, QSpinBox:focus, QComboBox:focus {{ border-color: {BORDER_STRONG}; }}
QComboBox QAbstractItemView {{ background: {SURFACE_2}; border: 1px solid {BORDER_STRONG}; selection-background-color: {SURFACE_3}; }}
QFrame#InputFrame {{ background: {SURFACE}; border: 1px solid {BORDER_STRONG}; border-radius: 10px; }}
QFrame#InputFrame[focused="true"] {{ border-color: #4A4A52; }}
QPlainTextEdit#Input {{ background: transparent; border: none; font-size: 10.5pt; padding: 4px 2px; }}

QFrame#UserBubble {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 10px; }}
QFrame#AssistantBlock {{ background: transparent; }}
QFrame#ToolCard {{ background: transparent; border: 1px solid {BORDER}; border-radius: 6px; }}
QFrame#ToolCard[state="failed"] {{ border-color: #4A2826; }}
QFrame#ApprovalCard {{ background: {SURFACE}; border: 1px solid {BORDER_STRONG}; border-left: 2px solid {ACCENT};
                       border-radius: 8px; }}
QFrame#ApprovalCard[done="true"] {{ border-left: 2px solid {BORDER_STRONG}; }}
QFrame#ReportCard {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px; }}
QFrame#ErrorCard {{ background: {SURFACE}; border: 1px solid #4A2826; border-left: 2px solid {DANGER}; border-radius: 8px; }}
QFrame#Card {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px; }}
QFrame#Rule {{ background: {BORDER}; max-height: 1px; min-height: 1px; border: none; }}
QPlainTextEdit#Mono {{ font-family: '{MONO}'; font-size: 8.5pt; background: {CODE_BG}; border: 1px solid {BORDER};
                       color: {TEXT_2}; }}
QTextBrowser {{ background: transparent; border: none; }}

QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {SURFACE_3}; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {BORDER_STRONG}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; width: 0; background: none; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {SURFACE_3}; border-radius: 3px; }}

QStatusBar {{ background: {SURFACE}; border-top: 1px solid {BORDER}; }}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {MUTED}; padding: 0 10px; font-family: '{MONO}'; font-size: 8pt; }}
QTabWidget::pane {{ border: 1px solid {BORDER}; border-radius: 8px; top: -1px; background: {SURFACE}; }}
QTabBar::tab {{ background: transparent; padding: 8px 16px; color: {MUTED}; font-family: '{DISPLAY}';
                letter-spacing: 1px; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTableWidget {{ background: {SURFACE}; border: 1px solid {BORDER}; gridline-color: {BORDER}; border-radius: 6px;
                selection-background-color: {SURFACE_3}; }}
QHeaderView::section {{ background: {SURFACE_2}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER};
                        padding: 6px; font-family: '{DISPLAY}'; letter-spacing: 1px; }}
QProgressBar {{ background: {SURFACE_3}; border: none; border-radius: 1px; }}
QProgressBar::chunk {{ background: {TEXT_2}; border-radius: 1px; }}
QToolTip {{ background: {SURFACE_2}; color: {TEXT}; border: 1px solid {BORDER_STRONG}; padding: 5px; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {BORDER_STRONG}; border-radius: 3px; background: {SURFACE_2}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QMenu {{ background: {SURFACE_2}; border: 1px solid {BORDER_STRONG}; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 4px; }}
QMenu::item:selected {{ background: {SURFACE_3}; }}
QSplitter::handle {{ background: {BORDER}; }}
"""
