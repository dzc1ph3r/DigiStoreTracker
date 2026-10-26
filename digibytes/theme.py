"""Obsidian-inspired charcoal surfaces and violet accents."""

INK = '#dadada'
MUTED = '#9e9e9e'
ACCENT = '#a88bfa'

STYLES = '''
QWidget { font-family: "Noto Sans", "DejaVu Sans", sans-serif; font-size: 13px; color: #dadada; }
QMainWindow, QWidget#workspace { background: #1e1e1e; }
QWidget#sidebar { background: #181818; border: none; }
QWidget#sidebar QLabel { color: #a3a3a3; background: transparent; }
QWidget#sidebar QLabel#brand { color: #efefef; font-size: 24px; font-weight: 750; }
QLabel#navCaption { color: #777777; font-size: 10px; font-weight: 700; letter-spacing: 2px; }
QPushButton#nav { background: transparent; border: 1px solid transparent; border-radius: 6px; color: #ababab; text-align: left; padding: 12px 16px; font-weight: 500; }
QPushButton#nav:hover { background: #252525; color: white; }
QPushButton#nav:checked { background: #32283f; border: 1px solid #4b3d61; color: #d7c4ff; font-weight: 700; }
QPushButton#nav[rtl="true"] { text-align: right; }
QFrame#navFooter { background: #202020; border: 1px solid #303030; border-radius: 8px; }
QLabel#heading { font-size: 28px; font-weight: 750; letter-spacing: -0.6px; }
QLabel#muted { color: #9e9e9e; }
QLabel#eyebrow { color: #9e9e9e; font-size: 10px; letter-spacing: 1.4px; font-weight: 700; }
QLabel#sectionTitle { font-size: 15px; font-weight: 700; }
QFrame#card { background: #272727; border: 1px solid #353535; border-radius: 9px; }
QFrame#card QLabel, QFrame#card QWidget#transparent { background: transparent; border: none; }
QFrame#hero { background: #282331; border: 1px solid #41364f; border-radius: 9px; }
QFrame#hero QLabel { background: transparent; color: #d2bfff; }
QLabel#heroTitle { font-size: 21px; font-weight: 700; }
QLabel#statValue { font-size: 27px; font-weight: 750; letter-spacing: -0.7px; }
QLabel#statLabel { color: #ababab; font-size: 12px; font-weight: 600; }
QLabel#pill { background: #30283e; color: #c3a8ff; border-radius: 6px; padding: 5px 9px; font-size: 11px; font-weight: 600; max-height: 22px; }
QLabel#toast { background: #25322e; color: #a8d3b4; border: 1px solid #3a5144; border-radius: 8px; padding: 10px 14px; }
QLabel#toast[error="true"] { background: #382829; color: #ed9c98; border-color: #624045; }
QPushButton { background: #272727; border: 1px solid #3b3b3b; border-radius: 8px; padding: 9px 14px; font-weight: 600; }
QPushButton:hover { background: #333333; border-color: #515151; }
QPushButton:pressed { background: #3c3c3c; }
QPushButton:disabled { color: #686868; background: #242424; border-color: #303030; }
QPushButton#primary { background: #7855c8; color: white; border-color: #7855c8; }
QPushButton#primary:hover { background: #8966d7; border-color: #8966d7; }
QPushButton#primary:disabled { background: #4c405f; border-color: #4c405f; color: #a99dbb; }
QPushButton#ghost { border: none; background: transparent; color: #a88bfa; padding: 6px 8px; }
QPushButton#ghost:hover { background: #322b3e; }
QPushButton#notificationBell { color: #d7c4ff; padding: 5px; font-size: 11px; font-weight: 700; }
QPushButton#notificationBell:hover { background: #322b3e; border-color: #594675; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QPlainTextEdit:focus, QTextBrowser:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #a88bfa; }
QLineEdit, QComboBox, QPlainTextEdit, QTextBrowser, QSpinBox, QDoubleSpinBox { background: #272727; border: 1px solid #3b3b3b; border-radius: 8px; padding: 9px 11px; selection-background-color: #493761; selection-color: #dadada; }
QLineEdit[invalid="true"] { border-color: #ed9c98; background: #342829; }
QLineEdit { min-height: 18px; }
QComboBox { min-height: 18px; padding-right: 25px; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: #272727; color: #dadada; border: 1px solid #3b3b3b; selection-background-color: #382b4c; selection-color: #d8c5ff; padding: 5px; }
QTableWidget { background: #272727; alternate-background-color: #252525; border: none; gridline-color: #303030; selection-background-color: #352b45; selection-color: #dadada; outline: none; }
QListWidget { background: #272727; border: 1px solid #353535; border-radius: 8px; padding: 5px; }
QListWidget::item { padding: 10px; border-bottom: 1px solid #353535; }
QListWidget::item:selected { background: #352b45; color: #d8c5ff; }
QTableWidget::item { padding: 9px 13px; border-bottom: 1px solid #303030; }
QTableWidget::item:selected { background: #352b45; color: #d8c5ff; }
QTableWidget::item:focus { border: none; }
QHeaderView::section { background: #242424; border: none; border-bottom: 1px solid #353535; color: #999999; font-weight: 600; font-size: 11px; padding: 12px 13px; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { border: none; background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: #494949; min-height: 30px; border-radius: 3px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { border: none; height: 8px; background: #1e1e1e; }
QScrollBar::handle:horizontal { background: #494949; border-radius: 3px; min-width: 30px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QDialog { background: #1e1e1e; }
QLabel#formTitle { font-size: 22px; font-weight: 750; }
QLabel#fieldLabel { font-weight: 600; font-size: 12px; }
QLabel#error { color: #ed9c98; background: #382829; padding: 10px; border-radius: 7px; }
QFrame#preview { background: #2d2737; border: 1px solid #493c5c; border-radius: 9px; }
QFrame#preview QLabel { background: transparent; color: #c8b3f2; }
QTabWidget::pane { border: none; padding-top: 12px; }
QTabBar::tab { padding: 10px 18px; color: #999999; border-bottom: 2px solid transparent; }
QTabBar::tab:selected { color: #a88bfa; border-bottom-color: #a88bfa; font-weight: 700; }
QProgressBar { background: #363636; border: none; border-radius: 4px; min-height: 7px; max-height: 7px; }
QProgressBar::chunk { background: #a88bfa; border-radius: 4px; }
QToolTip { background: #38303f; color: white; border: none; padding: 8px; }
'''

# Qt palettes also cover controls not painted by style sheets (menus and dialogs).
def apply_palette(application):
    from PySide6.QtGui import QColor, QPalette
    palette = QPalette()
    colors = {
        QPalette.ColorRole.Window: '#1e1e1e', QPalette.ColorRole.WindowText: '#dadada',
        QPalette.ColorRole.Base: '#272727', QPalette.ColorRole.AlternateBase: '#252525',
        QPalette.ColorRole.Text: '#dadada', QPalette.ColorRole.Button: '#2b2b2b',
        QPalette.ColorRole.ButtonText: '#dadada', QPalette.ColorRole.Highlight: '#493761',
        QPalette.ColorRole.HighlightedText: '#eee6ff', QPalette.ColorRole.ToolTipBase: '#38303f',
        QPalette.ColorRole.ToolTipText: '#eeeeee', QPalette.ColorRole.PlaceholderText: '#777777',
        QPalette.ColorRole.Link: '#c3a8ff',
    }
    for role, value in colors.items():
        palette.setColor(role, QColor(value))
    application.setPalette(palette)
