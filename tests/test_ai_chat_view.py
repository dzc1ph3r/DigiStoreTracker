"""Formatted model text cannot load resources, navigate links or interpret user HTML."""

import os
import unittest

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from PySide6.QtCore import QEventLoop, QTimer, QUrl
from PySide6.QtGui import QTextDocument, QTextTable
from PySide6.QtWidgets import QApplication
from digibytes.ai_chat_view import ChatView

APPLICATION = QApplication.instance() or QApplication([])


class ChatViewTests(unittest.TestCase):
    def test_markdown_headings_lists_and_tables_are_rendered(self):
        view = ChatView()
        view.appendPlainText('You: <b>literal user input</b>')
        view.appendMarkdown('## Sales\n\n**Revenue:** $12.00\n\n- Two units\n\n| Product | Price |\n| --- | --- |\n| Demo | $6.00 |')
        text = view.toPlainText()
        self.assertIn('<b>literal user input</b>', text)
        self.assertNotIn('## Sales', text)
        self.assertNotIn('**Revenue:**', text)
        self.assertIn('Revenue:', text)
        self.assertTrue(any(isinstance(frame, QTextTable) for frame in view.document().rootFrame().childFrames()))
        view.deleteLater()

    def test_images_html_and_links_cannot_load_or_navigate(self):
        view = ChatView()
        view.appendMarkdown('![image](file:///private/ledger.png)\n\n[link](https://example.invalid)\n\n<img src="file:///private/data">')
        self.assertFalse(view.openLinks())
        self.assertFalse(view.openExternalLinks())
        self.assertEqual(bytes(view.loadResource(QTextDocument.ResourceType.ImageResource, QUrl('file:///private/data'))), b'')
        self.assertEqual(view.source(), QUrl())
        view.deleteLater()

    def test_latex_arrows_are_readable_and_currency_is_preserved(self):
        view = ChatView()
        view.appendMarkdown('Feedback: follow the steps $\\rightarrow$ more sales.\n\nPrice: $12.00')
        text = view.toPlainText()
        self.assertIn('→', text)
        self.assertNotIn('\\rightarrow', text)
        self.assertIn('$12.00', text)
        view.deleteLater()

    def test_user_and_assistant_turns_have_distinct_colors(self):
        view = ChatView()
        view.appendUserMessage('Check inventory')
        view.appendAssistantLabel('AI explanation')
        cursor = view.document().find('You: Check inventory')
        self.assertFalse(cursor.isNull())
        self.assertEqual(cursor.charFormat().foreground().color().name(), '#9fc5ff')
        cursor = view.document().find('AI explanation')
        self.assertFalse(cursor.isNull())
        self.assertEqual(cursor.charFormat().foreground().color().name(), '#c3a8ff')
        view.deleteLater()

    def test_answer_is_revealed_before_completion_callback(self):
        view = ChatView()
        finished = []
        view.animateMarkdown('## Answer\n\nA progressive response.', lambda: finished.append(True))
        self.assertNotIn('progressive response', view.toPlainText())
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(500)
        while not finished and timer.isActive():
            loop.exec()
        self.assertTrue(finished)
        self.assertIn('progressive response.', view.toPlainText())
        self.assertNotIn('## Answer', view.toPlainText())
        view.deleteLater()

    def test_streamed_answer_is_formatted_on_completion_and_discardable(self):
        view = ChatView()
        view.appendUserMessage('Question')
        view.appendStreamText('Draft that needs tools')
        view.resetStream()
        self.assertNotIn('Draft that needs tools', view.toPlainText())
        view.appendStreamText('## Verified\n\n**Revenue:** $12.00')
        view.finishStream('## Verified\n\n**Revenue:** $12.00', 'Verified answer')
        rendered = view.toPlainText()
        self.assertIn('Verified answer', rendered)
        self.assertIn('Revenue: $12.00', rendered)
        self.assertNotIn('## Verified', rendered)
        view.deleteLater()
