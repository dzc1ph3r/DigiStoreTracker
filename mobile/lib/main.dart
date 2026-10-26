import 'dart:async';
import 'dart:convert';
import 'forms.dart';
import 'supplier_pricing.dart';
import 'merchant.dart';
import 'ai/screen.dart';
import 'quickdigi/client.dart';
import 'quickdigi/screen.dart';
import 'quickdigi/translations.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

void main() => runApp(const DigiBytesApp());

class DigiBytesApp extends StatefulWidget {
  const DigiBytesApp({super.key});
  @override
  State<DigiBytesApp> createState() => _DigiBytesState();
}

class _DigiBytesState extends State<DigiBytesApp> with WidgetsBindingObserver {
  static const native = MethodChannel('digibytes/native');
  static const _pageCount = 8;
  final messenger = GlobalKey<ScaffoldMessengerState>();
  final navigator = GlobalKey<NavigatorState>();
  Map<String, dynamic> data = {};
  bool busy = false, connected = false;
  String? error;
  int page = 0;
  final List<int> _pageHistory = [];
  final Set<int> _visitedPages = {0};
  final Map<int, String> _searchByPage = {};
  final Map<int, double> _scrollOffsetByPage = {};
  final Map<int, ScrollController> _scrollControllers = {};
  Timer? _navigationSaveTimer;
  Timer? exchangeTimer;
  final Map<String, bool> exchangeConnected = {
    'binance': false,
    'bybit': false,
  };
  final Map<String, bool> exchangeBusy = {'binance': false, 'bybit': false};
  final Map<String, String> exchangeErrors = {};
  String get currency => data['currency'] as String? ?? 'USD';
  String get language => data['language'] as String? ?? 'en';
  String get search => _searchByPage[page] ?? '';
  List<Map<String, dynamic>> rows(String key) => (data[key] as List? ?? [])
      .map((e) => Map<String, dynamic>.from(e as Map))
      .toList();
  String t(String key, [Map<String, dynamic> values = const {}]) {
    final translations = data['translations'] as Map? ?? {};
    var value = language == 'ar'
        ? translations[key]?.toString() ??
              supplierArabic[key] ??
              quickDigiArabic[key] ??
              key
        : key;
    values.forEach(
      (name, replacement) =>
          value = value.replaceAll('{$name}', '$replacement'),
    );
    return value;
  }

  String amount(num value, [String? code]) =>
      '${(value / 100).toStringAsFixed(2)} ${code ?? currency}';
  String decimal(dynamic value) {
    final number = value as int;
    return '${number < 0 ? '-' : ''}${number.abs() ~/ 100}.${(number.abs() % 100).toString().padLeft(2, '0')}';
  }

  Map<String, String> accounts([String? code]) => {
    for (final a in rows(
      'accounts',
    ).where((a) => code == null || a['currency'] == code))
      '${a['id']}': '${a['name']} · ${a['currency']}',
  };
  void message(String text, {bool isError = false}) {
    final notifications = rows('notifications');
    notifications.add({
      'text': text,
      'detail': '',
      'error': isError,
      'created_at': DateTime.now().toLocal().toIso8601String(),
      'read': false,
    });
    final saved = notifications.length > 100
        ? notifications.sublist(notifications.length - 100)
        : notifications;
    if (mounted && data.isNotEmpty) {
      setState(() => data = {...data, 'notifications': saved});
    }
    unawaited(
      call('save_notifications', {
        'notifications': saved,
      }).then<void>((_) {}, onError: (_) {}),
    );
    messenger.currentState?.showSnackBar(
      SnackBar(
        content: Text(text),
        backgroundColor: isError ? Colors.red.shade900 : null,
      ),
    );
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    unawaited(_initialize());
    exchangeTimer = Timer.periodic(const Duration(minutes: 1), (_) {
      _refreshConnectedExchanges();
      _maybeAutoSync();
    });
  }

  Future<void> _initialize() async {
    await _restoreNavigationState();
    if (!mounted) return;
    await load();
    if (mounted) await _loadExchangeConnections();
  }

