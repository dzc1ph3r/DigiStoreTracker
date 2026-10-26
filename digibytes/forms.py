"""Accessible, translated forms with native bidirectional text editing."""

import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from .i18n import error_text
from .icons import icon
from .store import money, quantity


def label(text, name='', wrap=False):
    result = QLabel(text)
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setObjectName(name)
    result.setWordWrap(wrap)
    return result


class Value:
    def __init__(self, widget):
        self.widget = widget

    def get(self):
        if isinstance(self.widget, QComboBox):
            return self.widget.currentText()
        if isinstance(self.widget, QPlainTextEdit):
            return self.widget.toPlainText()
        return self.widget.text()

    def set(self, text):
        if isinstance(self.widget, QComboBox):
            self.widget.setCurrentText(str(text))
        elif isinstance(self.widget, QPlainTextEdit):
            self.widget.setPlainText(str(text))
        else:
            self.widget.setText(str(text))

    def changed(self, callback):
        signal = self.widget.currentTextChanged if isinstance(self.widget, QComboBox) else self.widget.textChanged
        signal.connect(lambda *_: callback())


class Form(QDialog):
    def __init__(self, parent, title, fields, save, help_text='', preview=None):
        super().__init__(parent)
        self.owner = parent
        self.t = parent.t
        self.save_callback = save
        self.preview_kind = preview
        self.variables = {}
        self.setWindowTitle(title)
        self.setWindowIcon(icon('brand'))
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setLayoutDirection(parent.layoutDirection())
        self.resize(540, 620)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 25, 28, 22)
        outer.setSpacing(14)
        outer.addWidget(label(title, 'formTitle'))
        if help_text:
            outer.addWidget(label(help_text, 'muted', True))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 4, 0)
        content_layout.setSpacing(13)
        basics = details = content_layout
        if any(choices == 'multiline' for _, _, choices in fields):
            tabs = QTabWidget()
            content_layout.addWidget(tabs)
            basics_widget, details_widget = QWidget(), QWidget()
            basics, details = QVBoxLayout(basics_widget), QVBoxLayout(details_widget)
            basics.setAlignment(Qt.AlignmentFlag.AlignTop)
            details.setAlignment(Qt.AlignmentFlag.AlignTop)
            basics.setSpacing(12)
            details.setSpacing(12)
            tabs.addTab(basics_widget, self.t('Pricing & stock'))
            tabs.addTab(details_widget, self.t('Product details'))
        first = None
        for key, initial, choices in fields:
            group = QVBoxLayout()
            group.setSpacing(6)
            field_label = label(self.t(key), 'fieldLabel')
            group.addWidget(field_label)
            if choices == 'multiline':
                widget = QPlainTextEdit()
                if parent.rtl:
                    option = widget.document().defaultTextOption()
                    option.setTextDirection(Qt.LayoutDirection.RightToLeft)
                    option.setAlignment(Qt.AlignmentFlag.AlignRight)
                    widget.document().setDefaultTextOption(option)
                widget.setMinimumHeight(125)
                widget.setTabChangesFocus(True)
                widget.setPlaceholderText(self.t('Features, requirements, or delivery notes…'
                    if key == 'Product information' else 'Supplier links and ordering steps…'))
            elif choices is not None:
                widget = QComboBox()
                widget.addItems(choices)
                widget.setMaxVisibleItems(12)
                widget.setMinimumContentsLength(15)
                widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            else:
                widget = QLineEdit()
                if parent.rtl:
                    widget.setAlignment(Qt.AlignmentFlag.AlignRight)
                if key in ('Customer / note',):
                    widget.setPlaceholderText(self.t('Optional notes…'))
                if key in ('Unit sale price', 'Unit cost', 'Opening stock', 'Quantity', 'Payment fee',
                           'Amount', 'Actual balance', 'Amount sent (source currency)', 'Fee (source currency)',
                           'Amount received (destination currency)', 'Unit purchase cost'):
                    widget.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
                    widget.setAlignment(Qt.AlignmentFlag.AlignLeft)
                    widget.setPlaceholderText('0.00' if key not in ('Quantity', 'Opening stock') else '0')
            widget.setAccessibleName(self.t(key))
            widget.setObjectName('field_' + key)
            field_label.setBuddy(widget)
            variable = Value(widget)
            variable.set(initial)
            self.variables[key] = variable
            variable.changed(lambda w=widget: self.clear_invalid(w))
            group.addWidget(widget)
            (details if choices == 'multiline' else basics).addLayout(group)
            first = first or widget
        content_layout.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self.preview = label('', 'muted', True)
        if preview:
            preview_frame = QFrame()
            preview_frame.setObjectName('preview')
            QVBoxLayout(preview_frame).addWidget(self.preview)
            outer.addWidget(preview_frame)
            for variable in self.variables.values():
                variable.changed(self.update_preview)
            self.update_preview()
        self.error = label('', 'error', True)
        self.error.hide()
        self.error.setAccessibleName(self.t('Details'))
        outer.addWidget(self.error)
        buttons = QHBoxLayout()
        cancel = QPushButton(self.t('Cancel'))
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        buttons.addStretch()
        self.save_button = QPushButton(icon('check', '#ffffff'), self.t('Save changes'))
        self.save_button.setObjectName('primary')
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.submit)
        buttons.addWidget(self.save_button)
        outer.addLayout(buttons)
        parent.dialogs.append(self)
        self.finished.connect(lambda _: parent.dialogs.remove(self) if self in parent.dialogs else None)
        screen = self.screen().availableGeometry()
        self.resize(min(550, screen.width() - 40), min(690, screen.height() - 80))
        self.open()
        if first:
            first.setFocus()

    def clear_invalid(self, widget):
        widget.setProperty('invalid', False)
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def update_preview(self):
        try:
            values = {key: value.get() for key, value in self.variables.items()}
            count = quantity(values['Quantity'])
            price = money(values['Unit sale price' if self.preview_kind == 'sale' else 'Unit purchase cost'])
            total = price * count
            if self.preview_kind == 'sale':
                fee = money(values['Payment fee'])
                if fee > total:
                    raise ValueError()
                text = self.t('Sale total') + ': ' + self.owner.fmt(total) + '\n'
                text += self.t('Net received') + ': ' + self.owner.fmt(total - fee)
            else:
                text = self.t('Purchase total') + ': ' + self.owner.fmt(total)
            self.preview.setText(text)
        except ValueError:
            self.preview.setText(self.t('Enter valid amounts to see the total.'))

    def submit(self):
        try:
            self.save_callback({key: value.get() for key, value in self.variables.items()})
        except (ValueError, sqlite3.Error, OSError) as exc:
            text = ('A product with this name and currency already exists.'
                    if isinstance(exc, sqlite3.IntegrityError) else str(exc))
            self.error.setText(error_text(self.owner.language, text))
            self.error.show()
            self.error.setFocus()
            return
        self.accept()
