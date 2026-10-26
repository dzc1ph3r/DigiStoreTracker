"""Selectable Markdown conversation display without HTML, resources or navigation."""

import re

from PySide6.QtCore import QByteArray, QTimer
from PySide6.QtGui import QColor, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument
from PySide6.QtWidgets import QTextBrowser


class ChatView(QTextBrowser):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._entries = []
        self._animation = None
        self._stream_role_index = None
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.document().setDefaultStyleSheet('''
            h1, h2, h3 { color: #c3a8ff; margin-top: 14px; margin-bottom: 8px; }
            p, li { line-height: 145%; }
            table { border-collapse: collapse; margin: 10px 0; }
            th, td { border: 1px solid #555; padding: 7px; }
            th { background-color: #342b45; }
            code, pre { background-color: #202020; color: #c3a8ff; }
        ''')

    def loadResource(self, resource_type, name):
        # Model Markdown can contain file/remote images. Never load any resource.
        return QByteArray()

    def appendPlainText(self, text):
        self._add_entry(('plain', text))

    def appendUserMessage(self, text, label='You'):
        """Render the user's turn as a visually distinct, literal text block."""
        self._append_role_line(label + ': ' + text, '#9fc5ff', '#263448')

    def appendAssistantLabel(self, text):
        self._append_role_line(text, '#c3a8ff', '#30283b')

    def _append_role_line(self, text, foreground, background):
        self._add_entry(('role', text, foreground, background))

    def _add_entry(self, entry):
        if sum(len(item[1]) for item in self._entries) + len(entry[1]) > 120_000:
            self._entries.clear()
        self._entries.append(entry)
        self._render()

    def _render(self):
        super().clear()
        cursor = self.textCursor()
        for index, entry in enumerate(self._entries):
            kind, text = entry[:2]
            if index:
                cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
            if kind == 'role':
                _, text, foreground, background = entry
                block = QTextBlockFormat()
                block.setTopMargin(8)
                block.setBottomMargin(8)
                block.setLeftMargin(9)
                block.setRightMargin(6)
                block.setBackground(QColor(background))
                cursor.setBlockFormat(block)
                char = QTextCharFormat()
                char.setForeground(QColor(foreground))
                char.setFontWeight(600)
                cursor.setCharFormat(char)
                cursor.insertText(text)
            elif kind == 'markdown':
                cursor.insertMarkdown(self._normalize_math(text), QTextDocument.MarkdownFeature.MarkdownDialectGitHub
                                      | QTextDocument.MarkdownFeature.MarkdownNoHTML)
            elif kind == 'stream':
                cursor.setCharFormat(QTextCharFormat())
                cursor.insertText(text)
            else:
                cursor.setCharFormat(QTextCharFormat())
                cursor.insertText(text)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()

    def animateMarkdown(self, text, finished=None):
        """Reveal the completed answer in readable chunks, then render its Markdown."""
        if self._animation is not None:
            self._animation.stop()
        self._entries.append(('markdown', ''))
        remaining = [text[index:index + 32] for index in range(0, len(text), 32)] or ['']
        current = ['']
        timer = QTimer(self)
        timer.setInterval(16)

        def tick():
            if remaining:
                current[0] += remaining.pop(0)
                self._entries[-1] = ('markdown', current[0])
                self._render()
                return
            timer.stop()
            self._animation = None
            if finished:
                finished()

        timer.timeout.connect(tick)
        self._animation = timer
        self._render()
        timer.start()

    def appendStreamText(self, text, label='AI is writing…'):
        if not text:
            return
        if sum(len(item[1]) for item in self._entries) + len(text) + len(label) > 120_000:
            self.resetStream()
            self._entries.clear()
        if self._stream_role_index is None:
            self._stream_role_index = len(self._entries)
            self._entries.extend((('role', label, '#c3a8ff', '#30283b'), ('stream', '')))
        self._entries[-1] = ('stream', self._entries[-1][1] + text)
        self._render()

    def resetStream(self):
        if self._stream_role_index is not None:
            del self._entries[self._stream_role_index:]
            self._stream_role_index = None
            self._render()

    def finishStream(self, text, label):
        if self._stream_role_index is None:
            self.appendAssistantLabel(label)
            self.animateMarkdown(text)
            return False
        self._entries[self._stream_role_index] = ('role', label, '#c3a8ff', '#30283b')
        self._entries[self._stream_role_index + 1] = ('markdown', text)
        self._stream_role_index = None
        self._render()
        return True

    def clear(self):
        if getattr(self, '_animation', None) is not None:
            self._animation.stop()
            self._animation = None
        if hasattr(self, '_entries'):
            self._entries.clear()
            self._stream_role_index = None
        super().clear()

    def appendMarkdown(self, text):
        self._add_entry(('markdown', text))

    @staticmethod
    def _normalize_math(text):
        # Models often use a few LaTeX symbols in prose. Qt's Markdown renderer
        # does not typeset math, so translate common symbols into readable text.
        replacements = {
            r'\rightarrow': '→', r'\to': '→', r'\leftarrow': '←',
            r'\times': '×', r'\cdot': '·', r'\leq': '≤', r'\geq': '≥',
            r'\neq': '≠', r'\approx': '≈', r'\%': '%',
        }
        for source, target in replacements.items():
            text = text.replace(source, target)
        # Strip inline-math delimiters after symbol conversion; preserve content.
        text = text.replace('\\(', '').replace('\\)', '')
        text = text.replace('\\[', '').replace('\\]', '')
        return re.sub(r'\$([^$\n]*[→←×·≤≥≠≈][^$\n]*)\$', r'\1', text)