  @override
  void dispose() {
    _navigationSaveTimer?.cancel();
    exchangeTimer?.cancel();
    for (final controller in _scrollControllers.values) {
      controller.dispose();
    }
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      _refreshConnectedExchanges();
    } else {
      _navigationSaveTimer?.cancel();
      unawaited(_saveNavigationState());
    }
  }

  Future<void> _restoreNavigationState() async {
    try {
      final saved = await native.invokeMapMethod<String, dynamic>(
        'getNavigationState',
      );
      if (!mounted || saved == null) return;
      final restoredPage = (saved['page'] as num?)?.toInt() ?? 0;
      if (restoredPage < 0 || restoredPage >= _pageCount) return;
      final restoredHistory = (saved['history'] as List? ?? const [])
          .whereType<num>()
          .map((value) => value.toInt())
          .where((value) => value >= 0 && value < _pageCount)
          .toList();
      if (restoredPage != 0 && restoredHistory.isEmpty) {
        restoredHistory.add(0);
      }
      final restoredSearches = <int, String>{};
      try {
        final decodedSearches = jsonDecode(
          saved['searches']?.toString() ?? '{}',
        );
        if (decodedSearches is Map) {
          for (final entry in decodedSearches.entries) {
            final index = int.tryParse(entry.key.toString());
            if (index != null &&
                index >= 0 &&
                index < _pageCount &&
                entry.value is String) {
              restoredSearches[index] = entry.value as String;
            }
          }
        }
      } catch (_) {
        // Keep the restored tab and use empty searches if only searches broke.
      }
      final restoredScrollOffsets = <int, double>{};
      try {
        final decodedOffsets = jsonDecode(saved['scrolls']?.toString() ?? '{}');
        if (decodedOffsets is Map) {
          for (final entry in decodedOffsets.entries) {
            final index = int.tryParse(entry.key.toString());
            final offset = entry.value;
            if (index != null &&
                index >= 0 &&
                index < _pageCount &&
                offset is num &&
                offset >= 0) {
              restoredScrollOffsets[index] = offset.toDouble();
            }
          }
        }
      } catch (_) {
        // Ignore malformed scroll state without losing the restored tab.
      }
      setState(() {
        page = restoredPage;
        _pageHistory
          ..clear()
          ..addAll(restoredHistory);
        _visitedPages
          ..addAll(restoredHistory)
          ..add(restoredPage);
        _searchByPage
          ..clear()
          ..addAll(restoredSearches);
        _scrollOffsetByPage
          ..clear()
          ..addAll(restoredScrollOffsets);
        _visitedPages
          ..addAll(restoredSearches.keys)
          ..addAll(restoredScrollOffsets.keys);
      });
    } catch (_) {
      // A missing or invalid saved state should fall back to Overview.
    }
  }

  Future<void> _saveNavigationState() async {
    try {
      for (final entry in _scrollControllers.entries) {
        if (entry.value.hasClients) {
          _scrollOffsetByPage[entry.key] = entry.value.offset;
        }
      }
      await native.invokeMethod<void>('saveNavigationState', {
        'page': page,
        'history': _pageHistory,
        'searches': jsonEncode({
          for (final entry in _searchByPage.entries)
            entry.key.toString(): entry.value,
        }),
        'scrolls': jsonEncode({
          for (final entry in _scrollOffsetByPage.entries)
            entry.key.toString(): entry.value,
        }),
      });
    } catch (_) {
      // Navigation should remain usable if native persistence is unavailable.
    }
  }

  void _scheduleNavigationSave() {
    _navigationSaveTimer?.cancel();
    _navigationSaveTimer = Timer(const Duration(milliseconds: 250), () {
      unawaited(_saveNavigationState());
    });
  }

  void _selectPage(int index) {
    if (index < 0 || index >= _pageCount || index == page) return;
    setState(() {
      _pageHistory.add(page);
      if (_pageHistory.length > 64) _pageHistory.removeAt(0);
      page = index;
      _visitedPages.add(index);
    });
    _navigationSaveTimer?.cancel();
    unawaited(_saveNavigationState());
  }

  void _goBack() {
    if (_pageHistory.isEmpty) return;
    setState(() {
      page = _pageHistory.removeLast();
      _visitedPages.add(page);
    });
    _navigationSaveTimer?.cancel();
    unawaited(_saveNavigationState());
  }

  void _updateSearch(String value) {
    setState(() => _searchByPage[page] = value);
    _scheduleNavigationSave();
  }

  ScrollController _scrollControllerFor(int index) =>
      _scrollControllers.putIfAbsent(
        index,
        () => ScrollController(
          initialScrollOffset: _scrollOffsetByPage[index] ?? 0,
          keepScrollOffset: false,
        ),
      );

  Future<dynamic> call(
    String action, [
    Map<String, dynamic> values = const {},
  ]) async {
    final result = await native.invokeMethod<String>(
      'backend',
      jsonEncode({'action': action, 'data': values}),
    );
    final response = jsonDecode(result!) as Map<String, dynamic>;
    if (response['ok'] != true) {
      throw Exception(
        response['errorKey'] != null
            ? t(
                response['errorKey'],
                Map<String, dynamic>.from(response['errorValues'] as Map),
              )
            : t(response['error'].toString()),
      );
    }
    return response['data'];
  }

  Future<void> load() async {
    try {
      final state = Map<String, dynamic>.from(await call('snapshot') as Map);
      if (mounted) {
        setState(() {
          data = state;
          error = null;
          connected =
              state['google_reauth_required'] != true &&
              (connected || (state['last_sync'] as String? ?? '').isNotEmpty);
        });
      }
    } catch (e) {
      if (mounted) setState(() => error = '$e');
    }
  }

  Widget aiAgent() => AiChatScreen(translate: t, onStoreChanged: load);

  Future<void> run(Future<void> Function() work, {bool quiet = false}) async {
    if (busy) return;
    setState(() => busy = true);
    try {
      await work();
      await load();
    } catch (e) {
      if (!quiet) message('$e', isError: true);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> mutate(String action, Map<String, dynamic> values) async {
    await call(action, values);
    await load();
  }

  Future<void> form(
    String title,
    List<Field> fields,
    Future<void> Function(Map<String, String>) save, {
    void Function(String, String, Map<String, TextEditingController>)? change,
    bool supplierPricing = false,
    String initialMarkup = '4.00',
  }) async {
    await showDialog<void>(
      context: navigator.currentContext!,
      barrierDismissible: false,
      builder: (_) => EntryDialog(
        title: title,
        fields: fields,
        translate: t,
        save: save,
        change: change,
        supplierPricing: supplierPricing,
        initialMarkup: initialMarkup,
      ),
    );
  }

  Future<bool> confirm(
    String title,
    String text, {
    String confirmLabel = 'Save',
  }) async =>
      await showDialog<bool>(
        context: navigator.currentContext!,
        builder: (context) => AlertDialog(
          title: Text(t(title)),
          content: Text(text),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: Text(t('Cancel')),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: Text(t(confirmLabel)),
            ),
          ],
        ),
      ) ??
      false;

  Future<void> product([Map<String, dynamic>? existing]) async {
    final p = existing;
    await form(
      t(p == null ? 'Add product' : 'Edit product'),
      [
        Field('name', 'Name', p?['name'] ?? ''),
        Field('category', 'Category', p?['category'] ?? ''),
        Field(
          'price',
          'Unit sale price',
          p == null ? '0.00' : decimal(p['price']),
          null,
          false,
          true,
        ),
        Field(
          'cost',
          'Unit cost',
          p == null ? '0.00' : decimal(p['cost']),
          null,
          false,
          true,
        ),
        if (p == null)
          const Field('stock', 'Opening stock', '0', null, false, true),
        Field(
          'information',
          'Product information',
          p?['information'] ?? '',
          null,
          true,
        ),
        Field(
          'purchase_instructions',
          'How to purchase',
          p?['purchase_instructions'] ?? '',
          null,
          true,
        ),
      ],
      (v) => mutate('save_product', {
        ...v,
        'currency': currency,
        if (p != null) 'id': p['id'],
      }),
      supplierPricing: (p?['currency'] ?? currency) == 'USD',
      initialMarkup: p == null
          ? '4.00'
          : decimal(p['price'] >= p['cost'] ? p['price'] - p['cost'] : 0),
    );
  }

  Future<void> client([Map<String, dynamic>? existing]) async {
    final contact = existing;
    await form(
      t(contact == null ? 'Add client' : 'Edit client'),
      [
        Field('name', 'Client name', contact?['name'] ?? ''),
        Field('social_media', 'Social media', contact?['social_media'] ?? ''),
        Field('telegram_id', 'Telegram ID', contact?['telegram_id'] ?? ''),
        Field('email', 'Email', contact?['email'] ?? ''),
        Field('phone', 'Phone number', contact?['phone'] ?? ''),
      ],
      (values) => mutate('save_client', {
        ...values,
        if (contact != null) 'id': contact['id'],
      }),
    );
  }

  Future<void> removeClient(Map<String, dynamic> contact) async {
    if (!await confirm(
      'Remove client',
      t('Remove {name} from your client directory?', {'name': contact['name']}),
      confirmLabel: 'Remove',
    )) {
      return;
    }
    await run(() async {
      await call('delete_client', {'id': contact['id']});
      message(t('Client removed'));
    });
  }

  Future<void> editNote([Map<String, dynamic>? existing]) async {
    final note = existing;
    final title = TextEditingController(text: note?['title']?.toString() ?? '');
    final body = TextEditingController(text: note?['body']?.toString() ?? '');
    final saved = await showDialog<bool>(
      context: navigator.currentContext!,
      builder: (context) => AlertDialog(
        title: Text(t(note == null ? 'New note' : 'Edit note')),
        content: SizedBox(
          width: 520,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextField(
                controller: title,
                maxLength: 200,
                decoration: InputDecoration(labelText: t('Note title')),
              ),
              const SizedBox(height: 12),
              TextField(
                controller: body,
                minLines: 6,
                maxLines: 12,
                maxLength: 20000,
                decoration: InputDecoration(
                  labelText: t('Note'),
                  alignLabelWithHint: true,
                ),
              ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: Text(t('Cancel')),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: Text(t('Save note')),
          ),
        ],
      ),
    );
    if (saved == true) {
      await run(() async {
        await call('save_note', {
          'title': title.text,
          'body': body.text,
          if (note != null) 'id': note['id'],
        });
        message(t('Note saved'));
      });
    }
    title.dispose();
    body.dispose();
  }

  Future<void> removeNote(Map<String, dynamic> note) async {
    if (!await confirm(
      'Delete note',
      t('Delete the note “{name}”?', {'name': note['title']}),
      confirmLabel: 'Delete note',
    )) {
      return;
    }
    await run(() async {
      await call('delete_note', {'id': note['id']});
      message(t('Note deleted'));
    });
  }

  Widget notes() {
    final filtered = rows('notes')
        .where(
          (note) => '${note['title']} ${note['body']}'.toLowerCase().contains(
            search.toLowerCase(),
          ),
        )
        .toList();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Expanded(
              child: Text(
                t('Notes'),
                style: const TextStyle(
                  fontSize: 24,
                  fontWeight: FontWeight.bold,
                ),
              ),
            ),
            FilledButton.icon(
              onPressed: busy ? null : () => editNote(),
              icon: const Icon(Icons.add),
              label: Text(t('New note')),
            ),
          ],
        ),
        const SizedBox(height: 12),
        TextField(
          decoration: InputDecoration(
            prefixIcon: const Icon(Icons.search),
            hintText: t('Search notes…'),
          ),
          onChanged: _updateSearch,
        ),
        if (filtered.isEmpty)
          empty(search.isEmpty ? 'No notes yet.' : 'No matching results'),
        for (final note in filtered)
          card(
            Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        note['title'],
                        style: const TextStyle(
                          fontSize: 18,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                    ),
                    PopupMenuButton<String>(
                      onSelected: (actionName) => actionName == 'edit'
                          ? editNote(note)
                          : removeNote(note),
                      itemBuilder: (_) => [
                        PopupMenuItem(
                          value: 'edit',
                          child: Text(t('Edit note')),
                        ),
                        PopupMenuItem(
                          value: 'delete',
                          child: Text(t('Delete note')),
                        ),
                      ],
                    ),
                  ],
                ),
                if ('${note['body']}'.isNotEmpty) SelectableText(note['body']),
                const SizedBox(height: 7),
                Text(
                  '${t('Updated')}: ${note['updated_at']}',
                  style: const TextStyle(color: Colors.white54, fontSize: 12),
                ),
              ],
            ),
          ),
      ],
    );
  }

  Future<void> openNotifications() async {
    final notifications = rows('notifications');
    for (final item in notifications) {
      item['read'] = true;
    }
    setState(() => data = {...data, 'notifications': notifications});
    unawaited(
      call('save_notifications', {
        'notifications': notifications,
      }).then<void>((_) {}, onError: (_) {}),
    );
    await showModalBottomSheet<void>(
      context: navigator.currentContext!,
      isScrollControlled: true,
      builder: (context) => SafeArea(
        child: SizedBox(
          height: MediaQuery.of(context).size.height * .72,
          child: Column(
            children: [
              Padding(
                padding: const EdgeInsets.fromLTRB(18, 16, 8, 8),
                child: Row(
                  children: [
                    Expanded(
                      child: Text(
                        t('Recent notifications'),
                        style: Theme.of(context).textTheme.titleLarge,
                      ),
                    ),
                    TextButton(
                      onPressed: () async {
                        setState(
                          () => data = {
                            ...data,
                            'notifications': <Map<String, dynamic>>[],
                          },
                        );
                        await call('save_notifications', {'notifications': []});
                        if (context.mounted) Navigator.pop(context);
                      },
                      child: Text(t('Clear all')),
                    ),
                  ],
                ),
              ),
              Expanded(
                child: notifications.isEmpty
                    ? Center(child: Text(t('No notifications yet.')))
                    : ListView.builder(
                        itemCount: notifications.length,
                        reverse: true,
                        itemBuilder: (_, i) {
                          final item =
                              notifications[notifications.length - 1 - i];
                          return ListTile(
                            leading: Icon(
                              item['error'] == true
                                  ? Icons.error_outline
                                  : Icons.notifications_none,
                              color: item['error'] == true
                                  ? Colors.redAccent
                                  : const Color(0xffbda4ff),
                            ),
                            title: Text(item['text']),
                            subtitle: Text(item['created_at'] ?? ''),
                          );
                        },
                      ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Future<void> removeProduct(Map<String, dynamic> product) async {
    if (!await confirm(
      'Remove product',
      t(
        'Remove {name} and its {stock} remaining units? This cannot be undone. Products with transaction history cannot be removed.',
        {'name': product['name'], 'stock': product['stock']},
      ),
      confirmLabel: 'Remove',
    )) {
      return;
    }
    await run(() async {
      await call('delete_product', {'id': product['id']});
      message(t('Product removed'));
    });
  }

  Future<void> balance(Map<String, dynamic> account) =>
      form(t('Edit balance'), [
        Field(
          'amount',
          'Actual balance',
          decimal(account['balance']),
          null,
          false,
          true,
        ),
        Field('note', 'Reason', t('Balance adjustment')),
      ], (v) => mutate('balance', {...v, 'account': account['id']}));
  Future<void> expense() {
    final choices = accounts(currency);
    return form(
      '${t('Add expense')} · $currency',
      [
        const Field('note', 'Description'),
        const Field('amount', 'Amount', '', null, false, true),
        Field('account', 'Pay from', choices.keys.first, choices),
      ],
      (v) => mutate('expense', {...v, 'account': int.parse(v['account']!)}),
    );
  }

  Future<void> sale() async {
    final products = rows('products')
        .where((p) => p['currency'] == currency && (p['stock'] as int) > 0)
        .toList();
    if (products.isEmpty) {
      message(
        t('Add or restock a product in this currency before recording a sale.'),
      );
      return;
    }
    final choices = {
      for (final p in products) '${p['id']}': '${p['name']} · ${p['stock']}',
    };
    final wallets = accounts(currency);
    await form(
      '${t('Record sale')} · $currency',
      [
        Field('product', 'Product', choices.keys.first, choices),
        const Field('quantity', 'Quantity', '1', null, false, true),
        Field(
          'price',
          'Unit sale price',
          decimal(products.first['price']),
          null,
          false,
          true,
        ),
        Field('account', 'Receive into', wallets.keys.first, wallets),
        const Field('fee', 'Payment fee', '0', null, false, true),
        const Field('note', 'Customer / note'),
      ],
      (v) => mutate('sale', {
        ...v,
        'product': int.parse(v['product']!),
        'account': int.parse(v['account']!),
      }),
      change: (key, value, controls) {
        if (key == 'product') {
          controls['price']!.text = decimal(
            products.firstWhere((p) => '${p['id']}' == value)['price'],
          );
        }
      },
    );
  }

  Future<void> restock(Map<String, dynamic> p) {
    final wallets = accounts(p['currency']);
    return form(
      t('Restock {name}', {'name': p['name']}),
      [
        const Field('quantity', 'Quantity', '1', null, false, true),
        Field(
          'cost',
          'Unit purchase cost',
          decimal(p['cost']),
          null,
          false,
          true,
        ),
        Field('account', 'Pay from', wallets.keys.first, wallets),
      ],
      (v) => mutate('restock', {
        ...v,
        'product': p['id'],
        'account': int.parse(v['account']!),
      }),
    );
  }

  Future<void> transfer() {
    final choices = accounts();
    return form(
      t('Transfer / exchange'),
      [
        Field('source', 'From', choices.keys.first, choices),
        Field('destination', 'To', choices.keys.elementAt(1), choices),
        const Field(
          'amount',
          'Amount sent (source currency)',
          '',
          null,
          false,
          true,
        ),
        const Field('fee', 'Fee (source currency)', '0', null, false, true),
        const Field(
          'received',
          'Amount received (destination currency)',
          '',
          null,
          false,
          true,
        ),
      ],
      (v) => mutate('transfer', {
        ...v,
        'source': int.parse(v['source']!),
        'destination': int.parse(v['destination']!),
        'received': v['received']!.isEmpty ? null : v['received'],
      }),
    );
  }

  Future<void> importFile(bool sql) => run(() async {
    final path = await native.invokeMethod<String>('pickFile', {
      'extension': sql ? 'sql' : 'csv',
    });
    if (path == null) return;
    final preview = Map<String, dynamic>.from(
      await call(sql ? 'inspect_sql' : 'preview_csv', {
            'path': path,
            'currency': currency,
          })
          as Map,
    );
    if (!sql && (preview['issues'] as List).isNotEmpty) {
      throw Exception(
        (preview['issues'] as List)
            .map(
              (i) => t('Row {row}: {message}', {
                'row': i['line'],
                'message': t(i['message']),
              }),
            )
            .join('\n'),
      );
    }
    final text = sql
        ? '${t('Products')}: ${preview['products']}\n${t('Clients')}: ${preview['clients']}\n${t('Notes')}: ${preview['notes'] ?? 0}\n${t('Accounts')}: ${preview['accounts']}\n${t('Activity')}: ${preview['transactions']}\n\n${t('This replaces your current store. A recovery backup is created first. You will need to sign in to Google again.')}'
        : '${t('Products')}: ${(preview['rows'] as List).length}\n${t('Supplier price becomes unit cost. Reseller price becomes sale price. Existing products are skipped.')}';
    if (!await confirm(
      sql ? 'Replace current store?' : 'Import products',
      text,
    )) {
      return;
    }
    await call(sql ? 'import_sql' : 'import_csv', {
      'path': path,
      'digest': preview['digest'],
      'currency': currency,
    });
    if (sql) connected = false;
    message(t('Saved successfully'));
  });
  Future<void> exportFile(bool sql) => run(() async {
    final result = await call(sql ? 'export_sql' : 'export_csv') as Map;
    final saved = await native.invokeMethod<bool>('saveFile', {
      'path': result['path'],
    });
    if (saved == true) {
      message(t(sql ? 'SQL backup exported' : 'CSV reports saved'));
    }
  });
  Future<void> exportProducts() => run(() async {
    final result = await call('export_products_csv') as Map;
    final saved = await native.invokeMethod<bool>('saveFile', {
      'path': result['path'],
    });
    if (saved == true) message(t('Product CSV exported'));
  });
  Future<void> authorize({bool newAccount = false}) async {
    final token = await native.invokeMethod<String>('authorizeGoogle', {
      'selectAccount': newAccount,
    });
    if (token == null || token.isEmpty) {
      throw Exception(t('Connect your Google account first.'));
    }
    await call('google_authorized', {'new_account': newAccount});
    connected = true;
  }

  Future<void> signIn() => run(() async {
    await authorize(newAccount: true);
    message(t('Google connected. Ready to sync.'));
  });
  Future<void> sync({bool quiet = false}) => run(() async {
    final token = await native.invokeMethod<String>('authorizeGoogle', {
      'selectAccount': !connected,
    });
    if (token == null || token.isEmpty) {
      throw Exception(t('Connect your Google account first.'));
    }
    await call('google_authorized', {'new_account': false});
    connected = true;
    await call('google_publish', {
      'access_token': token,
      'categories':
          data['data_categories'] ??
          const ['Overview', 'Inventory', 'Accounts', 'Transactions', 'Notes'],
    });
    if (!quiet) message(t('Google Sheets synced'));
  }, quiet: quiet);

  void _maybeAutoSync() {
    if (!mounted ||
        busy ||
        connected != true ||
        data['auto_sync'] != true ||
        (data['data_categories'] as List? ?? const []).isEmpty) {
      return;
    }
    unawaited(sync(quiet: true));
  }

  Future<void> openSheet() => run(() async {
    final result = await call('open_sheet') as Map;
    await native.invokeMethod<void>('openUrl', {'url': result['url']});
  });

  Future<void> chooseDataCategories() async {
    const categories = [
      'Overview',
      'Inventory',
      'Accounts',
      'Transactions',
      'Clients',
      'Notes',
    ];
    final current = List<String>.from(
      data['data_categories'] as List? ??
          const ['Overview', 'Inventory', 'Accounts', 'Transactions', 'Notes'],
    );
    final selected = current.toSet();
    final result = await showDialog<List<String>>(
      context: navigator.currentContext!,
      builder: (context) => StatefulBuilder(
        builder: (context, dialogSetState) => AlertDialog(
          title: Text(t('Choose data to sync/export')),
          content: SizedBox(
            width: 420,
            child: ListView(
              shrinkWrap: true,
              children: [
                Text(
                  t(
                    'Select the business data to include in Google Sheets sync and CSV report export.',
                  ),
                ),
                const SizedBox(height: 8),
                for (final category in categories)
                  SwitchListTile(
                    contentPadding: EdgeInsets.zero,
                    title: Text(t(category)),
                    value: selected.contains(category),
                    onChanged: (checked) => dialogSetState(() {
                      checked == true
                          ? selected.add(category)
                          : selected.remove(category);
                    }),
                  ),
              ],
            ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context),
              child: Text(t('Cancel')),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(
                context,
                categories.where(selected.contains).toList(),
              ),
              child: Text(t('Save selection')),
            ),
          ],
        ),
      ),
    );
    if (result == null) return;
    await run(() async {
      await call('save_data_categories', {'categories': result});
      message(t('Data selection saved'));
    });
  }

  Future<void> _loadExchangeConnections() async {
    for (final exchange in ['binance', 'bybit']) {
      try {
        exchangeConnected[exchange] =
            await native.invokeMethod<bool>('exchangeHasCredentials', {
              'exchange': exchange,
            }) ??
            false;
      } catch (_) {
        exchangeConnected[exchange] = false;
      }
    }
    if (mounted) setState(() {});
    await _refreshConnectedExchanges();
  }

  Future<void> _refreshConnectedExchanges() async {
    for (final exchange in ['binance', 'bybit']) {
      if (exchangeConnected[exchange] == true) {
        unawaited(refreshExchange(exchange, silent: true));
      }
    }
  }

  Future<void> refreshExchange(String exchange, {bool silent = false}) async {
    if (exchangeBusy[exchange] == true || exchangeConnected[exchange] != true) {
      return;
    }
    setState(() {
      exchangeBusy[exchange] = true;
      exchangeErrors.remove(exchange);
    });
    try {
      await call('exchange_balance', {'exchange': exchange});
      await load();
      if (!silent) message(t('Exchange balance updated'));
    } catch (e) {
      exchangeErrors[exchange] = '$e';
      if (!silent) message('$e', isError: true);
    } finally {
      if (mounted) setState(() => exchangeBusy[exchange] = false);
    }
  }

  Future<void> configureExchange(String exchange) async {
    final key = TextEditingController();
    final secret = TextEditingController();
    final accepted = await showDialog<bool>(
      context: navigator.currentContext!,
      builder: (context) => AlertDialog(
        title: Text(
          t('Connect {exchange} read only', {
            'exchange': exchangeName(exchange),
          }),
        ),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              t(
                'Use a system-generated HMAC API key with read-only balance access. DigiBytes cannot trade, transfer, or withdraw.',
              ),
            ),
            const SizedBox(height: 14),
            TextField(
              controller: key,
              autocorrect: false,
              decoration: InputDecoration(labelText: t('API key')),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: secret,
              obscureText: true,
              autocorrect: false,
              enableSuggestions: false,
              decoration: InputDecoration(labelText: t('API secret')),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: Text(t('Cancel')),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: Text(t('Connect')),
          ),
        ],
      ),
    );
    if (accepted == true &&
        key.text.trim().isNotEmpty &&
        secret.text.trim().isNotEmpty) {
      try {
        await native.invokeMethod<void>('exchangeSaveCredentials', {
          'exchange': exchange,
          'key': key.text.trim(),
          'secret': secret.text.trim(),
        });
        exchangeConnected[exchange] = true;
        await refreshExchange(exchange);
      } catch (e) {
        message('$e', isError: true);
      }
    }
    key.clear();
    secret.clear();
    key.dispose();
    secret.dispose();
    if (mounted) setState(() {});
  }

  String exchangeName(String exchange) =>
      exchange == 'binance' ? 'Binance' : 'Bybit';

  Future<void> disconnectExchange(String exchange) async {
    if (!await confirm(
      'Disconnect {exchange}?',
      t('Remove the saved read-only {exchange} API key from this device?', {
        'exchange': exchangeName(exchange),
      }),
      confirmLabel: 'Disconnect',
    )) {
      return;
    }
    try {
      await native.invokeMethod<void>('exchangeDeleteCredentials', {
        'exchange': exchange,
      });
      exchangeConnected[exchange] = false;
      exchangeErrors.remove(exchange);
      if (mounted) setState(() {});
      await load();
      message(t('Exchange disconnected'));
    } catch (e) {
      message('$e', isError: true);
    }
  }

  Future<void> openSupplier() async {
    await navigator.currentState!.push<void>(
      MaterialPageRoute(
        builder: (_) => QuickDigiScreen(
          translate: t,
          accounts: () => rows('accounts')
              .where(
                (account) =>
                    account['currency'] == 'USD' && account['active'] == 1,
              )
              .toList(),
          saleRecorded: (order) async {
            final result =
                await call('supplier_sale_status', {
                      'supplier_order_id': order.supplierId,
                    })
                    as Map;
            return result['recorded'] == true;
          },
          recordSale: (order, accountId, fee) async {
            final purchase = order.purchase;
            final product = order.value['product'];
            await call('record_supplier_sale', {
              'order_identity': order.identity,
              'supplier_order_id': order.supplierId,
              'product_name': product is Map
                  ? (product['name']?.toString() ??
                        purchase['product_id'].toString())
                  : purchase['product_id'].toString(),
              'quantity': purchase['quantity'],
              'unit_cost': purchase['unit_price_usdt'],
              'unit_price': order.retail,
              'account_id': accountId,
              'payment_reference': order.receipt,
              'fee': fee,
              'payment_confirmed': true,
              'delivery_ready': order.ready,
            });
            await load();
          },
          addToInventory: (SupplierProduct product, String price) =>
              mutate('save_product', {
                'name': product.name,
                'category': 'QuickDigi',
                'price': price,
                'cost': formatPriceCents(product.cost),
                'currency': 'USD',
                'stock': '0',
                'information':
                    '${product.description}\nQuickDigi: ${product.id}',
                'purchase_instructions': product.instructions,
              }),
        ),
      ),
    );
    await load();
  }

  Widget card(Widget child) => Card(
    child: Padding(padding: const EdgeInsets.all(18), child: child),
  );
  Widget action(String text, IconData icon, VoidCallback callback) =>
      OutlinedButton.icon(
        onPressed: busy ? null : callback,
        icon: Icon(icon, size: 18),
        label: Text(t(text)),
      );
  Widget empty(String text) => Padding(
    padding: const EdgeInsets.all(32),
    child: Center(child: Text(t(text), textAlign: TextAlign.center)),
  );
  Widget stat(String title, dynamic value, IconData icon) => card(
    Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Icon(icon, color: const Color(0xffbda4ff)),
        const SizedBox(height: 12),
        Text(t(title), style: const TextStyle(color: Colors.white60)),
        const SizedBox(height: 8),
        FittedBox(
          fit: BoxFit.scaleDown,
          alignment: AlignmentDirectional.centerStart,
          child: Text(
            amount(value as num),
            style: const TextStyle(fontSize: 22, fontWeight: FontWeight.bold),
          ),
        ),
      ],
    ),
  );
  Widget overview() {
    final totals = (data['summary'] as Map)[currency] as Map;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          t('Your store, at a glance.'),
          style: const TextStyle(fontSize: 25, fontWeight: FontWeight.bold),
        ),
        const SizedBox(height: 18),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            action('Record sale', Icons.add, sale),
            action('Add product', Icons.inventory_2_outlined, product),
            action('Add expense', Icons.payments_outlined, expense),
          ],
        ),
        const SizedBox(height: 12),
        LayoutBuilder(
          builder: (context, constraints) {
            final count = constraints.maxWidth > 650 ? 4 : 2;
            final width = (constraints.maxWidth - (count - 1) * 8) / count;
            return Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                for (final child in [
                  stat(
                    'Available balance',
                    totals['balance'],
                    Icons.account_balance_wallet_outlined,
                  ),
                  stat(
                    'Sales revenue',
                    totals['revenue'],
                    Icons.receipt_long_outlined,
                  ),
                  stat('Net profit', totals['profit'], Icons.trending_up),
                  stat('Total spent', totals['spent'], Icons.south_west),
                ])
                  SizedBox(width: width, child: child),
              ],
            );
          },
        ),
        const SizedBox(height: 12),
        rateCard(),
        const SizedBox(height: 16),
        Text(
          t('Stock needs attention'),
          style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600),
        ),
        for (final p in rows('products').where(
          (p) =>
              p['currency'] == currency &&
              (p['stock'] as int) <= (p['low_stock'] as int),
        ))
          card(
            ListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(p['name']),
              subtitle: Text('${t('Stock')}: ${p['stock']}'),
              trailing: const Icon(Icons.add_box_outlined),
              onTap: () => restock(p),
            ),
          ),
      ],
    );
  }

  Widget rateCard() {
    final rate = data['rate'] as Map?;
    return card(
      Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            t('Parallel USDT/DZD'),
            style: const TextStyle(fontWeight: FontWeight.bold),
          ),
          const SizedBox(height: 8),
          Text(
            rate == null
                ? t('Rate unavailable. Refresh online to see DZD estimates.')
                : '1 USD ≈ ${rate['rate']} DZD · ${t(rate['stale'] == true ? 'Stale quote' : 'Current quote')}',
          ),
          if (rate != null)
            Text(
              '${rate['updated_at']} · UTC',
              style: const TextStyle(color: Colors.white54, fontSize: 12),
            ),
          if (data['estimated_dzd_total'] != null)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 8),
              child: Text(
                '${t('Estimated total in DZD')}: ${amount(data['estimated_dzd_total'], 'DZD')}',
              ),
            ),
          Text(
            t(
              'USD uses a 1:1 USDT proxy. PayPal cash-out rates may differ. Balances are unchanged.',
            ),
            style: const TextStyle(color: Colors.white54, fontSize: 12),
          ),
          TextButton.icon(
            onPressed: busy
                ? null
                : () => run(() async {
                    await call('refresh_rate');
                  }),
            icon: const Icon(Icons.refresh),
            label: Text(t('Refresh rate')),
          ),
        ],
      ),
    );
  }

  Widget inventory() {
    final products = rows('products')
        .where(
          (p) =>
              p['currency'] == currency &&
              '${p['name']} ${p['category']} ${p['information']} ${p['purchase_instructions']}'
                  .toLowerCase()
                  .contains(search.toLowerCase()),
        )
        .toList();
    return Column(
      children: [
        Wrap(
          spacing: 8,
          children: [
            action('Add product', Icons.add, product),
            action(
              'Import CSV',
              Icons.file_open_outlined,
              () => importFile(false),
            ),
            action(
              'Export products',
              Icons.file_download_outlined,
              exportProducts,
            ),
          ],
        ),
        const SizedBox(height: 12),
        TextField(
          decoration: InputDecoration(
            prefixIcon: const Icon(Icons.search),
            hintText: t('Search products, categories, or notes…'),
          ),
          onChanged: _updateSearch,
        ),
        if (products.isEmpty) empty('Add your first product'),
        for (final p in products)
          card(
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        p['name'],
                        style: const TextStyle(
                          fontSize: 18,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                    ),
                    Text(amount(p['price'])),
                  ],
                ),
                Text(
                  '${t('Stock')}: ${p['stock']} · ${t('Unit cost')}: ${amount(p['cost'])}',
                  style: const TextStyle(color: Colors.white60),
                ),
                if ('${p['information']}'.isNotEmpty)
                  Padding(
                    padding: const EdgeInsets.only(top: 10),
                    child: Text(p['information']),
                  ),
                if ('${p['purchase_instructions']}'.isNotEmpty)
                  Text(
                    '${t('How to purchase')}: ${p['purchase_instructions']}',
                  ),
                const SizedBox(height: 10),
                Wrap(
                  spacing: 8,
                  children: [
                    action(
                      'Edit selected',
                      Icons.edit_outlined,
                      () => product(p),
                    ),
                    action(
                      'Remove product',
                      Icons.delete_outline,
                      () => removeProduct(p),
                    ),
                    action(
                      'Restock selected',
                      Icons.add_box_outlined,
                      () => restock(p),
                    ),
                  ],
                ),
              ],
            ),
          ),
      ],
    );
  }

  Widget clients() {
    final contacts = rows('clients')
        .where(
          (contact) =>
              '${contact['name']} ${contact['social_media']} ${contact['telegram_id']} ${contact['email']} ${contact['phone']}'
                  .toLowerCase()
                  .contains(search.toLowerCase()),
        )
        .toList();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: action('Add client', Icons.person_add_alt_1_outlined, client),
        ),
        const SizedBox(height: 12),
        TextField(
          decoration: InputDecoration(
            prefixIcon: const Icon(Icons.search),
            hintText: t('Search clients…'),
          ),
          onChanged: _updateSearch,
        ),
        if (contacts.isEmpty)
          empty(
            search.isEmpty
                ? 'Add a client to save their contact details here.'
                : 'No matching results',
          ),
        for (final contact in contacts)
          card(
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  contact['name'],
                  style: const TextStyle(
                    fontSize: 18,
                    fontWeight: FontWeight.bold,
                  ),
                ),
                if ('${contact['social_media']}'.isNotEmpty)
                  Text('${t('Social media')}: ${contact['social_media']}'),
                if ('${contact['telegram_id']}'.isNotEmpty)
                  Text('${t('Telegram ID')}: ${contact['telegram_id']}'),
                if ('${contact['email']}'.isNotEmpty)
                  Text('${t('Email')}: ${contact['email']}'),
                if ('${contact['phone']}'.isNotEmpty)
                  Text('${t('Phone number')}: ${contact['phone']}'),
                const SizedBox(height: 8),
                Wrap(
                  spacing: 8,
                  children: [
                    action(
                      'Edit selected',
                      Icons.edit_outlined,
                      () => client(contact),
                    ),
                    action(
                      'Remove client',
                      Icons.delete_outline,
                      () => removeClient(contact),
                    ),
                  ],
                ),
              ],
            ),
          ),
      ],
    );
  }

  Widget sales() => Column(
    children: [
      Wrap(
        spacing: 8,
        children: [
          action('Record sale', Icons.add, sale),
          action('Add expense', Icons.payments_outlined, expense),
        ],
      ),
      const SizedBox(height: 14),
      ...journal(),
    ],
  );
  List<Widget> journal() {
    final transactions = rows(
      'transactions',
    ).where((item) => item['currency'] == currency).toList();
    return transactions.isEmpty
        ? [empty('Your sales, purchases, and transfers will appear here.')]
        : transactions
              .map(
                (item) => card(
                  Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Expanded(
                            child: Text(
                              t(item['kind']),
                              style: const TextStyle(
                                fontWeight: FontWeight.bold,
                              ),
                            ),
                          ),
                          Text(amount(item['amount'])),
                        ],
                      ),
                      Text(
                        '${item['created']} · ${item['account']}',
                        style: const TextStyle(
                          fontSize: 11,
                          color: Colors.white54,
                        ),
                      ),
                      if ((item['fee'] as int) > 0)
                        Text('${t('Fee')}: ${amount(item['fee'])}'),
                      if ('${item['note']}'.isNotEmpty ||
                          item['product'] != null)
                        Text('${item['note'] ?? ''} ${item['product'] ?? ''}'),
                    ],
                  ),
                ),
              )
              .toList();
  }

  Widget wallets() {
    final accounts = rows('accounts');
    final totalUsd = accounts
        .where((account) => account['currency'] == 'USD')
        .fold<int>(0, (total, account) => total + (account['balance'] as int));
    final totalDzd = accounts
        .where((account) => account['currency'] == 'DZD')
        .fold<int>(0, (total, account) => total + (account['balance'] as int));
    return Column(
      children: [
        action('Transfer / exchange', Icons.swap_horiz, transfer),
        const SizedBox(height: 12),
        card(
          Row(
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(t('Total {currency} balance', {'currency': 'USD'})),
                    const SizedBox(height: 5),
                    Text(
                      amount(totalUsd, 'USD'),
                      style: const TextStyle(
                        fontSize: 20,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      data['usd_total_estimated_dzd'] == null
                          ? t('DZD estimate unavailable')
                          : '${t('Estimated USD total in DZD')}: ${amount(data['usd_total_estimated_dzd'], 'DZD')}',
                      style: const TextStyle(
                        color: Colors.white60,
                        fontSize: 12,
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(t('Total {currency} balance', {'currency': 'DZD'})),
                    const SizedBox(height: 5),
                    Text(
                      amount(totalDzd, 'DZD'),
                      style: const TextStyle(
                        fontSize: 20,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
        for (final account in accounts)
          card(
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  t(account['name']),
                  style: const TextStyle(
                    fontSize: 18,
                    fontWeight: FontWeight.bold,
                  ),
                ),
                TextButton(
                  onPressed: busy ? null : () => balance(account),
                  child: Text(
                    amount(account['balance'], account['currency']),
                    style: const TextStyle(fontSize: 25),
                  ),
                ),
                if (account['currency'] == 'USD')
                  Text(
                    account['estimated_dzd'] == null
                        ? t('DZD estimate unavailable')
                        : '≈ ${amount(account['estimated_dzd'], 'DZD')}',
                    style: const TextStyle(color: Colors.white60),
                  ),
                action(
                  'Edit balance',
                  Icons.edit_outlined,
                  () => balance(account),
                ),
              ],
            ),
          ),
        rateCard(),
        for (final exchange in ['binance', 'bybit'])
          exchangeBalanceCard(exchange),
      ],
    );
  }

  Widget exchangeBalanceCard(String exchange) {
    final name = exchangeName(exchange);
    final connected = exchangeConnected[exchange] == true;
    final snapshots = Map<String, dynamic>.from(
      data['exchange_snapshots'] as Map? ?? {},
    );
    final snapshot =
        snapshots[exchange == 'binance'
                ? 'binance_spot_snapshot'
                : 'bybit_unified_snapshot']
            as Map?;
    final rate = data['rate'] as Map?;
    final balances = snapshot == null
        ? <Map<String, dynamic>>[]
        : (snapshot['balances'] as List? ?? [])
              .map((v) => Map<String, dynamic>.from(v as Map))
              .toList();
    final usdt = exchange == 'binance'
        ? balances
              .where((v) => v['asset'] == 'USDT')
              .fold<double>(
                0,
                (sum, v) => sum + (double.tryParse('${v['total']}') ?? 0),
              )
        : (double.tryParse('${snapshot?['total_equity_usd'] ?? 0}') ?? 0);
    final dzd = rate == null
        ? null
        : usdt * (double.tryParse('${rate['rate']}') ?? 0);
    final funding = snapshot == null
        ? <Map<String, dynamic>>[]
        : (snapshot['funding_balances'] as List? ?? [])
              .map((v) => Map<String, dynamic>.from(v as Map))
              .toList();
    return card(
      Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Icon(
                exchange == 'binance'
                    ? Icons.currency_exchange
                    : Icons.account_balance_wallet_outlined,
                color: const Color(0xffbda4ff),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  '$name · ${t('Live balance · read only')}',
                  style: const TextStyle(
                    fontSize: 16,
                    fontWeight: FontWeight.bold,
                  ),
                ),
              ),
              if (exchangeBusy[exchange] == true)
                const SizedBox(
                  width: 18,
                  height: 18,
                  child: CircularProgressIndicator(strokeWidth: 2),
                ),
            ],
          ),
          if (!connected)
            Text(
              t('Connect a read-only {exchange} API key to view balances.', {
                'exchange': name,
              }),
            ),
          if (connected && snapshot == null && exchangeBusy[exchange] != true)
            Text(t('No balance snapshot yet.')),
          if (snapshot != null) ...[
            Text(
              exchange == 'binance'
                  ? '${t('USDT total')}: ${usdt.toStringAsFixed(8)} USDT'
                  : '${t('Unified account equity')}: ${usdt.toStringAsFixed(2)} USD',
            ),
            if (dzd != null)
              Text(
                '≈ ${dzd.toStringAsFixed(2)} DZD',
                style: const TextStyle(color: Colors.white60),
              ),
            if (exchange == 'bybit')
              Text(
                '${t('Wallet balance')}: ${snapshot['total_wallet_balance_usd']} USD',
              ),
            for (final row in balances.take(8))
              Text(
                exchange == 'binance'
                    ? '${row['asset']}: ${row['total']}'
                    : '${row['asset']}: ${row['equity']} (≈ ${row['usd_value']} USD)',
              ),
            if (exchange == 'bybit' && funding.isNotEmpty) ...[
              const Divider(),
              Text(
                t('Funding wallet'),
                style: const TextStyle(fontWeight: FontWeight.bold),
              ),
              for (final row in funding.take(8))
                Text('${row['asset']}: ${row['wallet_balance']}'),
            ],
            Text(
              '${t('Last update')}: ${snapshot['fetched_at'] ?? ''}',
              style: const TextStyle(color: Colors.white54, fontSize: 11),
            ),
          ],
          if (exchangeErrors[exchange] != null)
            Text(
              exchangeErrors[exchange]!,
              style: const TextStyle(color: Colors.redAccent),
            ),
          Wrap(
            spacing: 8,
            children: [
              action(
                connected ? 'Refresh' : 'Connect',
                connected ? Icons.refresh : Icons.link,
                () => connected
                    ? refreshExchange(exchange)
                    : configureExchange(exchange),
              ),
              if (connected)
                action(
                  'Disconnect',
                  Icons.link_off,
                  () => disconnectExchange(exchange),
                ),
            ],
          ),
        ],
      ),
    );
  }

  Widget settings() => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      ReceivingDetailsCard(translate: t, notify: message),
      action('QuickDigi supplier', Icons.storefront_outlined, openSupplier),
      card(
        Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              t('Google Sheets'),
              style: const TextStyle(fontSize: 19, fontWeight: FontWeight.bold),
            ),
            Text(
              t(
                'Publish a read-only mirror of your business records, including notes. Edits in Sheets are overwritten, not imported.',
              ),
            ),
            Text(
              t(
                'Choose which categories are included in Google Sheets sync and CSV report export. SQL backups always include the complete store.',
              ),
            ),
            Text(
              '${t('Selected categories')}: ${(data['data_categories'] as List? ?? const []).map((v) => t('$v')).join(', ')}',
            ),
            action(
              'Choose data to sync/export',
              Icons.checklist,
              chooseDataCategories,
            ),
            Text(
              t(
                'Unselected categories are not sent. Existing Sheets tabs are left unchanged.',
              ),
            ),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(t('Automatic Google Sheets sync')),
              subtitle: Text(
                t(
                  'Sync selected categories every minute while the app is open and Google is connected.',
                ),
              ),
              value: data['auto_sync'] == true,
              onChanged: busy
                  ? null
                  : (enabled) => run(() async {
                      await call('setting', {
                        'key': 'auto_sync',
                        'value': enabled ? '1' : '0',
                      });
                      message(
                        t(
                          enabled
                              ? 'Automatic sync enabled'
                              : 'Automatic sync disabled',
                        ),
                      );
                    }),
            ),
            Text(
              t(connected ? 'Connected' : 'Not connected'),
              style: const TextStyle(color: Color(0xffbda4ff)),
            ),
            Wrap(
              spacing: 8,
              children: [
                action('Sign in with Google', Icons.login, signIn),
                action('Sync now', Icons.sync, sync),
                action('Open spreadsheet', Icons.open_in_new, openSheet),
              ],
            ),
            Text(
              t('Last sync: {time}', {
                'time': data['last_sync'] == ''
                    ? t('Never')
                    : data['last_sync'],
              }),
            ),
          ],
        ),
      ),
      card(
        Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              t('Local data & backups'),
              style: const TextStyle(fontSize: 19, fontWeight: FontWeight.bold),
            ),
            Text(
              t(
                'Move your complete store to another device with a SQL export. Google sign-in credentials are not included.',
              ),
            ),
            Wrap(
              spacing: 8,
              children: [
                action(
                  'Export all data (.sql)',
                  Icons.download,
                  () => exportFile(true),
                ),
                action(
                  'Import data (.sql)',
                  Icons.upload,
                  () => importFile(true),
                ),
                action(
                  'Export CSV',
                  Icons.table_chart_outlined,
                  () => exportFile(false),
                ),
              ],
            ),
          ],
        ),
      ),
    ],
  );

  @override
  Widget build(BuildContext context) {
    const names = [
      'Overview',
      'Inventory',
      'Clients',
      'Notes',
      'Sales',
      'Accounts',
      'AI Assistant',
      'Settings',
    ];
    const pageIcons = [
      Icons.dashboard_outlined,
      Icons.inventory_2_outlined,
      Icons.people_alt_outlined,
      Icons.sticky_note_2_outlined,
      Icons.receipt_long_outlined,
      Icons.account_balance_wallet_outlined,
      Icons.auto_awesome_outlined,
      Icons.settings_outlined,
    ];
    final pageViews = [
      overview,
      inventory,
      clients,
      notes,
      sales,
      wallets,
      aiAgent,
      settings,
    ];
    return MaterialApp(
      navigatorKey: navigator,
      scaffoldMessengerKey: messenger,
      debugShowCheckedModeBanner: false,
      title: 'DigiBytes',
      locale: Locale(language),
      supportedLocales: const [Locale('en'), Locale('ar')],
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      theme: ThemeData(
        useMaterial3: true,
        brightness: Brightness.dark,
        scaffoldBackgroundColor: const Color(0xff181818),
        colorScheme: ColorScheme.fromSeed(
          seedColor: const Color(0xffa88bfa),
          brightness: Brightness.dark,
          surface: const Color(0xff252525),
        ),
        inputDecorationTheme: const InputDecorationTheme(
          border: OutlineInputBorder(),
        ),
        cardTheme: const CardThemeData(
          margin: EdgeInsets.symmetric(vertical: 7),
          color: Color(0xff252525),
        ),
        appBarTheme: const AppBarTheme(backgroundColor: Color(0xff181818)),
      ),
      home: PopScope<Object?>(
        canPop: _pageHistory.isEmpty,
        onPopInvokedWithResult: (didPop, _) {
          if (!didPop && _pageHistory.isNotEmpty) _goBack();
        },
        child: Scaffold(
          appBar: AppBar(
            leading: _pageHistory.isEmpty
                ? null
                : IconButton(
                    tooltip: language == 'ar' ? 'رجوع' : 'Back',
                    onPressed: _goBack,
                    icon: const Icon(Icons.arrow_back),
                  ),
            title: Row(
              children: [
                ClipRRect(
                  borderRadius: BorderRadius.circular(6),
                  child: Image.asset('assets/icon.jpg', width: 28, height: 28),
                ),
                const SizedBox(width: 8),
                const Expanded(
                  child: Text('DigiBytes', overflow: TextOverflow.ellipsis),
                ),
              ],
            ),
            actions: [
              Badge(
                isLabelVisible: rows(
                  'notifications',
                ).any((item) => item['read'] != true),
                label: Text(
                  '${rows('notifications').where((item) => item['read'] != true).length}',
                ),
                child: IconButton(
                  tooltip: t('Notifications'),
                  onPressed: openNotifications,
                  icon: const Icon(Icons.notifications_none),
                ),
              ),
              DropdownButton<String>(
                value: currency,
                underline: const SizedBox.shrink(),
                items: ['USD', 'DZD']
                    .map((c) => DropdownMenuItem(value: c, child: Text(c)))
                    .toList(),
                onChanged: busy
                    ? null
                    : (value) => run(
                        () => mutate('setting', {
                          'key': 'currency',
                          'value': value,
                        }),
                      ),
              ),
              IconButton(
                tooltip: t('Language'),
                icon: const Icon(Icons.language),
                onPressed: busy
                    ? null
                    : () => run(
                        () => mutate('setting', {
                          'key': 'language',
                          'value': language == 'en' ? 'ar' : 'en',
                        }),
                      ),
              ),
            ],
            bottom: PreferredSize(
              preferredSize: Size.fromHeight(busy ? 53 : 50),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  if (busy) const LinearProgressIndicator(minHeight: 3),
                  SizedBox(
                    height: 50,
                    child: Align(
                      alignment: AlignmentDirectional.centerStart,
                      child: MenuAnchor(
                        style: MenuStyle(
                          backgroundColor: const WidgetStatePropertyAll(
                            Color(0xff292630),
                          ),
                          surfaceTintColor: const WidgetStatePropertyAll(
                            Colors.transparent,
                          ),
                          elevation: const WidgetStatePropertyAll(18),
                          padding: const WidgetStatePropertyAll(
                            EdgeInsets.all(7),
                          ),
                          shape: WidgetStatePropertyAll(
                            RoundedRectangleBorder(
                              borderRadius: BorderRadius.circular(18),
                              side: const BorderSide(color: Color(0xff51466f)),
                            ),
                          ),
                        ),
                        menuChildren: [
                          for (var index = 0; index < names.length; index++)
                            TweenAnimationBuilder<double>(
                              key: ValueKey('nav-entry-$index-$page'),
                              tween: Tween(begin: 0, end: 1),
                              duration: const Duration(milliseconds: 480),
                              curve: Interval(
                                index * 0.045,
                                1,
                                curve: Curves.easeOutBack,
                              ),
                              builder: (context, progress, child) => Opacity(
                                opacity: progress.clamp(0, 1),
                                child: Transform.translate(
                                  offset: Offset(
                                    0,
                                    12 * (1 - progress.clamp(0, 1)),
                                  ),
                                  child: child,
                                ),
                              ),
                              child: SizedBox(
                                width: 224,
                                child: MenuItemButton(
                                  onPressed: busy
                                      ? null
                                      : () => _selectPage(index),
                                  leadingIcon: Icon(
                                    pageIcons[index],
                                    color: index == page
                                        ? const Color(0xffc3a8ff)
                                        : null,
                                  ),
                                  trailingIcon: index == page
                                      ? const Icon(
                                          Icons.check_rounded,
                                          size: 18,
                                          color: Color(0xffc3a8ff),
                                        )
                                      : null,
                                  child: Text(
                                    t(names[index]),
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                ),
                              ),
                            ),
                        ],
                        builder: (context, controller, child) => Tooltip(
                          message: t('Navigate'),
                          child: InkWell(
                            borderRadius: BorderRadius.circular(14),
                            onTap: busy
                                ? null
                                : () => controller.isOpen
                                      ? controller.close()
                                      : controller.open(),
                            child: child,
                          ),
                        ),
                        child: Container(
                          margin: const EdgeInsetsDirectional.only(start: 12),
                          padding: const EdgeInsets.symmetric(
                            horizontal: 14,
                            vertical: 8,
                          ),
                          decoration: BoxDecoration(
                            color: const Color(0xff252525),
                            borderRadius: BorderRadius.circular(14),
                            border: Border.all(color: const Color(0xff3a3542)),
                          ),
                          child: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(
                                pageIcons[page],
                                size: 19,
                                color: const Color(0xffc3a8ff),
                              ),
                              const SizedBox(width: 9),
                              Text(
                                t(names[page]),
                                style: const TextStyle(
                                  fontWeight: FontWeight.w600,
                                ),
                              ),
                              const SizedBox(width: 5),
                              const Icon(Icons.keyboard_arrow_down, size: 19),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
          body: data.isEmpty
              ? Center(
                  child: error == null
                      ? const CircularProgressIndicator()
                      : Column(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Text(error!),
                            TextButton(
                              onPressed: load,
                              child: const Text('Retry'),
                            ),
                          ],
                        ),
                )
              : AbsorbPointer(
                  absorbing: busy,
                  child: RefreshIndicator(
                    onRefresh: load,
                    child: IndexedStack(
                      index: page,
                      children: [
                        for (var index = 0; index < pageViews.length; index++)
                          if (_visitedPages.contains(index))
                            NotificationListener<ScrollEndNotification>(
                              onNotification: (notification) {
                                if (notification.depth == 0) {
                                  _scrollOffsetByPage[index] =
                                      notification.metrics.pixels;
                                  _scheduleNavigationSave();
                                }
                                return false;
                              },
                              child: ListView(
                                key: PageStorageKey<String>(
                                  'mobile-page-$index',
                                ),
                                controller: _scrollControllerFor(index),
                                padding: const EdgeInsets.all(16),
                                children: [
                                  KeyedSubtree(
                                    key: ValueKey('page-content-$index'),
                                    child: pageViews[index](),
                                  ),
                                  const SizedBox(height: 30),
                                ],
                              ),
                            )
                          else
                            const SizedBox.expand(),
                      ],
                    ),
                  ),
                ),
        ),
      ),
    );
  }
}
