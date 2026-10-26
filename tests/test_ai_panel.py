"""Real offscreen Qt Copilot with fictional ledger/model and zero network traffic."""

import asyncio
import json
import os
import threading
import time

os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtWidgets import QMessageBox
from unittest.mock import patch

from ai_support import LedgerFixture
from digibytes.ai import CopilotError, ToolCall
from digibytes.ai.provider import Locality, ModelResponse, ProviderSpec
from digibytes.ai_panel import CopilotPanel
from digibytes.i18n import tr

APPLICATION = QApplication.instance() or QApplication([])


class Model:
    def __init__(self, locality=Locality.LOCAL, gate=None):
        self.locality, self.gate = locality, gate
        self.verified = False
        self.requests = []
        self.schemas = []
        self.threads = []

    @property
    def spec(self):
        return ProviderSpec('fictional', self.locality, self.verified)

    async def verify(self):
        self.threads.append(threading.get_ident())
        self.verified = True
        return self.spec

    async def generate(self, messages, schemas):
        self.threads.append(threading.get_ident())
        self.requests.append(messages)
        self.schemas.append(schemas)
        while self.gate is not None and not self.gate.is_set():
            await asyncio.sleep(.01)
        if messages[-1].role == 'user':
            return ModelResponse(tool_calls=(ToolCall('summary-' + str(len(self.requests)),
                'get_business_summary', {'currency': 'USD'}),))
        return ModelResponse('<b>Model explanation</b> — verify the ledger.')


class BalanceModel(Model):
    async def generate(self, messages, schemas):
        self.requests.append((messages, schemas))
        if messages[-1].role == 'user':
            return ModelResponse(tool_calls=(ToolCall('balance-1', 'get_account_balances', {'currency': 'USD'}),))
        return ModelResponse('These are recorded balances, not live balances.')


class DraftModel(Model):
    async def generate(self, messages, schemas):
        self.requests.append(messages)
        self.schemas.append(schemas)
        if messages[-1].role == 'user':
            return ModelResponse(tool_calls=(ToolCall('draft-' + str(len(self.requests)), 'prepare_price_change',
                {'product_id': 1, 'currency': 'USD', 'proposed_price_minor': 1500}),))
        return ModelResponse('A pricing preview is ready for your review.')


