import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

typedef AiTranslate = String Function(String key);

class AiChatScreen extends StatefulWidget {
  const AiChatScreen({
    super.key,
    required this.translate,
    required this.onStoreChanged,
  });

  final AiTranslate translate;
  final Future<void> Function() onStoreChanged;

  @override
  State<AiChatScreen> createState() => _AiChatScreenState();
}

class _AiChatScreenState extends State<AiChatScreen> {
  static const _native = MethodChannel('digibytes/native');
  final _question = TextEditingController();
  final _messages = <Map<String, dynamic>>[];
  bool _busy = false;
  bool _vpsHasToken = false;
  bool _vpsConnected = false;
  bool _vpsConsent = false;
  bool _vpsBusy = false;
  String _vpsPairCode = '';
  String _status = '';

  String t(String value) => widget.translate(value);

  @override
  void initState() {
    super.initState();
    _loadSetup();
  }

  @override
  void dispose() {
    _question.dispose();
    super.dispose();
  }

  Future<void> _loadSetup() async {
    try {
      final vps = Map<String, dynamic>.from(
        await _native.invokeMethod<Map>('vpsConfig') ?? const {},
      );
      if (mounted) {
        setState(() {
          _vpsHasToken = vps['hasToken'] == true;
          _vpsConsent = vps['hasConsent'] == true;
        });
      }
      if (mounted && _vpsHasToken) {
        await _checkVpsPairing();
      }
    } on PlatformException catch (error) {
      if (mounted) {
        setState(() => _status = error.message ?? t('Setup failed.'));
      }
    }
  }

  Future<void> _startVpsPairing() async {
    setState(() => _vpsBusy = true);
    try {
      final raw = await _native.invokeMethod<String>('vpsStartPair');
      final result = Map<String, dynamic>.from(jsonDecode(raw!) as Map);
      if (mounted) {
        setState(() {
          _vpsHasToken = true;
          _vpsConnected = false;
          _vpsPairCode = result['pairing_code']?.toString() ?? '';
          _status = t(
            'Send /pairapp CODE to your private DigiBytes Telegram chat, then check pairing.',
          );
        });
      }
    } on PlatformException catch (error) {
      if (mounted) {
        setState(() => _status = error.message ?? t('VPS pairing failed.'));
      }
    } finally {
      if (mounted) {
        setState(() => _vpsBusy = false);
      }
    }
  }

  Future<void> _checkVpsPairing() async {
    setState(() => _vpsBusy = true);
    try {
      final raw = await _native.invokeMethod<String>('vpsCheckStatus');
      final status = Map<String, dynamic>.from(jsonDecode(raw!) as Map);
      final active = status['status'] == 'active';
      if (mounted) {
        setState(() {
          _vpsHasToken = true;
          _vpsConnected = active;
          _vpsPairCode = active ? '' : _vpsPairCode;
          _status = t(
            active
                ? 'VPS Copilot connected. It uses the server ledger.'
                : 'Pairing is waiting for Telegram approval.',
          );
        });
      }
    } on PlatformException catch (error) {
      if (mounted) {
        setState(
          () => _status = error.message ?? t('VPS pairing check failed.'),
        );
      }
    } finally {
      if (mounted) {
        setState(() => _vpsBusy = false);
      }
    }
  }

  Future<void> _disconnectVps() async {
    setState(() => _vpsBusy = true);
    try {
      await _native.invokeMethod<void>('vpsDisconnect');
      if (mounted) {
        setState(() {
          _vpsHasToken = false;
          _vpsConnected = false;
          _vpsConsent = false;
          _vpsPairCode = '';
          _messages.clear();
          _status = t('VPS device disconnected.');
        });
      }
    } on PlatformException catch (error) {
      if (mounted) {
        setState(() => _status = error.message ?? t('VPS disconnect failed.'));
      }
    } finally {
      if (mounted) {
        setState(() => _vpsBusy = false);
      }
    }
  }

