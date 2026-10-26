import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../forms.dart';
import '../supplier_pricing.dart';
import 'client.dart';
import 'orders.dart';

class QuickDigiScreen extends StatefulWidget {
  final String Function(String) translate;
  final Future<void> Function(SupplierProduct, String) addToInventory;
  final List<Map<String, dynamic>> Function()? accounts;
  final Future<void> Function(SupplierOrder, int, String)? recordSale;
  final Future<bool> Function(SupplierOrder)? saleRecorded;
  final QuickDigiClient? client;
  final SupplierJournal? journal;
  const QuickDigiScreen({
    super.key,
    required this.translate,
    required this.addToInventory,
    this.accounts,
    this.recordSale,
    this.saleRecorded,
    this.client,
    this.journal,
  });
  @override
  State<QuickDigiScreen> createState() => _QuickDigiScreenState();
}

class _QuickDigiScreenState extends State<QuickDigiScreen> {
  static const native = MethodChannel('digibytes/native');
  late final client =
      widget.client ??
      QuickDigiClient(
        key: () => native.invokeMethod<String>('quickdigiGetKey'),
      );
  late final journal = widget.journal ?? NativeSupplierJournal();
  late final operations = SupplierOrders(client, journal);
  final markup = TextEditingController(text: '4.00');
  List<SupplierProduct> products = [];
  List<SupplierOrder> orders = [];
  final Set<String> recordedSales = {};
  Map<String, dynamic>? wallet;
  bool busy = false, connected = false;
  String search = '';
  String? error, markupError;
  String t(String key) => widget.translate(key);
  String amount(int minorUnits, String currency) =>
      '${formatPriceCents(minorUnits)} $currency';

  @override
  void initState() {
    super.initState();
    readLocal();
  }

  @override
  void dispose() {
    markup.dispose();
    super.dispose();
  }

  Future<void> readLocal() async {
    try {
      final saved = await journal.load();
      final recorded = <String>{};
      if (widget.saleRecorded != null) {
        for (final order in saved.where((order) => order.supplierId.isNotEmpty)) {
          try {
            if (await widget.saleRecorded!(order)) recorded.add(order.identity);
          } catch (_) {}
        }
      }
      if (mounted) {
        setState(() {
          orders = saved;
          recordedSales
            ..clear()
            ..addAll(recorded);
        });
      }
    } catch (_) {
      if (mounted) {
        setState(
          () => error = t('Cannot read the saved supplier order journal.'),
        );
      }
      return;
    }
    try {
      final key = await native.invokeMethod<String>('quickdigiGetKey');
      if (mounted) setState(() => connected = key != null && key.isNotEmpty);
    } catch (_) {
      if (mounted) {
        setState(
          () => error = t(
            'Cannot open the supplier connection or saved orders. Reconnect your key.',
          ),
        );
      }
    }
  }

  Future<void> work(Future<void> Function() callback) async {
    if (busy) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await callback();
    } catch (exception) {
      if (mounted) {
        setState(
          () => error = exception is SupplierException
              ? exception.describe(t)
              : t(
                  'Supplier operation failed. Check saved orders before retrying.',
                ),
        );
      }
    } finally {
      try {
        final saved = await journal.load();
        if (mounted) setState(() => orders = saved);
      } catch (_) {
        if (mounted) {
          setState(
            () => error = t('Cannot read the saved supplier order journal.'),
          );
        }
      }
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> refresh() => work(() async {
    final balance = await client.balance();
    final catalog = await client.products();
    if (mounted) {
      setState(() {
        wallet = balance;
        products = catalog;
        connected = true;
      });
    }
  });
  Future<void> connect() async {
    await showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (_) => EntryDialog(
        title: t('Connect QuickDigi'),
        description: t(
          'In @QuickDigiBot open API and use Copy API Key. Paste the complete secret, not the public key ID. A lost secret must be regenerated.',
        ),
        translate: t,
        formatError: (error) => error is SupplierException
            ? error.describe(t)
            : t('Could not save the supplier connection. Try again.'),
        fields: [
          Field('key', 'QuickDigi API key', '', null, false, false, true),
          if (orders.isNotEmpty)
            Field(
              'same_account',
              'Saved orders belong to this QuickDigi account',
              'no',
              {'no': t('Not checked'), 'yes': t('Yes, same QuickDigi account')},
            ),
        ],
        save: (values) async {
          if (orders.isNotEmpty && values['same_account'] != 'yes') {
            throw SupplierException(
              t(
                'Use a key for the same QuickDigi account as the saved orders.',
              ),
            );
          }
          final key = normalizeQuickDigiKey(values['key']!);
          final probe = QuickDigiClient(
            key: () async => key,
            transport: client.transport,
            now: client.now,
          );
          final balance = await probe
              .balance(); // Read-only authentication check before replacing the encrypted key.
          await native.invokeMethod<void>('quickdigiSetKey', {'key': key});
          if (mounted) {
            setState(() {
              wallet = balance;
              products = [];
              connected = true;
              error = null;
            });
          }
        },
      ),
    );
  }