class PanelTests(LedgerFixture):
    def setUp(self):
        super().setUp()
        self.owner = QWidget()
        self.owner.store = self.store
        self.owner.currency = 'USD'
        self.owner.ai_context_page = 'Inventory'
        self.owner.restoring_data = False
        self.language = 'en'
        self.owner.t = lambda text: tr(self.language, text)
        self.model = Model()
        self.factories = []
        def factory(*args):
            self.factories.append(args)
            return self.model
        self.panel = CopilotPanel(self.owner, provider_factory=factory)
        self.panel.provider.setCurrentIndex(0)
        self.panel.model.setText('fictional-model')
        self.panel.show()

    def tearDown(self):
        self.panel.shutdown()
        self.panel.close()
        self.panel.deleteLater()
        self.owner.deleteLater()
        APPLICATION.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APPLICATION.processEvents()
        super().tearDown()

    def wait_answer(self):
        deadline = time.monotonic() + 5
        while self.panel.busy and time.monotonic() < deadline:
            APPLICATION.processEvents()
            time.sleep(.005)
        self.assertFalse(self.panel.busy, 'Worker did not complete')
        self.assertIn('verified results available', self.panel.status.text())

    def test_worker_grounding_plain_text_and_session_reset_without_ledger_writes(self):
        before = self.ledger_dump()
        self.panel.question.setText('Summarize my USD sales this month.')
        main_thread = threading.get_ident()
        self.panel.ask()
        self.wait_answer()
        self.assertTrue(all(identity != main_thread for identity in self.model.threads))
        self.assertIn('<b>Model explanation</b>', self.panel.chat.toPlainText())
        self.assertIn('get_business_summary', self.panel.evidence.toPlainText())
        self.assertIn('end dates are exclusive', self.panel.evidence.toPlainText())
        self.assertIn('USD', self.panel.evidence.toPlainText())
        self.assertTrue(any('DigiBytes Inventory section' in message.content
                            for message in self.model.requests[0]))
        self.assertEqual(before, self.ledger_dump())
        self.assertIsNotNone(self.panel.session)
        self.panel.model.setText('another-model')
        self.assertIsNone(self.panel.session)
        self.assertEqual(self.panel.chat.toPlainText(), '')

    def test_general_chat_without_tools_has_clear_unverified_label(self):
        class GeneralModel(Model):
            async def generate(inner, messages, schemas):
                inner.requests.append(messages)
                return ModelResponse('## Welcome\n\nI can help with business planning and other questions.')
        self.model = GeneralModel()
        self.panel.question.setText('Hello, are you here?')
        self.panel.ask()
        deadline = time.monotonic() + 5
        while self.panel.busy and time.monotonic() < deadline:
            APPLICATION.processEvents()
            time.sleep(.005)
        self.assertFalse(self.panel.busy)
        self.assertIn('General answer · not verified', self.panel.chat.toPlainText())
        self.assertIn('No ledger or supplier tools were used', self.panel.evidence.toPlainText())
        self.assertEqual(len(self.model.requests), 1)
        self.panel.suggest('Summarize my {currency} sales this month.')
        self.assertTrue(self.panel._require_evidence)

    def prepare_card(self, *, cloud=False):
        self.model = DraftModel(Locality.CLOUD if cloud else Locality.LOCAL)
        if cloud:
            self.panel.provider.setCurrentIndex(1)
        self.panel.question.setText('Prepare a price preview.')
        self.panel.ask()
        self.wait_answer()
        self.assertEqual(len(self.panel.cards), 1)
        return next(iter(self.panel.cards))

    def test_preview_requires_confirmation_and_duplicate_click_cannot_apply_twice(self):
        from digibytes.ai_price_actions import price_audit
        identity = self.prepare_card()
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)
        self.assertEqual(price_audit(self.store), [])
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Cancel):
            self.panel.decide_proposal(identity, True)
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Yes):
            self.panel.decide_proposal(identity, True)
            self.panel.decide_proposal(identity, True)
        self.assertEqual(self.store.product(self.product_id)['price'], 1500)
        self.assertEqual(len(price_audit(self.store)), 1)
        self.assertIn('applied', self.panel.audit.toPlainText())

    def test_reject_and_stale_cards_never_change_price(self):
        from digibytes.ai_price_actions import price_audit
        identity = self.prepare_card()
        self.panel.decide_proposal(identity, False)
        self.assertEqual(price_audit(self.store)[0]['outcome'], 'rejected')
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)
        self.panel.new_conversation()
        identity = self.prepare_card()
        with self.store.db:
            self.store.db.execute('UPDATE products SET cost=cost+1 WHERE id=?', (self.product_id,))
        with patch.object(QMessageBox, 'exec') as confirmation:
            self.panel.decide_proposal(identity, True)
        confirmation.assert_not_called()
        self.assertIn('stale', self.panel.cards[identity][0].text())
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)

    def test_cloud_price_previews_work_without_permission_selectors(self):
        identity = self.prepare_card(cloud=True)
        self.assertIn('prepare_price_change', {json.loads(schema)['name'] for schema in self.model.schemas[0]})
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)
        self.assertTrue(self.panel.session.consent.drafts)
        self.panel.endpoint.setText('http://127.0.0.1:11435')
        self.assertIsNone(self.panel.session)
        self.assertEqual(self.panel.cards, {})
        self.panel.decide_proposal(identity, True)
        self.assertEqual(self.store.product(self.product_id)['price'], 1200)

    def test_explicit_cloud_model_in_local_mode_keeps_question_without_any_request(self):
        self.panel.model.setText('gemma4:31b-cloud')
        self.panel.question.setText('Summarize my USD sales this month.')
        self.panel.ask()
        self.assertFalse(self.panel.busy)
        self.assertEqual(self.factories, [])
        self.assertEqual(self.panel.question.text(), 'Summarize my USD sales this month.')
        self.assertIn('Select Ollama cloud', self.panel.status.text())
        self.assertNotIn('--mode', self.panel.status.text())
        self.assertEqual(self.panel.provider.currentIndex(), 0)

    def test_local_balance_permission_reads_current_ledger_and_names_stay_in_ui(self):
        self.model = BalanceModel()
        self.store.adjust_balance(self.usd, '5', 'A recorded balance update')
        before = self.ledger_dump()
        self.panel.question.setText('Show my USD account balances.')
        self.panel.ask()
        self.wait_answer()
        result = self.panel.session._history[-2]
        self.assertEqual(result.role, 'tool')
        self.assertEqual(json.loads(result.content)['data']['total_balance_minor'],
                         sum(row['balance'] for row in self.store.accounts() if row['currency'] == 'USD'))
        self.assertIn('get_account_balances', self.panel.evidence.toPlainText())
        self.assertIn('Binance:', self.panel.evidence.toPlainText())
        self.assertIn('not verified live balances', self.panel.evidence.toPlainText())
        self.assertEqual(self.ledger_dump(), before)

    def test_cloud_balance_access_is_enabled_without_extra_controls(self):
        self.model = BalanceModel(Locality.CLOUD)
        self.panel.provider.setCurrentIndex(1)
        self.panel.question.setText('Show my USD account balances.')
        self.panel.ask()
        self.wait_answer()
        messages, schemas = self.model.requests[-1]
        self.assertIn('get_account_balances', {json.loads(schema)['name'] for schema in schemas})
        self.assertTrue(self.panel.session.consent.balances)
        self.assertNotIn('Binance', messages[-1].content)
        self.assertIn('balance_minor', messages[-1].content)
        self.panel.new_conversation()
        self.assertIsNone(self.panel.session)
        self.assertEqual(self.panel.evidence.toPlainText(), '')



    def test_remote_alias_error_uses_desktop_guidance_and_restores_question(self):
        class RemoteAlias(Model):
            async def verify(self):
                raise CopilotError('cloud_consent_required', 'CLI instructions: --mode cloud_only')
        self.model = RemoteAlias()
        self.panel.question.setText('Sales?')
        self.panel.ask()
        deadline = time.monotonic() + 5
        while self.panel.busy and time.monotonic() < deadline:
            APPLICATION.processEvents()
            time.sleep(.005)
        self.assertFalse(self.panel.busy)
        self.assertIn('Select Ollama cloud', self.panel.chat.toPlainText())
        self.assertNotIn('--mode', self.panel.chat.toPlainText())
        self.assertEqual(self.panel.question.text(), 'Sales?')
        self.assertEqual(self.model.requests, [])

    def test_all_desktop_tools_and_cloud_sharing_are_enabled_without_selectors(self):
        from PySide6.QtWidgets import QComboBox
        self.model = Model(Locality.CLOUD)
        self.panel.provider.setCurrentIndex(1)
        self.panel.question.setText('Sales?')
        self.panel.ask()
        self.wait_answer()
        self.assertTrue(self.factories[0][3])
        policy, consent = self.panel.session.copilot.policy, self.panel.session.consent
        self.assertTrue(policy.cloud_sharing_enabled and policy.allow_balances and policy.allow_drafts and policy.allow_supplier)
        self.assertTrue(consent.conversation and consent.balances and consent.drafts and consent.supplier)
        names = {json.loads(schema)['name'] for schema in self.model.schemas[0]}
        self.assertTrue({'get_account_balances', 'prepare_price_change', 'search_supplier_catalog',
                         'prepare_supplier_purchase', 'prepare_supplier_margin_change'} <= names)
        self.assertEqual(self.panel.findChildren(QComboBox), [self.panel.provider])
        self.panel.new.click()
        self.assertIsNone(self.panel.session)
        self.panel.question.setText('Sales again?')
        self.panel.ask()
        self.wait_answer()
        self.assertTrue(self.panel.session.consent.supplier)

    def test_pending_request_keeps_event_loop_responsive_and_prevents_duplicate_send(self):
        gate = threading.Event()
        self.model = Model(gate=gate)
        try:
            self.panel.question.setText('Sales?')
            self.panel.ask()
            self.assertTrue(self.panel.busy)
            self.assertFalse(self.panel.settings.isEnabled())
            self.panel.ask()
            APPLICATION.processEvents()
            self.assertEqual(len(self.factories), 1)
        finally:
            gate.set()
            self.wait_answer()

    def test_arabic_controls_prompts_and_exclusive_period_label(self):
        self.language = 'ar'
        self.owner.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.panel.retranslate()
        self.assertEqual(self.panel.layoutDirection(), Qt.LayoutDirection.RightToLeft)
        self.assertEqual(self.panel.send.text(), 'اسأل المساعد')
        self.panel.suggest('Summarize my {currency} sales this month.')
        self.assertEqual(self.panel.question.text(), 'لخّص مبيعاتي بعملة USD لهذا الشهر.')
        self.assertIn('النتائج الموثّقة', self.panel.tabs.tabText(1))

    def test_invalid_ledger_error_is_visible_and_worker_finishes(self):
        original = self.store.path
        self.store.path = str(self.path.parent / 'missing.sqlite3')
        try:
            self.panel.question.setText('Sales?')
            self.panel.ask()
            deadline = time.monotonic() + 5
            while self.panel.busy and time.monotonic() < deadline:
                APPLICATION.processEvents()
                time.sleep(.005)
            self.assertFalse(self.panel.busy)
            self.assertIn('ledger_not_found', self.panel.status.text())
            self.assertIsNone(self.panel.session)
            self.assertTrue(self.panel.send.isEnabled())
            self.assertEqual(self.model.threads, [])
        finally:
            self.store.path = original
