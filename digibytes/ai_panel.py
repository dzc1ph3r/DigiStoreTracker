"""Desktop Copilot and reviewed proposals; workers never touch Qt or the Store connection."""

import asyncio
import json
import logging
from pathlib import Path
import queue
import threading

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QProgressBar, QPushButton, QTabWidget, QVBoxLayout, QWidget,
    QFrame, QMessageBox, QScrollArea,
)

from .ai import Copilot, CopilotError, Policy, ProviderMode
from .ai.context import CloudConsent
from .ai.conversation import Conversation
from .ai.credentials import CloudKeyStore
from .ai.providers import CloudProvider, OllamaProvider
from .ai.providers.chat import is_ollama_cloud_model
from .icons import icon
from .theme import ACCENT
from .ai_price_actions import decide_price, price_audit
from .ai_sale_actions import decide_sale
from .ai_expense_actions import decide_expense
from .ai_product_actions import decide_product
from .ai_chat_view import ChatView
from .ai.supplier import SupplierTools
from .ai.prospects import ProspectSearch
from .quickdigi import QuickDigiClient, SupplierCredentials
from .supplier_trading import SupplierJournal
from .vps_ai import VpsCopilotClient


class CopilotPanel(QWidget):
    def __init__(self, owner, *, provider_factory=None):
        super().__init__()
        self.owner = owner
        self.provider_factory = provider_factory or self.make_provider
        self.results = queue.Queue()
        self.session = None
        self.last_question = ''
        self.busy = self.closed = False
        self.bindings = []
        self.cards = {}
        self.sale_cards = {}
        self.expense_cards = {}
        self.product_cards = {}
        self.supplier_cards = {}
        self.margin_cards = {}
        self.remote_cards = {}
        self.vps = VpsCopilotClient()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.intro = QLabel()
        self.intro.setWordWrap(True)
        layout.addWidget(self.intro)
        self.bind(self.intro, 'Analyze your store, prepare expenses, sales and price actions, then approve exact changes here. Supplier purchases and transfers are not executed by Copilot.')
        settings = QWidget()
        form = QFormLayout(settings)
        self.provider = QComboBox()
        self.provider.addItems(['Ollama · Local', 'Ollama · Cloud', 'HTTPS · Cloud', 'DigiBytes VPS'])
        self.model = QLineEdit()
        self.model.setPlaceholderText('model:tag')
        self.model.setMaxLength(120)
        self.endpoint = QLineEdit('http://127.0.0.1:11434')
        self.endpoint.setMaxLength(2048)
        self.endpoint.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        for text, widget in (('AI provider', self.provider), ('Model', self.model), ('API endpoint', self.endpoint)):
            title = QLabel()
            self.bind(title, text)
            if text == 'Model':
                self.model_label = title
            elif text == 'API endpoint':
                self.endpoint_label = title
            widget.setAccessibleName(owner.t(text))
            form.addRow(title, widget)
        self.key_hint = QLabel()
        self.key_hint.setWordWrap(True)
        self.bind(self.key_hint, 'Ollama uses its own sign-in. HTTPS providers use the API key already saved with the Copilot CLI in your system credential store.')
        form.addRow(self.key_hint)
        self.configure = QPushButton()
        self.bind(self.configure, 'Provider settings')
        self.configure.setCheckable(True)
        self.configure.setChecked(True)
        self.configure.toggled.connect(settings.setVisible)
        layout.addWidget(self.configure)
        layout.addWidget(settings)
        self.settings = settings
        connection = QFrame()
        connection.setObjectName('card')
        connection_layout = QVBoxLayout(connection)
        self.vps_intro = QLabel()
        self.vps_intro.setWordWrap(True)
        self.bind(self.vps_intro, 'DigiBytes VPS uses the secure server configured in the app. AI reads and changes the VPS ledger, separate from this computer.')
        connection_layout.addWidget(self.vps_intro)
        vps_actions = QHBoxLayout()
        self.vps_pair = QPushButton()
        self.bind(self.vps_pair, 'Connect and start pairing')
        self.vps_pair.clicked.connect(self.start_vps_pairing)
        self.vps_check = QPushButton()
        self.bind(self.vps_check, 'Check pairing')
        self.vps_check.clicked.connect(self.check_vps_pairing)
        self.vps_disconnect = QPushButton()
        self.bind(self.vps_disconnect, 'Disconnect VPS')
        self.vps_disconnect.clicked.connect(self.disconnect_vps)
        for button in (self.vps_pair, self.vps_check, self.vps_disconnect):
            vps_actions.addWidget(button)
        connection_layout.addLayout(vps_actions)
        self.vps_status = QLabel()
        self.vps_status.setWordWrap(True)
        connection_layout.addWidget(self.vps_status)
        layout.addWidget(connection)
        self.refresh_vps_status()
        self.provider.currentIndexChanged.connect(self.provider_changed)
        self.model.textChanged.connect(self.config_changed)
        self.endpoint.textChanged.connect(self.config_changed)
        row = QHBoxLayout()
        for title, question in (
            ('Monthly sales', 'Summarize my {currency} sales this month.'),
            ('Low stock', 'Which {currency} products need restocking?'),
            ('Product performance', 'Analyze my {currency} product performance this month.'),
            ('Account balances', 'Show my {currency} account balances.'),
        ):
            button = QPushButton()
            self.bind(button, title)
            button.clicked.connect(lambda checked=False, q=question: self.suggest(q))
            row.addWidget(button)
        layout.addLayout(row)
        pricing = QPushButton()
        self.bind(pricing, 'Suggest USD prices with at least $4 gross margin')
        pricing.clicked.connect(lambda: self.suggest('Prepare price-change proposals for my USD products with at least $4 gross margin per unit before fees.'))
        layout.addWidget(pricing)
        supplier = QPushButton()
        self.bind(supplier, 'Browse QuickDigi offers with Copilot')
        supplier.clicked.connect(lambda: self.suggest('Show available QuickDigi offers and their unit costs. Do not buy anything.'))
        layout.addWidget(supplier)
        self.tabs = QTabWidget()
        self.tabs.setMinimumHeight(360)
        self.chat = ChatView()
        self.chat.setReadOnly(True)
        self.chat.setMinimumHeight(200)
        self.evidence = QPlainTextEdit()
        self.evidence.setReadOnly(True)
        self.evidence.setMinimumHeight(200)
        self.evidence.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.tabs.addTab(self.chat, '')
        self.tabs.addTab(self.evidence, '')
        self.proposal_scroll = QScrollArea()
        self.proposal_scroll.setWidgetResizable(True)
        self.proposal_body = QWidget()
        self.proposal_layout = QVBoxLayout(self.proposal_body)
        self.proposal_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.proposal_scroll.setWidget(self.proposal_body)
        self.tabs.addTab(self.proposal_scroll, '')
        self.audit = QPlainTextEdit()
        self.audit.setReadOnly(True)
        self.audit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.tabs.addTab(self.audit, '')
        self.supplier_scroll = QScrollArea()
        self.supplier_scroll.setWidgetResizable(True)
        self.supplier_body = QWidget()
        self.supplier_layout = QVBoxLayout(self.supplier_body)
        self.supplier_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.supplier_scroll.setWidget(self.supplier_body)
        self.tabs.addTab(self.supplier_scroll, '')
        self.refresh_audit()
        layout.addWidget(self.tabs, 1)
        self.question = QLineEdit()
        self.question.setMaxLength(4000)
        self.question.returnPressed.connect(self.ask)
        layout.addWidget(self.question)
        self._require_evidence = False
        actions = QHBoxLayout()
        self.send = QPushButton()
        self.bind(self.send, 'Ask Copilot')
        self.send.setObjectName('primary')
        self.send.setIcon(icon('ai', ACCENT))
        self.send.clicked.connect(self.ask)
        self.new = QPushButton()
        self.bind(self.new, 'New conversation')
        self.new.clicked.connect(self.new_conversation)
        actions.addWidget(self.send)
        actions.addWidget(self.new)
        self.status = QLabel()
        self.status.setWordWrap(True)
        actions.addWidget(self.status, 1)
        layout.addLayout(actions)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(50)
        self.provider.setCurrentIndex(3)
        self.model.setText('gemma4:31b-cloud')
        self.provider_changed()
        self.retranslate()
        self.configure.setChecked(False)

    def bind(self, widget, text):
        self.bindings.append((widget, text))
        widget.setText(self.owner.t(text))

    def retranslate(self):
        for widget, text in self.bindings:
            widget.setText(self.owner.t(text))
        for index, text in enumerate(('Local Ollama', 'Ollama cloud', 'HTTPS cloud', 'DigiBytes VPS')):
            self.provider.setItemText(index, self.owner.t(text))
        self.tabs.setTabText(0, self.owner.t('Conversation · AI explanation'))
        self.tabs.setTabText(1, self.owner.t('Verified results · source of truth'))
        self.tabs.setTabText(2, self.owner.t('Action proposals'))
        self.tabs.setTabText(3, self.owner.t('AI action audit'))
        self.tabs.setTabText(4, self.owner.t('Supplier previews'))
        self.question.setPlaceholderText(self.owner.t('Ask about your business or anything else…'))
        self.question.setAccessibleName(self.owner.t('Ask about your business or anything else…'))
        self.setLayoutDirection(self.owner.layoutDirection())
        if (self.cards or self.sale_cards or self.expense_cards or self.product_cards) and self.session is not None:
            identities = tuple(self.cards)
            sale_identities = tuple(self.sale_cards)
            expense_identities = tuple(self.expense_cards)
            product_identities = tuple(self.product_cards)
            selected_tab = self.tabs.currentIndex()
            self.clear_cards()
            for identity in identities:
                self.add_proposal(identity)
            for identity in sale_identities:
                self.add_sale_proposal(identity)
            for identity in expense_identities:
                self.add_expense_proposal(identity)
            for identity in product_identities:
                self.add_product_proposal(identity)
            self.tabs.setCurrentIndex(selected_tab)
        if self.session is not None and self.session.copilot.supplier is not None:
            for identity, (text, button) in self.supplier_cards.items():
                text.setText(self.supplier_text(self.session.copilot.supplier.get(identity)))
                button.setText(self.owner.t('Review in supplier workspace'))
        if not self.busy:
            self.status.setText(self.owner.t('Ready · business changes require approval'))

    def provider_changed(self):
        kind = self.provider.currentIndex()
        self.endpoint.setText('https://provider.example/v1/chat/completions' if kind == 2
                              else 'http://127.0.0.1:11434' if kind != 3 else 'Built in · secure VPS')
        self.endpoint.setEnabled(kind != 3)
        self.model.setEnabled(kind != 3)
        self.key_hint.setVisible(kind != 3)
        if hasattr(self, 'model_label'):
            self.model_label.setVisible(kind != 3)
            self.endpoint_label.setVisible(kind != 3)
        self.reset_session()

    def refresh_vps_status(self):
        self.vps_status.setText(self.owner.t('Checking VPS pairing…'))
        self.vps_check.setEnabled(True)
        self.vps_disconnect.setEnabled(True)
        self._run_vps_task('status', self.vps.status)

    def _run_vps_task(self, kind, action):
        results = self.results
        def work():
            try:
                results.put(('vps_' + kind, action()))
            except CopilotError as exc:
                results.put(('vps_error', (kind, exc.code, str(exc))))
            except Exception:
                logging.getLogger(__name__).exception('DigiBytes VPS operation failed')
                results.put(('vps_error', (kind, 'vps_failed',
                    'DigiBytes VPS operation failed. Check your connection and try again.')))
        threading.Thread(target=work, name='digibytes-vps', daemon=True).start()

    def start_vps_pairing(self):
        self.vps_pair.setEnabled(False)
        self.vps_status.setText(self.owner.t('Starting secure device pairing…'))
        self._run_vps_task('pair', self.vps.start_pairing)

    def check_vps_pairing(self):
        self.vps_check.setEnabled(False)
        self._run_vps_task('status', self.vps.status)

    def disconnect_vps(self):
        prompt = QMessageBox(self)
        prompt.setWindowTitle(self.owner.t('Disconnect VPS?'))
        prompt.setText(self.owner.t('This revokes this device token. Pair this computer again to reconnect.'))
        prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if prompt.exec() != QMessageBox.StandardButton.Yes:
            return
        self.vps_disconnect.setEnabled(False)
        def disconnect():
            self.vps.disconnect()
            return {'status': 'disconnected'}
        self._run_vps_task('disconnect', disconnect)

    def reset_session(self, *args):
        if self.busy:
            return
        self.session = None
        self._require_evidence = False
        self.last_question = ''
        self.chat.clear()
        self.evidence.clear()
        self.clear_cards()
        self.clear_sale_cards()
        self.supplier_cards.clear()
        self.margin_cards.clear()
        while self.supplier_layout.count():
            widget = self.supplier_layout.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        self.refresh_audit()
        self.status.setText(self.owner.t('Ready · business changes require approval'))

    def clear_cards(self):
        self.cards.clear()
        self.sale_cards.clear()
        self.expense_cards.clear()
        self.product_cards.clear()
        self.remote_cards.clear()
        while self.proposal_layout.count():
            widget = self.proposal_layout.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()

    def clear_sale_cards(self):
        self.sale_cards.clear()

    def config_changed(self, *args):
        if not self.busy:
            self.reset_session()

    def new_conversation(self):
        self.config_changed()

    def suggest(self, question):
        if not self.busy:
            self.question.setText(self.owner.t(question).format(currency=self.owner.currency))
            self._require_evidence = True
            self.question.setFocus()

    @staticmethod
    def make_provider(kind, model, endpoint, consent):
        if kind != 2:
            return OllamaProvider(model, endpoint, allow_cloud=consent and kind == 1)
        vault = CloudKeyStore(endpoint)
        return CloudProvider(model, endpoint, key=vault.get)

    def ask(self):
        if self.busy or self.closed:
            return
        if self.owner.restoring_data:
            self.status.setText(self.owner.t('Finish importing data before asking Copilot.'))
            return
        question = self.question.text().strip()
        if not question:
            self.question.setFocus()
            return
        kind, model, endpoint = self.provider.currentIndex(), self.model.text().strip(), self.endpoint.text().strip()
        if kind == 3:
            if self.owner.store.setting('ai_vps_cloud_consent', 'false') != 'true':
                prompt = QMessageBox(self)
                prompt.setWindowTitle(self.owner.t('Use DigiBytes VPS Copilot?'))
                prompt.setText(self.owner.t('Your question and the minimum business information needed will be sent over HTTPS to your DigiBytes VPS. Answers and approved actions use the VPS ledger, not this computer’s ledger. The VPS may send required context to its configured Ollama model. Continue?'))
                prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
                prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
                if prompt.exec() != QMessageBox.StandardButton.Yes:
                    return
                self.owner.store.set_setting('ai_vps_cloud_consent', 'true')
            self._ask_vps(question)
            return
        # User-authorized desktop defaults. Engine/CLI permission defaults stay strict.
        consent = kind != 0
        allow_balances = allow_drafts = allow_supplier = True
        share_balances = share_drafts = share_supplier = consent
        if not model:
            self.status.setText(self.owner.t('Enter a model name first.'))
            return
        if kind == 0 and is_ollama_cloud_model(model):
            self.status.setText(self.owner.t('This model runs in the cloud. Select Ollama cloud, then ask again.'))
            self.provider.setFocus()
            return
        # Capture immutable values on the UI thread. Open an independent read-only
        # connection in the worker, never the GUI Store's SQLite connection.
        path, session, factory, results = str(self.owner.store.path), self.session, self.provider_factory, self.results
        require_evidence = self._require_evidence
        self._require_evidence = False
        application_context = getattr(self.owner, 'ai_context_page', 'AI')
        self.last_question = question
        self.chat.appendUserMessage(question, self.owner.t('You'))
        self._stream_seen = False
        self.question.clear()
        self.evidence.clear()
        self.busy = True
        self.configure.setChecked(False)
        self.settings.setEnabled(False)
        self.send.setEnabled(False)
        self.new.setEnabled(False)
        self.question.setEnabled(False)
        self.progress.show()
        self.status.setText(self.owner.t('Cloud request in progress…' if kind else 'Local request in progress…'))

        def work():
            current = session
            try:
                if current is None:
                    policy = Policy(mode=ProviderMode.CLOUD_ONLY if kind else ProviderMode.LOCAL_ONLY,
                                    cloud_sharing_enabled=consent, allow_balances=allow_balances, allow_drafts=allow_drafts,
                                    allow_labels=True, allow_supplier=allow_supplier)
                    supplier_tools = None
                    if allow_supplier:
                        try:
                            supplier_tools = SupplierTools(QuickDigiClient(), SupplierCredentials(),
                                journal=SupplierJournal(Path(path).parent / 'quickdigi.sqlite3'))
                        except Exception:
                            logging.getLogger(__name__).exception('Optional Copilot supplier tools could not initialize')
                    current = Conversation(Copilot(path, policy=policy, supplier=supplier_tools,
                                                   prospect_search=ProspectSearch()), (factory(kind, model, endpoint, consent),),
                                           consent=CloudConsent(consent, balances=share_balances, drafts=share_drafts,
                                                               supplier=share_supplier, labels=share_drafts),
                                           on_event=lambda event: results.put(('event', event)))
                answer = asyncio.run(current.ask(question, require_evidence=require_evidence,
                                                 application_context=application_context))
                results.put(('answer', (current, answer)))
            except CopilotError as exc:
                results.put(('error', (exc.code, str(exc), current)))
            except Exception as exc:
                logging.getLogger(__name__).exception('Copilot worker failed before returning a safe application error')
                error_type = type(exc).__name__
                results.put(('error', ('copilot_setup_failed',
                    'Copilot setup failed (' + error_type + '). Check the application log and retry your question.', current)))
        threading.Thread(target=work, name='digibytes-copilot', daemon=True).start()

    def _ask_vps(self, question):
        self.last_question = question
        self.chat.appendUserMessage(question, self.owner.t('You'))
        self.question.clear()
        self.evidence.clear()
        self.busy = True
        self.settings.setEnabled(False)
        for widget in (self.send, self.new, self.question, self.vps_pair, self.vps_check, self.vps_disconnect):
            widget.setEnabled(False)
        self.progress.show()
        self.status.setText(self.owner.t('DigiBytes VPS request in progress…'))
        context = getattr(self.owner, 'ai_context_page', 'Desktop app')
        results = self.results
        client = self.vps
        def work():
            try:
                current = client.status()
                if current.get('status') != 'active':
                    if current.get('status') == 'pending':
                        raise CopilotError('pairing_pending', 'Approve this computer in Telegram, then check pairing.')
                    raise CopilotError('vps_not_paired', 'Connect and pair this computer before asking the AI.')
                answer = client.ask(question, context)
                results.put(('vps_answer', answer))
            except CopilotError as exc:
                results.put(('error', (exc.code, str(exc))))
            except Exception:
                logging.getLogger(__name__).exception('DigiBytes VPS AI request failed')
                results.put(('error', ('vps_failed', 'DigiBytes VPS request failed. Check the connection and try again.')))
        threading.Thread(target=work, name='digibytes-vps-ask', daemon=True).start()

    def add_remote_proposal(self, result):
        tool = result.get('tool', '')
        data = result.get('data', {})
        identity = data.get('proposal_id')
        kinds = {
            'prepare_price_change': 'price', 'prepare_sale': 'sale',
            'prepare_expense': 'expense', 'prepare_product_create': 'product',
            'prepare_product_update': 'product', 'prepare_product_delete': 'product',
        }
        if tool not in kinds or not isinstance(identity, str) or identity in self.remote_cards:
            return
        preview = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
        frame = QFrame()
        frame.setObjectName('card')
        card_layout = QVBoxLayout(frame)
        title = QLabel(self.owner.t('Pending VPS action') + ' · ' + self.owner.t(tool))
        card_layout.addWidget(title)
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setPlainText(preview)
        details.setMinimumHeight(180)
        details.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        card_layout.addWidget(details)
        status = QLabel(self.owner.t('Pending review'))
        card_layout.addWidget(status)
        actions = QHBoxLayout()
        approve = QPushButton(self.owner.t('Review and approve'))
        reject = QPushButton(self.owner.t('Reject proposal'))
        approve.clicked.connect(lambda: self.decide_remote_proposal(result, True))
        reject.clicked.connect(lambda: self.decide_remote_proposal(result, False))
        actions.addWidget(approve)
        actions.addWidget(reject)
        card_layout.addLayout(actions)
        self.remote_cards[identity] = (status, approve, reject, preview)
        self.proposal_layout.addWidget(frame)
        self.tabs.setCurrentIndex(2)

    def decide_remote_proposal(self, result, approve):
        data = result.get('data', {})
        identity = data.get('proposal_id')
        card = self.remote_cards.get(identity)
        if self.busy or self.owner.restoring_data or card is None:
            return
        status, yes, no, preview = card
        if approve:
            prompt = QMessageBox(self)
            tool = result.get('tool')
            title = 'Confirm customer payment and record sale?' if tool == 'prepare_sale' else 'Apply this exact VPS action?'
            prompt.setWindowTitle(self.owner.t(title))
            prompt.setText(self.owner.t('This action changes the DigiBytes VPS ledger, not the local computer ledger. Review the complete proposal below.'))
            prompt.setDetailedText(preview)
            prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            yes_text = 'Payment received — record sale' if tool == 'prepare_sale' else 'Approve and apply'
            prompt.button(QMessageBox.StandardButton.Yes).setText(self.owner.t(yes_text))
            prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
            if prompt.exec() != QMessageBox.StandardButton.Yes:
                return
        kinds = {
            'prepare_price_change': 'price', 'prepare_sale': 'sale',
            'prepare_expense': 'expense', 'prepare_product_create': 'product',
            'prepare_product_update': 'product', 'prepare_product_delete': 'product',
        }
        self.busy = True
        yes.setEnabled(False)
        no.setEnabled(False)
        self.progress.show()
        self.status.setText(self.owner.t('Sending exact decision to DigiBytes VPS…'))
        decision = {
            'decision_type': kinds[result.get('tool')],
            'proposal_id': identity,
            'operation_fingerprint': data.get('operation_fingerprint'),
            'approve': approve,
        }
        results = self.results
        def work():
            try:
                outcome = self.vps.decide(decision)
                results.put(('vps_decision', (identity, outcome)))
            except CopilotError as exc:
                results.put(('vps_decision_error', (identity, str(exc))))
            except Exception:
                logging.getLogger(__name__).exception('DigiBytes VPS decision failed')
                results.put(('vps_decision_error', (identity, 'The VPS action failed. Check its status before retrying.')))
        threading.Thread(target=work, name='digibytes-vps-decision', daemon=True).start()

    def show_remote_answer(self, answer):
        text = answer.get('explanation', '')
        verified = answer.get('verified_results', [])
        evidence_lines = [self.owner.t('Verified application results from the VPS ledger.') if verified
                          else self.owner.t('No ledger tools were used. This is general guidance, not verified business data.'), '']
        for result in verified:
            evidence_lines.extend([self.owner.t('Source') + ': ' + str(result.get('tool', '')),
                                   self.owner.t('As of') + ': ' + str(result.get('as_of', '')),
                                   json.dumps(result.get('data', {}), ensure_ascii=False, indent=2), ''])
            self.add_remote_proposal(result)
        self.evidence.setPlainText('\n'.join(evidence_lines))
        locality = self.owner.t('Cloud') if answer.get('cloud_used') else self.owner.t('Local')
        self.busy = True
        self.chat.appendAssistantLabel(self.owner.t('AI explanation · verify figures below' if verified
                                                    else 'General answer · not verified against your store'))
        def done():
            if self.closed:
                return
            self.busy = False
            self.settings.setEnabled(True)
            for widget in (self.send, self.new, self.question, self.vps_pair, self.vps_check, self.vps_disconnect):
                widget.setEnabled(True)
            self.progress.hide()
            self.status.setText(locality + ' · ' + self.owner.t('VPS answer ready.'))
        self.chat.animateMarkdown(str(text), done)

    def poll(self):
        if self.closed:
            return
        stream_buffer = []

        def flush_stream():
            if stream_buffer:
                self.chat.appendStreamText(''.join(stream_buffer), self.owner.t('AI is writing…'))
                stream_buffer.clear()

        while not self.results.empty():
            kind, value = self.results.get_nowait()
            if kind == 'vps_pair':
                self.vps_pair.setEnabled(True)
                self.vps_check.setEnabled(True)
                self.vps_disconnect.setEnabled(True)
                self.vps_status.setText(self.owner.t('Pairing is waiting for Telegram approval.'))
                code = value.get('pairing_code', '')
                prompt = QMessageBox(self)
                prompt.setWindowTitle(self.owner.t('Approve this computer in Telegram'))
                prompt.setText(self.owner.t('Send this command to your private DigiBytes Telegram bot:'))
                prompt.setInformativeText('/pairapp ' + str(code))
                prompt.setStandardButtons(QMessageBox.StandardButton.Ok)
                prompt.exec()
                continue
            if kind == 'vps_status':
                status = value.get('status')
                if status == 'active':
                    message = 'DigiBytes VPS Copilot connected. It uses the server ledger.'
                    self.vps_pair.setEnabled(False)
                    self.vps_disconnect.setEnabled(True)
                elif status == 'pending':
                    message = 'Pairing is waiting for Telegram approval.'
                    self.vps_pair.setEnabled(False)
                    self.vps_disconnect.setEnabled(True)
                else:
                    message = 'This computer is not paired with DigiBytes VPS.'
                    self.vps_pair.setEnabled(True)
                    self.vps_disconnect.setEnabled(False)
                self.vps_status.setText(self.owner.t(message))
                self.vps_check.setEnabled(True)
                continue
            if kind == 'vps_disconnect':
                self.vps_pair.setEnabled(True)
                self.vps_check.setEnabled(False)
                self.vps_disconnect.setEnabled(False)
                self.vps_status.setText(self.owner.t('VPS device disconnected.'))
                self.owner.store.set_setting('ai_vps_cloud_consent', 'false')
                self.reset_session()
                continue
            if kind == 'vps_answer':
                self.progress.hide()
                self.show_remote_answer(value)
                continue
            if kind in ('vps_decision', 'vps_decision_error'):
                identity, result = value
                card = self.remote_cards.get(identity)
                if card:
                    card[0].setText(self.owner.t(str(result.get('outcome', 'Action recorded in VPS ledger.'))
                                                     if kind == 'vps_decision' else result))
                    card[1].setEnabled(kind == 'vps_decision_error')
                    card[2].setEnabled(kind == 'vps_decision_error')
                self.busy = False
                self.progress.hide()
                self.settings.setEnabled(True)
                for widget in (self.send, self.new, self.question, self.vps_pair, self.vps_check, self.vps_disconnect):
                    widget.setEnabled(True)
                self.status.setText(self.owner.t('VPS action decision complete.' if kind == 'vps_decision'
                                                 else 'VPS action decision failed.'))
                continue
            if kind == 'vps_error':
                operation, code, message = value
                self.vps_pair.setEnabled(True)
                self.vps_check.setEnabled(True)
                self.vps_status.setText(self.owner.t(message))
                if operation == 'ask':
                    self.busy = False
                    self.settings.setEnabled(True)
                    for widget in (self.send, self.new, self.question, self.vps_pair, self.vps_check, self.vps_disconnect):
                        widget.setEnabled(True)
                    self.progress.hide()
                    self.chat.appendPlainText(self.owner.t(message))
                    if self.last_question:
                        self.question.setText(self.last_question)
                continue
            if kind == 'event':
                if value.kind == 'text_delta':
                    self._stream_seen = True
                    stream_buffer.append(value.text)
                    continue
                if value.kind == 'stream_reset':
                    flush_stream()
                    self.chat.resetStream()
                    self._stream_seen = False
                    continue
                flush_stream()
                location = self.owner.t('Cloud' if value.locality == 'cloud' else 'Local')
                self.status.setText(location + ' · ' + self.owner.t(value.kind))
                continue
            flush_stream()
            if kind == 'error':
                self.chat.resetStream()
                self._stream_seen = False
                self.busy = False
                self.settings.setEnabled(True)
                for widget in (self.send, self.new, self.question, self.vps_pair, self.vps_check, self.vps_disconnect):
                    widget.setEnabled(True)
                self.progress.hide()
                code, message, *session_value = value
                self.session = session_value[0] if session_value else None
                if self.last_question:
                    self.question.setText(self.last_question)
                if code in ('cloud_consent_required', 'cloud_model_detected'):
                    message = ('This model runs in the cloud. Select Ollama cloud, then ask again.'
                               if self.provider.currentIndex() == 0 else
                               'Start a new conversation to use the configured cloud provider.')
                if code in ('cloud_consent_required', 'cloud_model_detected') and self.provider.currentIndex() == 0:
                    self.question.setText(self.last_question)
                self.status.setText(self.owner.t('Request failed') + ' · ' + code)
                self.chat.appendPlainText(self.owner.t(message))
            else:
                self.session, answer = value
                answer_label = self.owner.t('AI explanation · verify figures below' if answer.verified_results
                                            else 'General answer · not verified against your store')
                self.evidence.setPlainText(self.render_evidence(answer))
                for result in answer.verified_results:
                    if result.name == 'prepare_price_change':
                        self.add_proposal(result.data['proposal_id'])
                    elif result.name == 'prepare_sale':
                        self.add_sale_proposal(result.data['proposal_id'])
                    elif result.name == 'prepare_expense':
                        self.add_expense_proposal(result.data['proposal_id'])
                    elif result.name in ('prepare_product_create', 'prepare_product_update', 'prepare_product_delete'):
                        self.add_product_proposal(result.data['proposal_id'])
                    elif result.name == 'prepare_supplier_purchase':
                        self.add_supplier_preview(result.data['proposal_id'])
                    elif result.name == 'prepare_supplier_margin_change':
                        self.add_supplier_margin_proposal(result.data['proposal_id'])
                locality = self.owner.t('Cloud' if answer.provider.locality.value == 'cloud' else 'Local')

                def finish_writing():
                    if self.closed:
                        return
                    self.busy = False
                    self.settings.setEnabled(True)
                    for widget in (self.send, self.new, self.question):
                        widget.setEnabled(True)
                    self.progress.hide()
                    self.status.setText(locality + ' · ' + self.owner.t('Answer ready · verified results available' if answer.verified_results
                                                                        else 'General answer ready · no verified business data'))
                    self.question.setFocus()

                self.busy = True
                self.settings.setEnabled(False)
                for widget in (self.send, self.new, self.question):
                    widget.setEnabled(False)
                if self._stream_seen:
                    self.chat.finishStream(answer.text, answer_label)
                    self._stream_seen = False
                    finish_writing()
                else:
                    self.status.setText(self.owner.t('AI is writing…'))
                    self.chat.appendAssistantLabel(answer_label)
                    self.chat.animateMarkdown(answer.text, finish_writing)
                continue
            self.question.setFocus()

    def refresh_audit(self):
        if hasattr(self, 'audit'):
            self.audit.setPlainText(json.dumps(price_audit(self.owner.store), ensure_ascii=False, indent=2))

    def supplier_text(self, preview):
        values = [(self.owner.t('Quantity'), str(preview.quantity)),
                  (self.owner.t('Supplier unit cost'), self.money_text(preview.unit_cost_minor, 'USDT')),
                  (self.owner.t('Total supplier cost'), self.money_text(preview.total_cost_minor, 'USDT')),
                  (self.owner.t('Proposed retail price per unit'), self.money_text(preview.retail_price_minor, 'USD')),
                  (self.owner.t('Expected gross margin before fees'), self.money_text(preview.expected_margin_minor, 'USD')),
                  (self.owner.t('Expires (UTC)'), preview.expires_at)]
        return '\n'.join([preview.name] + [title + ': ' + value for title, value in values]
                         + [self.owner.t('USDT/USD is a 1:1 tracking estimate. This preview reserves no stock and places no order.')])

    def add_supplier_preview(self, identity):
        if self.session is None or identity in self.supplier_cards:
            return
        preview = self.session.copilot.supplier.get(identity)
        frame = QFrame()
        frame.setObjectName('card')
        layout = QVBoxLayout(frame)
        text = QLabel(self.supplier_text(preview))
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)
        button = QPushButton(self.owner.t('Review in supplier workspace'))
        button.clicked.connect(lambda: self.review_supplier_preview(identity))
        layout.addWidget(button)
        self.supplier_cards[identity] = (text, button)
        self.supplier_layout.addWidget(frame)
        self.tabs.setCurrentIndex(4)

    def review_supplier_preview(self, identity):
        if self.busy or self.closed or self.owner.restoring_data or self.session is None:
            return
        if identity not in self.supplier_cards or not self.supplier_cards[identity][1].isEnabled():
            return
        tools = self.session.copilot.supplier
        preview = tools.get(identity)
        workspace = self.owner.supplier_dialog()
        self.supplier_cards[identity][1].setEnabled(False)

        def review(item):
            try:
                # Re-read the exact supplier offer; the established purchase
                # workflow requires its own authorization and final fresh quote.
                tools.validate_fresh(identity, item)
                workspace.purchase_form(item, quantity=preview.quantity, margin_minor=preview.margin_per_unit_minor)
            except CopilotError as exc:
                workspace.show_error(exc)
        workspace.work(lambda: workspace.trading.fresh(preview.supplier_product_id), review)

    @staticmethod
    def money_text(value, currency):
        return ('-' if value < 0 else '') + f'{abs(value) // 100}.{abs(value) % 100:02d} {currency}'

    def proposal_text(self, record):
        try:
            name = self.owner.store.product(record.product_id)['name']
        except ValueError:
            name = self.owner.t('Product unavailable') + ': ' + str(record.product_id)
        values = ((self.owner.t('Unit cost'), record.current_cost_minor),
                  (self.owner.t('Current price'), record.current_price_minor),
                  (self.owner.t('Proposed price'), record.proposed_price_minor),
                  (self.owner.t('Current gross margin'), record.current_price_minor - record.current_cost_minor),
                  (self.owner.t('Proposed gross margin'), record.proposed_price_minor - record.current_cost_minor))
        return '\n'.join([name] + [title + ': ' + self.money_text(amount, record.currency) for title, amount in values]
                         + [self.owner.t('Gross margin = selling price − recorded unit cost; excludes fees.'),
                            self.owner.t('Expires (UTC)') + ': ' + record.expires_at])

    def add_proposal(self, identity):
        if identity in self.cards or self.session is None:
            return
        record = self.session.copilot.proposals.validate(identity)
        frame = QFrame()
        frame.setObjectName('card')
        layout = QVBoxLayout(frame)
        text = QLabel(self.proposal_text(record))
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)
        status = QLabel(self.owner.t(record.status))
        layout.addWidget(status)
        actions = QHBoxLayout()
        approve = QPushButton(self.owner.t('Approve price change'))
        reject = QPushButton(self.owner.t('Reject proposal'))
        approve.clicked.connect(lambda: self.decide_proposal(identity, True))
        reject.clicked.connect(lambda: self.decide_proposal(identity, False))
        actions.addWidget(approve)
        actions.addWidget(reject)
        layout.addLayout(actions)
        self.cards[identity] = (status, approve, reject)
        approve.setEnabled(record.status == 'pending_review')
        reject.setEnabled(record.status == 'pending_review')
        self.proposal_layout.addWidget(frame)
        self.tabs.setCurrentIndex(2)

    def decide_proposal(self, identity, approve):
        if self.busy or self.closed or self.owner.restoring_data or self.session is None:
            return
        if identity not in self.cards:
            return
        status, yes, no = self.cards[identity]
        try:
            book = self.session.copilot.proposals
            record = book.validate(identity)
            if record.status != 'pending_review':
                raise CopilotError('proposal_closed', 'This proposal is stale, expired, or already closed. Request a new preview.')
            if approve:
                prompt = QMessageBox(self)
                prompt.setWindowTitle(self.owner.t('Apply this exact price change?'))
                prompt.setTextFormat(Qt.TextFormat.PlainText)
                prompt.setText(self.proposal_text(record))
                prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
                prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
                if prompt.exec() != QMessageBox.StandardButton.Yes:
                    return
            result = decide_price(self.owner.store, book, identity, record.operation_fingerprint, approve=approve)
            status.setText(self.owner.t(result['outcome']))
        except (CopilotError, ValueError) as exc:
            status.setText(self.owner.t(str(exc)))
        except Exception:
            status.setText(self.owner.t('Price decision failed. Check the audit before trying again.'))
        yes.setEnabled(False)
        no.setEnabled(False)
        self.refresh_audit()

    def sale_proposal_text(self, record):
        try:
            account = next(item for item in self.owner.store.accounts() if item['id'] == record.account_id)
            account_name = account['name']
        except (StopIteration, KeyError):
            account_name = self.owner.t('Account') + ' #' + str(record.account_id)
        return '\n'.join((record.product_name,
            self.owner.t('Receiving account') + ': ' + account_name,
            self.owner.t('Account ID') + ': #' + str(record.account_id),
            self.owner.t('Quantity') + ': ' + str(record.quantity),
            self.owner.t('Stock before sale') + ': ' + str(record.stock_at_preview),
            self.owner.t('Unit price') + ': ' + self.money_text(record.unit_price_minor, record.currency),
            self.owner.t('Sale total') + ': ' + self.money_text(record.total_minor, record.currency),
            self.owner.t('Fee') + ': ' + self.money_text(record.fee_minor, record.currency),
            self.owner.t('Recorded cost') + ': ' + self.money_text(record.cogs_minor, record.currency),
            self.owner.t('Recorded margin after fee') + ': ' + self.money_text(record.recorded_margin_minor, record.currency),
            self.owner.t('Account balance after sale') + ': ' + self.money_text(record.projected_account_balance_minor, record.currency),
            *( [self.owner.t('Sale note') + ': ' + record.note] if record.note else [] ),
            self.owner.t('Expires (UTC)') + ': ' + record.expires_at,
            self.owner.t('Confirm that the customer payment was received. Approval records the sale, reduces stock and adds proceeds to the selected DigiBytes account.')))

    def add_sale_proposal(self, identity):
        if identity in self.sale_cards or self.session is None:
            return
        record = self.session.copilot.proposals.validate_sale(identity)
        frame = QFrame()
        frame.setObjectName('card')
        layout = QVBoxLayout(frame)
        text = QLabel(self.sale_proposal_text(record))
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)
        status = QLabel(self.owner.t(record.status))
        layout.addWidget(status)
        actions = QHBoxLayout()
        approve = QPushButton(self.owner.t('Confirm payment and record sale'))
        reject = QPushButton(self.owner.t('Reject proposal'))
        approve.clicked.connect(lambda: self.decide_sale_proposal(identity, True))
        reject.clicked.connect(lambda: self.decide_sale_proposal(identity, False))
        actions.addWidget(approve)
        actions.addWidget(reject)
        layout.addLayout(actions)
        self.sale_cards[identity] = (status, approve, reject)
        approve.setEnabled(record.status == 'pending_review')
        reject.setEnabled(record.status == 'pending_review')
        self.proposal_layout.addWidget(frame)
        self.tabs.setCurrentIndex(2)

    def decide_sale_proposal(self, identity, approve):
        if self.busy or self.closed or self.owner.restoring_data or self.session is None:
            return
        if identity not in self.sale_cards:
            return
        status, yes, no = self.sale_cards[identity]
        try:
            book = self.session.copilot.proposals
            record = book.validate_sale(identity)
            if record.status != 'pending_review':
                raise CopilotError('proposal_closed', 'This sale proposal is stale, expired, or already closed. Request a new preview.')
            if approve:
                prompt = QMessageBox(self)
                prompt.setWindowTitle(self.owner.t('Confirm customer payment and record sale?'))
                prompt.setTextFormat(Qt.TextFormat.PlainText)
                prompt.setText(self.sale_proposal_text(record))
                prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
                prompt.button(QMessageBox.StandardButton.Yes).setText(self.owner.t('Payment received — record sale'))
                prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
                if prompt.exec() != QMessageBox.StandardButton.Yes:
                    return
            result = decide_sale(self.owner.store, book, identity, record.operation_fingerprint, approve=approve)
            status.setText(self.owner.t(result['outcome']))
            self.refresh_audit()
        except (CopilotError, ValueError) as exc:
            status.setText(self.owner.t(str(exc)))
        except Exception:
            status.setText(self.owner.t('Sale decision failed. Check the audit before trying again.'))
        yes.setEnabled(False)
        no.setEnabled(False)

    def expense_proposal_text(self, record):
        try:
            account = next(item for item in self.owner.store.accounts() if item['id'] == record.account_id)
            account_name = account['name']
        except (StopIteration, KeyError):
            account_name = self.owner.t('Account') + ' #' + str(record.account_id)
        return '\n'.join((
            self.owner.t('Expense') + ': ' + record.description,
            self.owner.t('Account') + ': ' + account_name,
            self.owner.t('Account ID') + ': #' + str(record.account_id),
            self.owner.t('Amount') + ': ' + self.money_text(record.amount_minor, record.currency),
            self.owner.t('Account balance before recording') + ': ' + self.money_text(record.account_balance_minor, record.currency),
            self.owner.t('Account balance after recording') + ': ' + self.money_text(record.projected_account_balance_minor, record.currency),
            self.owner.t('Expires (UTC)') + ': ' + record.expires_at,
            self.owner.t('Approval records this expense in DigiBytes and reduces its tracked account balance. It does not send money.'),
        ))

    def add_expense_proposal(self, identity):
        if identity in self.expense_cards or self.session is None:
            return
        record = self.session.copilot.proposals.validate_expense(identity)
        frame = QFrame()
        frame.setObjectName('card')
        layout = QVBoxLayout(frame)
        text = QLabel(self.expense_proposal_text(record))
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)
        status = QLabel(self.owner.t(record.status))
        layout.addWidget(status)
        actions = QHBoxLayout()
        approve = QPushButton(self.owner.t('Confirm and record expense'))
        reject = QPushButton(self.owner.t('Reject proposal'))
        approve.clicked.connect(lambda: self.decide_expense_proposal(identity, True))
        reject.clicked.connect(lambda: self.decide_expense_proposal(identity, False))
        actions.addWidget(approve)
        actions.addWidget(reject)
        layout.addLayout(actions)
        self.expense_cards[identity] = (status, approve, reject)
        approve.setEnabled(record.status == 'pending_review')
        reject.setEnabled(record.status == 'pending_review')
        self.proposal_layout.addWidget(frame)
        self.tabs.setCurrentIndex(2)

    def decide_expense_proposal(self, identity, approve):
        if self.busy or self.closed or self.owner.restoring_data or self.session is None:
            return
        card = self.expense_cards.get(identity)
        if card is None:
            return
        status, yes, no = card
        try:
            book = self.session.copilot.proposals
            record = book.validate_expense(identity)
            if record.status != 'pending_review':
                raise CopilotError('proposal_closed', 'This expense proposal is stale, expired, or already closed. Request a fresh preview.')
            if approve:
                prompt = QMessageBox(self)
                prompt.setWindowTitle(self.owner.t('Record this expense in DigiBytes?'))
                prompt.setTextFormat(Qt.TextFormat.PlainText)
                prompt.setText(self.expense_proposal_text(record))
                prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
                prompt.button(QMessageBox.StandardButton.Yes).setText(self.owner.t('Confirm and record expense'))
                prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
                if prompt.exec() != QMessageBox.StandardButton.Yes:
                    return
            result = decide_expense(self.owner.store, book, identity, record.operation_fingerprint, approve=approve)
            status.setText(self.owner.t(result['outcome']))
        except (CopilotError, ValueError) as exc:
            status.setText(self.owner.t(str(exc)))
        except Exception:
            status.setText(self.owner.t('Expense decision failed. Check the audit before trying again.'))
        yes.setEnabled(False)
        no.setEnabled(False)
        self.refresh_audit()

    def product_proposal_text(self, record):
        lines = [self.owner.t('Product action') + ': ' + self.owner.t(record.action.title())]
        if record.product_id is not None:
            try:
                current = dict(self.owner.store.product(record.product_id))
            except (ValueError, KeyError):
                current = None
            lines.append(self.owner.t('Product ID') + ': #' + str(record.product_id))
        else:
            current = None
        values = (
            ('Product name', 'name'), ('Category', 'category'), ('Currency', 'currency'),
            ('Unit sale price', 'price'), ('Unit cost', 'cost'), ('Stock', 'stock'),
            ('Product information', 'information'), ('How to purchase', 'purchase_instructions'))
        if record.action == 'update' and current is not None:
            for label, key in values:
                old = current.get(key, '')
                new = getattr(record, {'price': 'price_minor', 'cost': 'cost_minor'}.get(key, key))
                if key in ('price', 'cost'):
                    old = self.money_text(old, record.currency)
                    new = self.money_text(new, record.currency)
                if old != new:
                    lines.append(self.owner.t(label) + ': ' + str(old) + ' → ' + str(new))
        else:
            for label, key in values:
                value = getattr(record, {'price': 'price_minor', 'cost': 'cost_minor'}.get(key, key))
                if key in ('price', 'cost'):
                    value = self.money_text(value, record.currency)
                lines.append(self.owner.t(label) + ': ' + str(value))
        if record.action == 'delete' and current is not None:
            lines.append(self.owner.t('This permanently removes the product and remaining stock. Transaction history blocks removal.'))
        lines.extend((self.owner.t('Expires (UTC)') + ': ' + record.expires_at,
                      self.owner.t('This change is only applied after you approve it in DigiBytes.')))
        return '\n'.join(lines)

    def add_product_proposal(self, identity):
        if identity in self.product_cards or self.session is None:
            return
        record = self.session.copilot.proposals.validate_product_proposal(identity)
        frame = QFrame()
        frame.setObjectName('card')
        layout = QVBoxLayout(frame)
        text = QLabel(self.product_proposal_text(record))
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)
        status = QLabel(self.owner.t(record.status))
        layout.addWidget(status)
        actions = QHBoxLayout()
        action_label = {'create': 'Approve product creation', 'update': 'Approve product changes',
                        'delete': 'Permanently remove product'}[record.action]
        approve = QPushButton(self.owner.t(action_label))
        reject = QPushButton(self.owner.t('Reject proposal'))
        approve.clicked.connect(lambda: self.decide_product_proposal(identity, True))
        reject.clicked.connect(lambda: self.decide_product_proposal(identity, False))
        actions.addWidget(approve)
        actions.addWidget(reject)
        layout.addLayout(actions)
        self.product_cards[identity] = (status, approve, reject)
        approve.setEnabled(record.status == 'pending_review')
        reject.setEnabled(record.status == 'pending_review')
        self.proposal_layout.addWidget(frame)
        self.tabs.setCurrentIndex(2)

    def decide_product_proposal(self, identity, approve):
        if self.busy or self.closed or self.owner.restoring_data or self.session is None:
            return
        card = self.product_cards.get(identity)
        if card is None:
            return
        status, yes, no = card
        try:
            book = self.session.copilot.proposals
            record = book.validate_product_proposal(identity)
            if record.status != 'pending_review':
                raise CopilotError('proposal_closed', 'This product proposal is stale, expired, or already closed. Prepare a fresh preview.')
            if approve:
                prompt = QMessageBox(self)
                prompt.setWindowTitle(self.owner.t('Apply this product change?'))
                prompt.setTextFormat(Qt.TextFormat.PlainText)
                prompt.setText(self.product_proposal_text(record))
                prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
                prompt.button(QMessageBox.StandardButton.Yes).setText(self.owner.t(
                    {'create': 'Create product', 'update': 'Apply product changes',
                     'delete': 'Permanently remove product'}[record.action]))
                prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
                if prompt.exec() != QMessageBox.StandardButton.Yes:
                    return
            result = decide_product(self.owner.store, book, identity, record.operation_fingerprint, approve=approve)
            status.setText(self.owner.t(result['outcome']))
            if approve:
                self.owner.show_page('Inventory')
        except (CopilotError, ValueError) as exc:
            status.setText(self.owner.t(str(exc)))
        except Exception:
            status.setText(self.owner.t('Product decision failed. Check the audit before trying again.'))
        yes.setEnabled(False)
        no.setEnabled(False)
        self.refresh_audit()

    def margin_proposal_text(self, record):
        current_label = 'Current saved margin' if record.current_margin_saved else 'Current automatic margin'
        return '\n'.join((record.name,
            self.owner.t(current_label) + ': ' + self.money_text(record.current_margin_minor, 'USD'),
            self.owner.t('Proposed saved margin') + ': ' + self.money_text(record.proposed_margin_minor, 'USD'),
            self.owner.t('Applies to future supplier orders only; existing orders and recorded profit are unchanged.'),
            self.owner.t('Expires (UTC)') + ': ' + record.expires_at))

    def add_supplier_margin_proposal(self, identity):
        if self.session is None or identity in self.margin_cards:
            return
        try:
            record = self.session.copilot.supplier.get_margin_proposal(identity)
        except CopilotError:
            return
        frame = QFrame()
        frame.setObjectName('card')
        layout = QVBoxLayout(frame)
        text = QLabel(self.margin_proposal_text(record))
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)
        status = QLabel(self.owner.t('Pending review'))
        layout.addWidget(status)
        actions = QHBoxLayout()
        approve = QPushButton(self.owner.t('Approve margin change'))
        reject = QPushButton(self.owner.t('Reject proposal'))
        approve.clicked.connect(lambda: self.decide_supplier_margin(identity, True))
        reject.clicked.connect(lambda: self.decide_supplier_margin(identity, False))
        actions.addWidget(approve)
        actions.addWidget(reject)
        layout.addLayout(actions)
        self.margin_cards[identity] = (status, approve, reject)
        self.proposal_layout.addWidget(frame)
        self.tabs.setCurrentIndex(2)

    def decide_supplier_margin(self, identity, approve):
        if self.busy or self.closed or self.owner.restoring_data or self.session is None:
            return
        card = self.margin_cards.get(identity)
        if card is None:
            return
        status, yes, no = card
        try:
            tools = self.session.copilot.supplier
            record = tools.get_margin_proposal(identity)
            if approve:
                prompt = QMessageBox(self)
                prompt.setWindowTitle(self.owner.t('Apply this supplier margin?'))
                prompt.setTextFormat(Qt.TextFormat.PlainText)
                prompt.setText(self.margin_proposal_text(record))
                prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
                prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
                if prompt.exec() != QMessageBox.StandardButton.Yes:
                    return
            outcome = tools.decide_margin_proposal(identity, approve=approve)
            status.setText(self.owner.t('Margin change saved' if outcome == 'approved' else 'Proposal rejected'))
        except CopilotError as exc:
            status.setText(self.owner.t(str(exc)))
        yes.setEnabled(False)
        no.setEnabled(False)

    def render_evidence(self, answer):
        if not answer.verified_results:
            return self.owner.t('No ledger or supplier tools were used. This is general guidance, not verified business data.')
        lines = [self.owner.t('Verified application results. Dates use UTC; end dates are exclusive.'), '']
        for result in answer.verified_results:
            data = result.data
            lines.extend([self.owner.t('Source') + ': ' + result.name, self.owner.t('As of') + ': ' + result.as_of])
            period = data.get('period', {})
            if period:
                lines.append(self.owner.t('Period (UTC, end exclusive)') + ': '
                             + str(period.get('start_date', '')) + ' → ' + str(period.get('end_date', '')))
            currency = data.get('currency', '')
            if result.name == 'get_account_balances':
                names = {row['id']: row['name'] for row in self.owner.store.accounts()}
                total = data['total_balance_minor']
                lines.append(self.owner.t('Total recorded balance') + f': {total // 100}.{total % 100:02d} {currency}')
                for account in data['accounts']:
                    amount = account['balance_minor']
                    # Names stay in the desktop view; model context contains
                    # account IDs, currencies and balances only.
                    title = names.get(account['account_id'], str(account['account_id']))
                    lines.append(f"{title}: {amount // 100}.{amount % 100:02d} {account['currency']}")
                lines.append(self.owner.t('Recorded balances only; not verified live balances.'))
            for key, value in data.get('metrics', {}).items():
                display = ((('-' if value < 0 else '') + f'{abs(value) // 100}.{abs(value) % 100:02d} {currency}')
                           if key.endswith('_minor') else str(value))
                title = {'revenue_minor': 'Revenue', 'expenses_minor': 'Expenses', 'fees_minor': 'Fees',
                         'cogs_minor': 'Cost of goods sold', 'profit_minor': 'Recorded profit',
                         'spent_minor': 'Total spent', 'units': 'Units'}.get(key, key)
                lines.append(self.owner.t(title) + ': ' + display)
            lines.extend(['', json.dumps(data, ensure_ascii=False, indent=2), ''])
        return '\n'.join(lines)

    def shutdown(self):
        # In-flight HTTP may finish, but no widget or Store is referenced by the
        # worker and no callbacks run after this panel closes.
        self.closed = True
        self.session = None
        self.timer.stop()