  Future<bool> confirm(String title, String text) async =>
      await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: Text(t(title)),
          scrollable: true,
          content: Text(text),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: Text(t('Cancel')),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: Text(t('Confirm')),
            ),
          ],
        ),
      ) ??
      false;

  Future<void> purchase(SupplierProduct selected) => work(() async {
    await client.ready();
    final fresh = await client.freshProduct(selected.id);
    fresh.purchaseBody(fresh.minimum);
    if (!mounted) return;
    await showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (_) => EntryDialog(
        title: '${t('Supplier purchase')} · ${fresh.name}',
        description:
            '${t('Supplier price')}: ${formatPriceCents(fresh.cost)} USDT\n'
            '${t('Selling price')}: ${supplierSellingPrice(formatPriceCents(fresh.cost), markup.text)} USD ${t('per unit before fees')}',
        translate: t,
        fields: [
          Field('quantity', 'Quantity', '${fresh.minimum}', null, false, true),
          Field(
            'markup',
            'Supplier markup (USD)',
            markup.text,
            null,
            false,
            true,
          ),
          Field('receipt', 'Customer payment reference'),
          Field('verified', 'Customer payment received and checked', 'no', {
            'no': t('Not checked'),
            'yes': t('Yes, I verified the full payment'),
          }),
        ],
        save: (values) async {
          if (values['verified'] != 'yes') {
            throw SupplierException(
              t('Verify the customer payment before buying from the supplier.'),
            );
          }
          final countCents = parsePriceCents(values['quantity']!);
          if (countCents % 100 != 0) {
            throw SupplierException(t('Quantity must be a whole number.'));
          }
          final quantity = countCents ~/ 100;
          if (parsePriceCents(values['markup']!) < 400) {
            throw SupplierException(t('Supplier resale margin must be at least \$4 per unit.'));
          }
          final receipt = values['receipt']!.trim();
          if (receipt.isEmpty) {
            throw SupplierException(
              t('Enter the verified customer payment reference.'),
            );
          }
          final current = await client.freshProduct(fresh.id);
          if (current.cost != fresh.cost ||
              current.fingerprint != fresh.fingerprint) {
            throw SupplierException(
              t(
                'The supplier quote changed. Close and review the purchase again, then confirm the buyer payment at the updated price.',
              ),
            );
          }
          current.purchaseBody(quantity);
          final unitPrice = supplierSellingPrice(
            formatPriceCents(current.cost),
            values['markup']!,
          );
          final total = formatPriceCents(parsePriceCents(unitPrice) * quantity);
          final supplierTotal = formatPriceCents(current.cost * quantity);
          if (!mounted) return;
          if (!await confirm(
            'Confirm paid supplier purchase',
            '${current.name}\n${t('Quantity')}: $quantity\n${t('Supplier wallet debit')}: $supplierTotal USDT\n${t('Customer total')}: $total USD\n${t('Customer payment reference')}: $receipt\n\n${t('This spends your prefunded QuickDigi wallet. Customer payments go separately to your receiving details. Markup is before fees.')}',
          )) {
            return;
          }
          await operations.buy(current, quantity, receipt, unitPrice);
        },
      ),
    );
  });

  Future<void> importProduct(SupplierProduct product) => work(() async {
    final selling = supplierSellingPrice(
      formatPriceCents(product.cost),
      markup.text,
    );
    if (!await confirm(
      'Add supplier product to inventory?',
      '${product.name}\n${t('Unit cost')}: ${formatPriceCents(product.cost)} USDT\n${t('Unit sale price')}: $selling USD\n\n${t('USDT uses a 1:1 USD tracking proxy. Opening stock is zero; supplier stock is not your owned stock.')}',
    )) {
      return;
    }
    await widget.addToInventory(product, selling);
    if (mounted) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text(t('Saved successfully'))));
    }
  });

  Future<void> recordCustomerSale(SupplierOrder order) => work(() async {
    if (widget.accounts == null || widget.recordSale == null) {
      throw const SupplierException('Sale recording is unavailable in this app session.');
    }
    await operations.refresh(order);
    final refreshed = (await journal.load()).firstWhere(
      (item) => item.identity == order.identity,
    );
    if (!refreshed.ready || refreshed.supplierId.isEmpty) {
      throw SupplierException(t('Refresh the order after supplier delivery before recording the sale.'));
    }
    if (widget.saleRecorded != null && await widget.saleRecorded!(refreshed)) {
      if (mounted) setState(() => recordedSales.add(refreshed.identity));
      return;
    }
    final availableAccounts = widget.accounts!();
    if (availableAccounts.isEmpty) {
      throw SupplierException(t('No active USD accounts are available.'));
    }
    final purchase = refreshed.purchase;
    final quantity = purchase['quantity'] as int;
    final saleTotal = parsePriceCents(refreshed.retail) * quantity;
    final supplierCost = parsePriceCents(purchase['unit_price_usdt'] as String) * quantity;
    final product = refreshed.value['product'];
    final productName = product is Map
        ? (product['name']?.toString() ?? purchase['product_id'].toString())
        : purchase['product_id'].toString();
    final accountOptions = <String, String>{
      for (final account in availableAccounts)
        '${account['id']}': '${account['name']} · ${amount(account['balance'] as int, 'USD')}',
    };
    int? accountId;
    var feeMinor = 0;
    if (!mounted) return;
    await showDialog<void>(
      context: context,
      builder: (context) => EntryDialog(
        title: t('Record customer sale'),
        description: '$productName\n${t('Quantity')}: $quantity\n'
            '${t('Sale total')}: ${formatPriceCents(saleTotal)} USD\n'
            '${t('Cost of goods sold')}: ${formatPriceCents(supplierCost)} USD',
        translate: t,
        fields: [
          Field('account', 'Choose the platform account that received payment', accountOptions.keys.first, accountOptions),
          const Field('fee', 'Payment fee', '0.00', null, false, true),
        ],
        save: (values) async {
          final fee = parsePriceCents(values['fee']!);
          if (fee > saleTotal) {
            throw SupplierException(t('Fee cannot exceed the sale total.'));
          }
          accountId = int.parse(values['account']!);
          feeMinor = fee;
        },
      ),
    );
    if (!mounted || accountId == null) return;
    final selectedAccount = availableAccounts.firstWhere(
      (account) => account['id'] == accountId,
    );
    if (!await confirm(
      'Confirm customer payment',
      '$productName\n${t('Quantity')}: $quantity\n'
      '${t('Sale total')}: ${formatPriceCents(saleTotal)} USD\n'
      '${t('Cost of goods sold')}: ${formatPriceCents(supplierCost)} USD\n'
      '${t('Payment fee')}: ${formatPriceCents(feeMinor)} USD\n'
      '${t('Credit sale proceeds to')}: ${selectedAccount['name']}\n'
      '${t('Account credit')}: ${formatPriceCents(saleTotal - feeMinor)} USD\n'
      '${t('Account balance after recording')}: ${amount((selectedAccount['balance'] as int) + saleTotal - feeMinor, 'USD')}\n\n'
      '${t('Confirm the customer payment was actually received. This records the sale and credits the selected account once.')}',
    )) {
      return;
    }
    await widget.recordSale!(refreshed, accountId!, formatPriceCents(feeMinor));
    if (mounted) {
      setState(() => recordedSales.add(refreshed.identity));
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(t('Customer sale recorded to account.'))),
      );
    }
  });

  Future<void> showDelivery(SupplierOrder order) => work(() async {
    final items = await operations.delivery(order);
    if (!mounted) return;
    await showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(t('Private delivery')),
        scrollable: true,
        content: SizedBox(
          width: 520,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                '${order.supplierId}\n${t('Share each complete unit privately with your buyer.')}',
              ),
              for (var index = 0; index < items.length; index++)
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(12),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text('${t('Unit')} ${index + 1}'),
                        Text(items[index], textDirection: TextDirection.ltr),
                        Wrap(
                          spacing: 8,
                          children: [
                            TextButton.icon(
                              onPressed: () async {
                                try {
                                  await native.invokeMethod<void>(
                                    'copySensitiveText',
                                    {'text': items[index]},
                                  );
                                } catch (_) {
                                  if (mounted) {
                                    setState(
                                      () => error = t(
                                        'Could not copy private delivery.',
                                      ),
                                    );
                                  }
                                }
                              },
                              icon: const Icon(Icons.copy),
                              label: Text(t('Copy complete unit')),
                            ),
                            TextButton.icon(
                              onPressed: () async {
                                try {
                                  final path = await native
                                      .invokeMethod<String>(
                                        'quickdigiExportDelivery',
                                        {'content': items[index]},
                                      );
                                  await native.invokeMethod<bool>('saveFile', {
                                    'path': path,
                                  });
                                } catch (_) {
                                  if (mounted) {
                                    setState(
                                      () => error = t(
                                        'Could not export delivery.',
                                      ),
                                    );
                                  }
                                }
                              },
                              icon: const Icon(Icons.download),
                              label: Text(t('Download exact unit')),
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: Text(t('Close')),
          ),
        ],
      ),
    );
  });

  Future<void> exportJournal() => work(() async {
    final path = await native.invokeMethod<String>('quickdigiExportJournal');
    await native.invokeMethod<bool>('saveFile', {'path': path});
  });
  Future<void> importJournal() => work(() async {
    final path = await native.invokeMethod<String>('pickFile', {
      'extension': 'json',
    });
    if (path == null) return;
    final file = File(path);
    if (await file.length() > 20 * 1024 * 1024) {
      throw SupplierException(t('Supplier journal is too large.'));
    }
    final value = jsonDecode(await file.readAsString()) as Map;
    if (value['version'] != 1 || value['orders'] is! List) {
      throw SupplierException(t('Invalid supplier order journal.'));
    }
    if (!await confirm(
      'Merge supplier order journal?',
      '${t('Orders')}: ${(value['orders'] as List).length}\n${t('Use keys from the same QuickDigi account. Existing records are kept. Importing never places an order.')}',
    )) {
      return;
    }
    await native.invokeMethod<int>('quickdigiImportJournal', {'path': path});
  });
  Future<void> disconnect() => work(() async {
    await native.invokeMethod<void>('quickdigiSetKey', {'key': ''});
    if (mounted) {
      setState(() {
        connected = false;
        products = [];
        wallet = null;
      });
    }
  });

  String? sellingPrice(SupplierProduct product) {
    try {
      if (parsePriceCents(markup.text) < 400) {
        throw FormatException(t('Supplier resale margin must be at least \$4 per unit.'));
      }
      return supplierSellingPrice(formatPriceCents(product.cost), markup.text);
    } on FormatException {
      return null;
    }
  }

  Widget catalog() => ListView(
    padding: const EdgeInsets.all(16),
    children: [
      if (wallet != null)
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  t('QuickDigi supplier wallet'),
                  style: const TextStyle(
                    fontSize: 18,
                    fontWeight: FontWeight.bold,
                  ),
                ),
                Text(
                  '${t('Available')}: ${wallet!['available_usdt']} USDT',
                  textDirection: TextDirection.ltr,
                ),
                Text(
                  '${t('Reserved')}: ${wallet!['reserved_usdt']} USDT',
                  textDirection: TextDirection.ltr,
                ),
                Text(
                  t(
                    'Fund this supplier wallet through QuickDigi. It is separate from your Binance receiving account.',
                  ),
                ),
              ],
            ),
          ),
        ),
      const SizedBox(height: 12),
      TextField(
        controller: markup,
        keyboardType: const TextInputType.numberWithOptions(decimal: true),
        textDirection: TextDirection.ltr,
        decoration: InputDecoration(
          labelText: t('Default markup per unit (USD)'),
          errorText: markupError,
        ),
        onChanged: (value) => setState(() {
          try {
            parsePriceCents(value);
            markupError = null;
          } on FormatException catch (error) {
            markupError = t(error.message);
          }
        }),
      ),
      const SizedBox(height: 12),
      TextField(
        decoration: InputDecoration(
          labelText: t('Search products'),
          prefixIcon: const Icon(Icons.search),
        ),
        onChanged: (value) => setState(() => search = value),
      ),
      if (products.isEmpty)
        Padding(
          padding: const EdgeInsets.all(24),
          child: Text(
            t('Connect your key and refresh to load the supplier catalog.'),
          ),
        ),
      for (final product in products.where(
        (item) => '${item.name} ${item.description}'.toLowerCase().contains(
          search.toLowerCase(),
        ),
      ))
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  product.name,
                  style: const TextStyle(
                    fontSize: 18,
                    fontWeight: FontWeight.bold,
                  ),
                ),
                Text(product.description),
                const SizedBox(height: 8),
                Text(
                  '${t('Supplier price')}: ${formatPriceCents(product.cost)} USDT',
                ),
                if (markupError == null && sellingPrice(product) != null)
                  Text('${t('Selling price')}: ${sellingPrice(product)} USD'),
                Text(
                  '${t('Stock')}: ${product.stock?.toString() ?? t('Unlimited')} · ${t('Quantity')}: ${product.minimum}–${product.maximum}',
                ),
                Text(t(product.available ? 'Available' : 'Unavailable')),
                Wrap(
                  spacing: 8,
                  children: [
                    OutlinedButton.icon(
                      onPressed:
                          busy ||
                              markupError != null ||
                              sellingPrice(product) == null
                          ? null
                          : () => importProduct(product),
                      icon: const Icon(Icons.inventory_2_outlined),
                      label: Text(t('Add to inventory')),
                    ),
                    FilledButton.icon(
                      onPressed:
                          busy ||
                              !product.available ||
                              markupError != null ||
                              sellingPrice(product) == null
                          ? null
                          : () => purchase(product),
                      icon: const Icon(Icons.shopping_bag_outlined),
                      label: Text(t('Review supplier purchase')),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
    ],
  );
  Widget orderList() => ListView(
    padding: const EdgeInsets.all(16),
    children: [
      Text(
        t(
          'Refresh the saved order after buying. A pending, failed, or review status does not authorize a replacement purchase or prove a refund.',
        ),
      ),
      if (orders.isEmpty)
        Padding(
          padding: const EdgeInsets.all(24),
          child: Text(t('No saved supplier purchases.')),
        ),
      for (final order in orders)
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                SelectableText(
                  order.supplierId.isEmpty ? order.id : order.supplierId,
                ),
                Text(
                  '${t('Status')}: ${order.status.isEmpty ? order.state : order.status}',
                ),
                Text(
                  '${order.value['commerce_status'] ?? ''} · ${order.value['fulfillment_status'] ?? ''}',
                ),
                Text('${t('Customer payment reference')}: ${order.receipt}'),
                Text(
                  '${t('Selling price')}: ${order.retail} USD × ${order.purchase['quantity']}',
                ),
                if ((order.value['last_error'] as String? ?? '').isNotEmpty)
                  Text(order.value['last_error'] as String),
                Wrap(
                  spacing: 8,
                  children: [
                    if (order.supplierId.isNotEmpty)
                      OutlinedButton.icon(
                        onPressed: busy
                            ? null
                            : () => work(() => operations.refresh(order)),
                        icon: const Icon(Icons.refresh),
                        label: Text(t('Refresh order')),
                      ),
                    if (order.supplierId.isEmpty &&
                        ['prepared', 'uncertain'].contains(order.state))
                      OutlinedButton.icon(
                        onPressed: busy
                            ? null
                            : () => work(() async {
                                if (await confirm(
                                  'Retry saved purchase?',
                                  t(
                                    'This replays the original purchase with its original identity and price. Use a key for the same supplier account.',
                                  ),
                                )) {
                                  await operations.submit(order);
                                }
                              }),
                        icon: const Icon(Icons.replay),
                        label: Text(t('Retry saved purchase')),
                      ),
                    if (order.ready)
                      FilledButton.icon(
                        onPressed: busy ? null : () => showDelivery(order),
                        icon: const Icon(Icons.lock_outline),
                        label: Text(t('Private delivery')),
                      ),
                    if (order.ready && widget.recordSale != null &&
                        !recordedSales.contains(order.identity))
                      OutlinedButton.icon(
                        onPressed: busy ? null : () => recordCustomerSale(order),
                        icon: const Icon(Icons.account_balance_wallet_outlined),
                        label: Text(t('Record sale to account')),
                      ),
                  ],
                ),
              ],
            ),
          ),
        ),
    ],
  );

  @override
  Widget build(BuildContext context) => DefaultTabController(
    length: 2,
    child: Scaffold(
      appBar: AppBar(
        title: Text(t('QuickDigi supplier')),
        actions: [
          IconButton(
            tooltip: t('Refresh supplier'),
            onPressed: busy ? null : refresh,
            icon: const Icon(Icons.refresh),
          ),
          PopupMenuButton<String>(
            enabled: !busy,
            onSelected: (value) {
              if (value == 'export') exportJournal();
              if (value == 'import') importJournal();
              if (value == 'disconnect') disconnect();
            },
            itemBuilder: (_) => [
              PopupMenuItem(
                value: 'export',
                child: Text(t('Export supplier orders')),
              ),
              PopupMenuItem(
                value: 'import',
                child: Text(t('Import supplier orders')),
              ),
              PopupMenuItem(
                value: 'disconnect',
                child: Text(t('Disconnect QuickDigi')),
              ),
            ],
          ),
        ],
        bottom: TabBar(
          tabs: [
            Tab(text: t('Supplier catalog')),
            Tab(text: t('Supplier orders')),
          ],
        ),
      ),
      body: Column(
        children: [
          if (busy) const LinearProgressIndicator(),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    t(
                      connected
                          ? 'QuickDigi key configured'
                          : 'QuickDigi not connected',
                    ),
                  ),
                ),
                TextButton(
                  onPressed: busy ? null : connect,
                  child: Text(
                    t(connected ? 'Change API key' : 'Connect QuickDigi'),
                  ),
                ),
              ],
            ),
          ),
          if (error != null)
            Padding(
              padding: const EdgeInsets.all(12),
              child: SelectableText(
                error!,
                style: const TextStyle(color: Color(0xffef9c98)),
              ),
            ),
          Expanded(
            child: AbsorbPointer(
              absorbing: busy,
              child: TabBarView(children: [catalog(), orderList()]),
            ),
          ),
        ],
      ),
    ),
  );
}
