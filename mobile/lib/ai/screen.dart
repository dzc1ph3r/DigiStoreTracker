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
  bool _hasKey = false;
  bool _hasConsent = false;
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
      final key = await _native.invokeMethod<bool>('aiHasKey') ?? false;
      final consent =
          await _native.invokeMethod<bool>('aiHasCloudConsent') ?? false;
      if (mounted) {
        setState(() {
          _hasKey = key;
          _hasConsent = consent;
        });
      }
    } on PlatformException catch (error) {
      if (mounted) {
        setState(() => _status = error.message ?? t('Setup failed.'));
      }
    }
  }

  Future<bool> _confirmCloudSharing() async {
    if (_hasConsent) return true;
    final accepted = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(t('Use DigiBytes AI?')),
        content: Text(
          t(
            'Your question and the minimum business figures needed to answer it will be sent over HTTPS to Ollama Cloud. DigiBytes keeps your ledger on this device. Your API key stays in Android Keystore and is never included in prompts. Continue?',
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
    if (accepted != true) return false;
    await _native.invokeMethod<void>('aiSaveCloudConsent', {'consent': true});
    if (mounted) setState(() => _hasConsent = true);
    return true;
  }

  Future<void> _configureKey() async {
    final controller = TextEditingController();
    final value = await showDialog<String>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(
          t(_hasKey ? 'Replace Ollama API key' : 'Connect Ollama Cloud'),
        ),
        content: TextField(
          controller: controller,
          obscureText: true,
          autocorrect: false,
          enableSuggestions: false,
          decoration: InputDecoration(
            labelText: t('Ollama API key'),
            helperText: t('Get an API key from your Ollama account.'),
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: Text(t('Cancel')),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, controller.text.trim()),
            child: Text(t('Save securely')),
          ),
        ],
      ),
    );
    controller.dispose();
    if (value == null || value.isEmpty) return;
    setState(() => _busy = true);
    try {
      await _native.invokeMethod<void>('aiSetKey', {'key': value});
      if (mounted) {
        setState(() {
          _hasKey = true;
          _messages.clear();
          _status = t('Key saved in Android Keystore.');
        });
      }
    } on PlatformException catch (error) {
      if (mounted) {
        setState(() => _status = error.message ?? t('Setup failed.'));
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _removeKey() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(t('Disconnect Ollama Cloud?')),
        content: Text(
          t(
            'Remove the stored key and cloud-sharing consent from this device?',
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: Text(t('Cancel')),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: Text(t('Disconnect')),
          ),
        ],
      ),
    );
    if (confirmed != true) return;
    await _native.invokeMethod<void>('aiClearKey');
    if (mounted) {
      setState(() {
        _hasKey = false;
        _hasConsent = false;
        _messages.clear();
        _status = t('Ollama Cloud disconnected.');
      });
    }
  }

  Future<void> _openKeyPage() async {
    await _native.invokeMethod<void>('openUrl', {
      'url': 'https://ollama.com/settings/keys',
    });
  }

  Future<void> _send() async {
    final question = _question.text.trim();
    if (_busy || question.isEmpty) return;
    if (!_hasKey) {
      await _configureKey();
      if (!_hasKey) return;
    }
    if (!await _confirmCloudSharing()) return;
    setState(() {
      _messages.add({'role': 'user', 'text': question});
      _question.clear();
      _busy = true;
      _status = t('AI is thinking…');
    });
    try {
      final raw = await _native.invokeMethod<String>(
        'aiAsk',
        jsonEncode({
          'action': 'ai_ask',
          'data': {'question': question},
        }),
      );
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
            'proposals': proposals,
            'evidence': evidence,
          });
          _status = t('Answer ready.');
        });
      }
    } catch (error) {
      if (mounted) {
        setState(() {
          _messages.add({'role': 'assistant', 'text': '$error'});
          _status = t('AI request failed.');
        });
      }
    } finally {
      if (mounted) setState(() => _busy = false);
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
    if (tool == 'prepare_sale') return 'sale';
    if (tool == 'prepare_expense') return 'expense';
    if (tool == 'prepare_price_change') return 'price';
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
      if (accepted != true) return;
    }
    setState(() => _busy = true);
    try {
      final raw = await _native.invokeMethod<String>(
        'backend',
        jsonEncode({
          'action': 'ai_decide',
          'data': {
            'decision_type': _decisionType(tool),
            'proposal_id': proposal['proposal_id'],
            'operation_fingerprint': proposal['operation_fingerprint'],
            'approve': approve,
          },
        }),
      );
      final envelope = jsonDecode(raw!) as Map<String, dynamic>;
      if (envelope['ok'] != true) {
        throw Exception(envelope['error']?.toString() ?? t('Action failed.'));
      }
      final returned = Map<String, dynamic>.from(envelope['data'] as Map);
      if (mounted) {
        setState(() {
          result['decision'] = returned['outcome']?.toString() ?? 'applied';
          _status = t('Action recorded.');
        });
      }
      if (approve) await widget.onStoreChanged();
    } catch (error) {
      if (mounted) setState(() => result['decision'] = '$error');
    } finally {
      if (mounted) setState(() => _busy = false);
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
    final data = result['data'] ?? const {};
    final formatted = const JsonEncoder.withIndent('  ').convert(data);
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              '${t('Verified DigiBytes results')} · ${result['tool'] ?? ''}',
              style: const TextStyle(
                color: Color(0xffb8e1c1),
                fontWeight: FontWeight.w700,
              ),
            ),
            if (result['as_of'] != null)
              Text('${t('As of')}: ${result['as_of']}'),
            const SizedBox(height: 6),
            SelectableText(formatted),
          ],
        ),
      ),
    );
  }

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

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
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
                    'Ask about your business. Ollama Cloud provides AI answers; DigiBytes calculates figures from this device.',
                  ),
                ),
                const SizedBox(height: 10),
                Wrap(
                  spacing: 8,
                  children: [
                    OutlinedButton.icon(
                      onPressed: _busy ? null : _configureKey,
                      icon: const Icon(Icons.key_outlined),
                      label: Text(
                        t(_hasKey ? 'Replace API key' : 'Connect Ollama Cloud'),
                      ),
                    ),
                    TextButton.icon(
                      onPressed: _busy ? null : _openKeyPage,
                      icon: const Icon(Icons.open_in_new),
                      label: Text(t('Get an Ollama API key')),
                    ),
                    if (_hasKey)
                      TextButton.icon(
                        onPressed: _busy ? null : _removeKey,
                        icon: const Icon(Icons.link_off_outlined),
                        label: Text(t('Disconnect')),
                      ),
                  ],
                ),
                if (_status.isNotEmpty) Text(_status),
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
