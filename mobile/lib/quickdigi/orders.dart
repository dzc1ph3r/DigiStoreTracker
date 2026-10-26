import 'dart:convert';
import 'package:flutter/services.dart';
import 'client.dart';

class SupplierOrder {
  final Map<String, dynamic> value;
  SupplierOrder(Map<String, dynamic> value) : value = Map.unmodifiable(value);
  String get id => value['local_id'] as String;
  String get identity => value['identity'] as String;
  String get body => value['request_body'] as String;
  String get supplierId => value['supplier_id'] as String? ?? '';
  String get state => value['state'] as String;
  String get status => value['status'] as String? ?? '';
  String get receipt => value['receipt'] as String;
  bool get ready => value['delivery_ready'] == true;
  String get retail => value['retail_unit_price'] as String;
  Map<String, dynamic> get purchase =>
      Map<String, dynamic>.from(jsonDecode(body) as Map);
}

abstract class SupplierJournal {
  Future<List<SupplierOrder>> load();
  Future<SupplierOrder> prepare(String body, String receipt, String retail);
  Future<void> update(String id, Map<String, dynamic> patch);
}

class NativeSupplierJournal implements SupplierJournal {
  static const channel = MethodChannel('digibytes/native');
  @override
  Future<List<SupplierOrder>> load() async {
    final json = await channel.invokeMethod<String>('quickdigiLoadOrders');
    return (jsonDecode(json!) as List)
        .map((item) => SupplierOrder(Map<String, dynamic>.from(item as Map)))
        .toList()
        .reversed
        .toList();
  }

  @override
  Future<SupplierOrder> prepare(
    String body,
    String receipt,
    String retail,
  ) async {
    final json = await channel.invokeMethod<String>('quickdigiPrepare', {
      'body': body,
      'receipt': receipt,
      'retail': retail,
    });
    return SupplierOrder(Map<String, dynamic>.from(jsonDecode(json!) as Map));
  }

  @override
  Future<void> update(String id, Map<String, dynamic> patch) =>
      channel.invokeMethod<void>('quickdigiUpdateOrder', {
        'id': id,
        'patch': jsonEncode(patch),
      });
}

class SupplierOrders {
  final QuickDigiClient client;
  final SupplierJournal journal;
  bool submitting = false;
  SupplierOrders(this.client, this.journal);

  Future<void> buy(
    SupplierProduct product,
    int quantity,
    String receipt,
    String retail,
  ) async {
    if (receipt.trim().isEmpty) {
      throw const SupplierException(
        'Enter the verified customer payment reference.',
      );
    }
    // The caller displays this exact quote and obtains payment/price confirmation.
    final body = jsonEncode(product.purchaseBody(quantity));
    final record = await journal.prepare(body, receipt.trim(), retail);
    await submit(record);
  }

  Future<void> submit(SupplierOrder record) async {
    if (submitting) {
      throw const SupplierException(
        'A supplier purchase is already in progress.',
      );
    }
    if (record.supplierId.isNotEmpty) {
      await refresh(
        record,
      ); // Existing accepted identity is read, never purchased again.
      return;
    }
    if (record.state != 'prepared' && record.state != 'uncertain') {
      throw const SupplierException('Inspect the saved order before retrying.');
    }
    submitting = true;
    try {
      await journal.update(record.id, {'state': 'uncertain', 'last_error': ''});
      final response = await client.purchase(record.body, record.identity);
      if (response['order'] is! Map) {
        throw const SupplierException(
          'Purchase response is incomplete. Retry the saved purchase identity.',
        );
      }
      await saveResponse(
        record,
        Map<String, dynamic>.from(response['order'] as Map),
      );
    } catch (error) {
      // Persist unknown outcomes; never generate a replacement identity after a timeout.
      await journal.update(record.id, {
        'state': 'uncertain',
        'last_error': error is SupplierException
            ? error.toString()
            : 'Purchase outcome is uncertain. Read or retry the saved order.',
      });
      rethrow;
    } finally {
      submitting = false;
    }
  }

  Future<void> saveResponse(
    SupplierOrder record,
    Map<String, dynamic> remote,
  ) async {
    final id = remote['id'];
    final product = remote['product'];
    final original = record.purchase;
    final total = remote['total_usdt'];
    final totalPattern = RegExp(r'^(\d+)\.(\d{2})0{0,6}$');
    final match = total is String ? totalPattern.firstMatch(total) : null;
    final expected =
        supplierPrice(original['unit_price_usdt']) *
        (original['quantity'] as int);
    final actual = match == null
        ? null
        : int.tryParse('${match.group(1)}${match.group(2)}');
    if (id is! String ||
        id.isEmpty ||
        (record.supplierId.isNotEmpty && record.supplierId != id) ||
        remote['currency'] != 'USDT' ||
        actual != expected ||
        remote['status'] is! String ||
        product is! Map ||
        product['id'] != original['product_id'] ||
        product['quantity'] != original['quantity'] ||
        product['unit_price_usdt'] != original['unit_price_usdt'] ||
        remote['delivery'] is! Map) {
      throw const SupplierException(
        'Supplier order does not match the saved purchase. Keep the original identity for reconciliation.',
      );
    }
    await journal.update(record.id, {
      'state': 'accepted',
      'supplier_id': id,
      'status': remote['status'],
      'commerce_status': remote['commerce_status'] ?? '',
      'fulfillment_status': remote['fulfillment_status'] ?? '',
      'delivery_ready': (remote['delivery'] as Map)['ready'] == true,
      'last_error': '',
    });
  }

  Future<void> refresh(SupplierOrder record) async {
    if (record.supplierId.isEmpty) {
      throw const SupplierException(
        'Retry this saved purchase to recover its supplier order ID.',
      );
    }
    await saveResponse(record, await client.order(record.supplierId));
  }

  Future<List<String>> delivery(SupplierOrder record) async {
    if (!record.ready || record.supplierId.isEmpty) {
      throw const SupplierException(
        'Delivery is not ready. Refresh this order first.',
      );
    }
    final value = await client.delivery(record.supplierId);
    // Each entry is an opaque complete unit, including whitespace and internal pipes.
    return List<String>.from(value['items'] as List);
  }
}