  Future<bool> _confirmVpsSharing() async {
    if (_vpsConsent) {
      return true;
    }
    final accepted = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(t('Use DigiBytes VPS Copilot?')),
        content: Text(
          t(
            'Your question and the minimum business information needed will be sent over HTTPS to your VPS. AI answers and approved actions use the VPS ledger, not the data stored on this phone. The VPS may send required context to its configured Ollama model. Continue?',
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: Text(t('Cancel')),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: Text(t('Continue')),
          ),
        ],
      ),
    );
    if (accepted != true) {
      return false;
    }
    await _native.invokeMethod<void>('vpsSaveConsent', {'consent': true});
    if (mounted) {
      setState(() => _vpsConsent = true);
    }
    return true;
  }

  Future<String> _vpsRequest(String path, Map<String, dynamic> payload) async =>
      (await _native.invokeMethod<String>('vpsRequest', {
        'path': path,
        'body': jsonEncode(payload),
      }))!;

  Future<void> _send() async {
    final question = _question.text.trim();
    if (_busy || question.isEmpty) {
      return;
    }
    if (!_vpsConnected) {
      setState(() {
        _status = t(
          _vpsHasToken
              ? 'Approve this device in Telegram, then check pairing.'
              : 'Connect and pair this device before asking the AI.',
        );
      });
      return;
    }
    if (!await _confirmVpsSharing()) {
      return;
    }
    setState(() {
      _messages.add({'role': 'user', 'text': question});
      _question.clear();
      _busy = true;
      _status = t('AI is thinking…');
    });
    try {
      final raw = await _vpsRequest('/v1/ai/ask', {
        'question': question,
        'application_context': 'Android AI assistant',
      });
      final envelope = jsonDecode(raw!) as Map<String, dynamic>;
      if (envelope['ok'] != true) {
        throw Exception(
          envelope['error']?.toString() ?? t('AI request failed.'),
        );
      }
      final answer = Map<String, dynamic>.from(envelope['data'] as Map);
      final results = (answer['verified_results'] as List? ?? [])
          .map((item) => Map<String, dynamic>.from(item as Map))
          .toList();
      final proposals = results
          .where((item) => _isActionTool(item['tool']?.toString() ?? ''))
          .toList();
      final evidence = results
          .where((item) => !_isActionTool(item['tool']?.toString() ?? ''))
          .toList();
      if (mounted) {
        setState(() {
          _messages.add({
            'role': 'assistant',
            'text': answer['explanation']?.toString() ?? '',
            'source': 'VPS ledger',
            'proposals': proposals,
            'evidence': evidence,
          });
          _status = t('Answer ready.');
        });
      }
    } catch (error) {
      if (mounted) {
        setState(() {
          final details = error.toString().replaceFirst('Exception: ', '');
          _messages.add({'role': 'assistant', 'text': details});
          _status = t('AI request failed.');
        });
      }
    } finally {
      if (mounted) {
        setState(() => _busy = false);
      }
    }
  }

  bool _isActionTool(String tool) => const {
    'prepare_price_change',
    'prepare_sale',
    'prepare_expense',
    'prepare_product_create',
    'prepare_product_update',
    'prepare_product_delete',
  }.contains(tool);

  Map<String, dynamic> _proposal(Map<String, dynamic> result) =>
      Map<String, dynamic>.from(result['data'] as Map? ?? const {});

  String _money(dynamic minor, String currency) {
    final value = minor is num ? minor.toInt() : 0;
    final sign = value < 0 ? '-' : '';
    final absolute = value.abs();
    return '$sign${absolute ~/ 100}.${(absolute % 100).toString().padLeft(2, '0')} $currency';
  }

  String _proposalTitle(String tool) => switch (tool) {
    'prepare_sale' => t('Inventory sale'),
    'prepare_expense' => t('Record expense'),
    'prepare_price_change' => t('Change product price'),
    'prepare_product_create' => t('Create product'),
    'prepare_product_update' => t('Edit product'),
    'prepare_product_delete' => t('Remove product'),
    _ => t('Review action'),
  };

  String _proposalDetails(String tool, Map<String, dynamic> p) {
    final currency = p['currency']?.toString() ?? 'USD';
    final lines = <String>[_proposalTitle(tool)];
    void add(String label, Object? value) {
      if (value != null && '$value'.isNotEmpty) {
        lines.add('${t(label)}: $value');
      }
    }

    if (tool == 'prepare_price_change') {
      add('Product ID', p['product_id']);
      add('Current price', _money(p['current_price_minor'], currency));
      add('Unit cost', _money(p['current_cost_minor'], currency));
      add('Proposed price', _money(p['proposed_price_minor'], currency));
    } else if (tool == 'prepare_sale') {
      add('Product', p['product_name']);
      add('Account ID', p['account_id']);
      add('Quantity', p['quantity']);
      add('Sale total', _money(p['total_minor'], currency));
      add('Fee', _money(p['fee_minor'], currency));
      add(
        'Account balance after sale',
        _money(p['projected_account_balance_minor'], currency),
      );
    } else if (tool == 'prepare_expense') {
      add('Expense', p['description']);
      add('Account ID', p['account_id']);
      add('Amount', _money(p['amount_minor'], currency));
      add(
        'Account balance after recording',
        _money(p['projected_account_balance_minor'], currency),
      );
    } else {
      add('Product ID', p['product_id']);
      add('Product name', p['name']);
      add('Category', p['category']);
      add('Currency', currency);
      add('Unit sale price', _money(p['price_minor'], currency));
      add('Unit cost', _money(p['cost_minor'], currency));
      add('Stock', p['stock']);
      if (p['information']?.toString().isNotEmpty == true) {
        add('Product information', p['information']);
      }
      if (p['purchase_instructions']?.toString().isNotEmpty == true) {
        add('How to purchase', p['purchase_instructions']);
      }
      if (tool == 'prepare_product_delete') {
        add(
          'Warning',
          'Deletion is permanent and blocked if transaction history exists.',
        );
      }
    }
    add('Expires (UTC)', p['expires_at']);
    lines.add(
      t('This is a draft. Approve it below to apply the exact change.'),
    );
    return lines.join('\n');
  }

  String _decisionType(String tool) {
    if (tool == 'prepare_sale') {
      return 'sale';
    }
    if (tool == 'prepare_expense') {
      return 'expense';
    }
    if (tool == 'prepare_price_change') {
      return 'price';
    }
    return 'product';
  }

  Future<void> _decide(Map<String, dynamic> result, bool approve) async {
    final tool = result['tool']?.toString() ?? '';
    final proposal = _proposal(result);
    if (approve) {
      final accepted = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: Text(t('Confirm this exact action?')),
          content: SingleChildScrollView(
            child: Text(_proposalDetails(tool, proposal)),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: Text(t('Cancel')),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: Text(t('Approve and apply')),
            ),
          ],
        ),
      );
      if (accepted != true) {
        return;
      }
    }
    setState(() => _busy = true);
    try {
      final decision = {
        'decision_type': _decisionType(tool),
        'proposal_id': proposal['proposal_id'],
        'operation_fingerprint': proposal['operation_fingerprint'],
        'approve': approve,
      };
      final raw = _vpsConnected
          ? await _vpsRequest('/v1/ai/decide', decision)
          : await _native.invokeMethod<String>(
              'backend',
              jsonEncode({'action': 'ai_decide', 'data': decision}),
            );
      final envelope = jsonDecode(raw!) as Map<String, dynamic>;
      if (envelope['ok'] != true) {
        throw Exception(envelope['error']?.toString() ?? t('Action failed.'));
      }
      final returned = Map<String, dynamic>.from(envelope['data'] as Map);
      if (mounted) {
        setState(() {
          result['decision'] = returned['outcome']?.toString() ?? 'applied';
          _status = t(
            _vpsConnected
                ? 'Action recorded in the VPS ledger; phone data remains separate.'
                : 'Action recorded.',
          );
        });
      }
      if (approve && !_vpsConnected) {
        await widget.onStoreChanged();
      }
    } catch (error) {
      if (mounted) {
        setState(() => result['decision'] = '$error');
      }
    } finally {
      if (mounted) {
        setState(() => _busy = false);
      }
    }
  }

  Widget _proposalCard(Map<String, dynamic> result) {
    final tool = result['tool']?.toString() ?? '';
    final proposal = _proposal(result);
    final decision = result['decision']?.toString();
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SelectableText(_proposalDetails(tool, proposal)),
            if (decision != null) ...[
              const SizedBox(height: 8),
              Text(
                t(decision),
                style: const TextStyle(color: Color(0xffbda5ff)),
              ),
            ] else ...[
              const SizedBox(height: 8),
              Wrap(
                spacing: 8,
                children: [
                  FilledButton.tonal(
                    onPressed: _busy ? null : () => _decide(result, true),
                    child: Text(t('Review and approve')),
                  ),
                  TextButton(
                    onPressed: _busy ? null : () => _decide(result, false),
                    child: Text(t('Reject')),
                  ),
                ],
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _evidenceCard(Map<String, dynamic> result) {
    final data = Map<String, dynamic>.from(result['data'] as Map? ?? const {});
    final tool = result['tool']?.toString() ?? '';
    if (tool == 'get_inventory_status') {
      return _inventoryEvidence(result, data);
    }
    if (tool == 'get_account_balances') {
      return _accountEvidence(result, data);
    }
    if (tool == 'get_business_summary') {
      return _businessEvidence(result, data);
    }
    return _genericEvidence(result, data);
  }

  Widget _evidenceHeader(Map<String, dynamic> result) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text(
        '${t('Verified DigiBytes results')} · ${result['tool'] ?? ''}',
        style: const TextStyle(
          color: Color(0xffb8e1c1),
          fontWeight: FontWeight.w700,
        ),
      ),
      if (result['as_of'] != null) Text('${t('As of')}: ${result['as_of']}'),
    ],
  );

  Widget _inventoryEvidence(
    Map<String, dynamic> result,
    Map<String, dynamic> data,
  ) {
    final summary = Map<String, dynamic>.from(
      data['summary'] as Map? ?? const {},
    );
    final products = (data['products'] as List? ?? [])
        .map((item) => Map<String, dynamic>.from(item as Map))
        .toList();
    final totalProducts = summary['total_products'] as int? ?? products.length;
    final complete =
        data['truncated'] != true && products.length == totalProducts;
    final inStockCount = products
        .where((item) => (item['stock'] as num? ?? 0) > 0)
        .length;
    final unitCount = products.fold<int>(
      0,
      (sum, item) => sum + ((item['stock'] as num?)?.toInt() ?? 0),
    );
    final currency = data['currency']?.toString() ?? 'USD';
    final rows = <Widget>[
      _stockStat(t('Total products'), '$totalProducts'),
      _stockStat(
        complete
            ? t('Products with stock')
            : t('Products with stock in returned list'),
        '$inStockCount',
      ),
      _stockStat(
        complete
            ? t('Total units in stock')
            : t('Units in returned product list'),
        '$unitCount',
      ),
      _stockStat(
        t('Low-stock products'),
        '${summary['low_stock_products'] ?? 0}',
      ),
    ];
    if (products.isNotEmpty) {
      rows.add(
        ExpansionTile(
          tilePadding: EdgeInsets.zero,
          childrenPadding: const EdgeInsets.only(left: 8, right: 8, bottom: 8),
          title: Text('${t('Product stock details')} (${products.length})'),
          children: [
            for (final product in products.take(60))
              _productStockRow(product, currency),
            if (products.length > 60)
              Text(t('Only the first 60 product rows are shown.')),
          ],
        ),
      );
    }
    if (!complete) {
      rows.add(
        Padding(
          padding: const EdgeInsets.only(top: 6),
          child: Text(
            t(
              'The product list is filtered or limited. The total product count above covers the full selected currency.',
            ),
            style: const TextStyle(color: Colors.white60, fontSize: 12),
          ),
        ),
      );
    }
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _evidenceHeader(result),
            const SizedBox(height: 8),
            ...rows,
          ],
        ),
      ),
    );
  }

  Widget _stockStat(String title, String value) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 3),
    child: Row(
      children: [
        Expanded(child: Text(title)),
        Text(value, style: const TextStyle(fontWeight: FontWeight.w700)),
      ],
    ),
  );

  Widget _productStockRow(Map<String, dynamic> product, String currency) {
    final name =
        product['name']?.toString() ??
        '${t('Product')} #${product['product_id'] ?? ''}';
    final stock = (product['stock'] as num?)?.toInt() ?? 0;
    final price = (product['unit_price_minor'] as num?)?.toInt();
    final priceText = price == null
        ? ''
        : ' · ${t('Price')}: ${_money(price, currency)}';
    return ListTile(
      dense: true,
      contentPadding: EdgeInsets.zero,
      title: Text(name),
      subtitle: Text('${t('Stock')}: $stock$priceText'),
      trailing: stock == 0
          ? const Icon(Icons.inventory_2_outlined, color: Colors.white38)
          : const Icon(Icons.inventory_2_rounded, color: Color(0xffb8e1c1)),
    );
  }

  String _money(int minor, String currency) {
    final sign = minor < 0 ? '-' : '';
    final value = minor.abs();
    return '$sign${value ~/ 100}.${(value % 100).toString().padLeft(2, '0')} $currency';
  }

  Widget _accountEvidence(
    Map<String, dynamic> result,
    Map<String, dynamic> data,
  ) {
    final accounts = (data['accounts'] as List? ?? [])
        .map((item) => Map<String, dynamic>.from(item as Map))
        .toList();
    final currency = data['currency']?.toString() ?? 'USD';
    final total = (data['total_balance_minor'] as num?)?.toInt();
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _evidenceHeader(result),
            if (total != null)
              _stockStat(t('Total recorded balance'), _money(total, currency)),
            for (final account in accounts)
              _stockStat(
                account['name']?.toString() ??
                    '${t('Account')} #${account['account_id']}',
                _money(
                  (account['balance_minor'] as num?)?.toInt() ?? 0,
                  account['currency']?.toString() ?? currency,
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _businessEvidence(
    Map<String, dynamic> result,
    Map<String, dynamic> data,
  ) {
    final metrics = Map<String, dynamic>.from(
      data['metrics'] as Map? ?? const {},
    );
    const labels = {
      'revenue_minor': 'Revenue',
      'expenses_minor': 'Expenses',
      'fees_minor': 'Fees',
      'cogs_minor': 'Cost of goods sold',
      'profit_minor': 'Recorded profit',
      'spent_minor': 'Total spent',
      'units': 'Units',
    };
    final currency = data['currency']?.toString() ?? 'USD';
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _evidenceHeader(result),
            for (final entry in metrics.entries)
              _stockStat(
                t(labels[entry.key] ?? entry.key),
                entry.key.endsWith('_minor')
                    ? _money((entry.value as num).toInt(), currency)
                    : '${entry.value}',
              ),
          ],
        ),
      ),
    );
  }

  Widget _genericEvidence(
    Map<String, dynamic> result,
    Map<String, dynamic> data,
  ) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _evidenceHeader(result),
            for (final entry in data.entries)
              if (entry.value is String ||
                  entry.value is num ||
                  entry.value is bool)
                _stockStat(t(entry.key.replaceAll('_', ' ')), '${entry.value}')
              else if (entry.value is List)
                _stockStat(
                  t(entry.key.replaceAll('_', ' ')),
                  '${(entry.value as List).length} ${t('items')}',
                ),
          ],
        ),
      ),
    );
  }

  /*
    Evidence is rendered as readable fields rather than serialized JSON so
    business answers remain usable on a narrow phone screen.
  */

  Widget _message(Map<String, dynamic> item) {
    final user = item['role'] == 'user';
    final proposals = (item['proposals'] as List? ?? [])
        .cast<Map<String, dynamic>>();
    final evidence = (item['evidence'] as List? ?? [])
        .cast<Map<String, dynamic>>();
    return Container(
      margin: const EdgeInsets.symmetric(vertical: 6),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: user ? const Color(0xff303345) : const Color(0xff24232b),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(
          color: user ? const Color(0xff7178b5) : const Color(0xff51466f),
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            t(user ? 'You' : 'DigiBytes AI'),
            style: TextStyle(
              color: user ? const Color(0xffb6c7ff) : const Color(0xffcfbaff),
              fontWeight: FontWeight.w700,
            ),
          ),
          if (!user && item['source'] != null) ...[
            const SizedBox(height: 3),
            Text(
              '${t('Source')}: ${t(item['source'].toString())}',
              style: const TextStyle(color: Colors.white54, fontSize: 11),
            ),
          ],
          const SizedBox(height: 5),
          SelectableText(item['text']?.toString() ?? ''),
          if (!user && evidence.isNotEmpty) ...[
            const SizedBox(height: 8),
            Text(
              t(
                'The AI explanation is not accounting evidence. Verify these app results.',
              ),
              style: const TextStyle(color: Color(0xffb8e1c1)),
            ),
            for (final source in evidence) _evidenceCard(source),
          ],
          for (final proposal in proposals) _proposalCard(proposal),
        ],
      ),
    );
  }

  Widget _vpsCard() => Card(
    child: Padding(
      padding: const EdgeInsets.all(14),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            t('Connect to DigiBytes VPS'),
            style: Theme.of(context).textTheme.titleMedium,
          ),
          const SizedBox(height: 5),
          Text(
            t(
              'The secure DigiBytes server is configured automatically. AI uses the VPS ledger; the phone ledger stays separate.',
            ),
          ),
          const SizedBox(height: 10),
          Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              OutlinedButton.icon(
                onPressed: _vpsBusy || _vpsHasToken ? null : _startVpsPairing,
                icon: const Icon(Icons.link),
                label: Text(t('Connect and start pairing')),
              ),
              if (_vpsHasToken)
                TextButton.icon(
                  onPressed: _vpsBusy ? null : _checkVpsPairing,
                  icon: const Icon(Icons.refresh),
                  label: Text(t('Check pairing')),
                ),
              if (_vpsHasToken)
                TextButton.icon(
                  onPressed: _vpsBusy ? null : _disconnectVps,
                  icon: const Icon(Icons.link_off),
                  label: Text(t('Disconnect VPS')),
                ),
            ],
          ),
          if (_vpsPairCode.isNotEmpty) ...[
            const SizedBox(height: 6),
            SelectableText(
              '${t('Send this code to the owner bot in Telegram')}: /pairapp $_vpsPairCode',
              style: const TextStyle(
                fontWeight: FontWeight.w700,
                color: Color(0xffcfbaff),
              ),
            ),
          ],
          if (_vpsConnected)
            Text(
              t(
                'Connected · AI answers and approved actions use the VPS ledger.',
              ),
              style: const TextStyle(color: Color(0xffb8e1c1)),
            ),
          if (_status.isNotEmpty) ...[const SizedBox(height: 6), Text(_status)],
        ],
      ),
    ),
  );

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _vpsCard(),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  t('DigiBytes AI Copilot'),
                  style: Theme.of(context).textTheme.titleLarge,
                ),
                const SizedBox(height: 6),
                Text(
                  t(
                    'Ask about your business. The configured DigiBytes server provides AI answers and calculates figures from its ledger.',
                  ),
                ),
              ],
            ),
          ),
        ),
        if (_messages.isNotEmpty)
          ConstrainedBox(
            constraints: const BoxConstraints(maxHeight: 420),
            child: SingleChildScrollView(
              reverse: true,
              child: Column(children: _messages.map(_message).toList()),
            ),
          ),
        const SizedBox(height: 8),
        TextField(
          controller: _question,
          minLines: 1,
          maxLines: 4,
          enabled: !_busy,
          textInputAction: TextInputAction.send,
          onSubmitted: (_) => _send(),
          decoration: InputDecoration(
            labelText: t('Ask DigiBytes AI'),
            border: const OutlineInputBorder(),
            suffixIcon: IconButton(
              tooltip: t('Send'),
              onPressed: _busy ? null : _send,
              icon: const Icon(Icons.send_rounded),
            ),
          ),
        ),
        if (_busy) ...[
          const SizedBox(height: 8),
          const LinearProgressIndicator(),
          const SizedBox(height: 4),
          Text(t('AI is thinking…')),
        ],
        const SizedBox(height: 10),
        Text(
          t(
            'Money and inventory actions appear as drafts. Review the exact card before applying anything.',
          ),
        ),
      ],
    );
  }
}
