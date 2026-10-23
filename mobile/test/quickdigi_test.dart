import 'dart:async';
import 'dart:convert';
import 'package:flutter_test/flutter_test.dart';
import 'package:digibytes_mobile/quickdigi/client.dart';
import 'package:digibytes_mobile/quickdigi/orders.dart';

Map<String, dynamic> offer({
  String id = 'P_1',
  String cost = '0.61',
  bool available = true,
  int? stock = 25,
}) => {
  'id': id,
  'name': 'Example license',
  'description': 'Approved product description',
  'currency': 'USDT',
  'unit_price_usdt': cost,
  'price_fingerprint': List.filled(64, 'a').join(),
  'available': available,
  'stock': stock,
  'quantity_limits': {'minimum': 1, 'maximum': 24},
  'required_inputs': {
    'type': 'object',
    'properties': {},
    'additionalProperties': false,
  },
};
Map<String, dynamic> remoteOrder({
  String status = 'paid',
  bool ready = false,
}) => {
  'id': 'QD-1',
  'status': status,
  'commerce_status': status,
  'fulfillment_status': ready ? 'completed' : 'prepared',
  'currency': 'USDT',
  'total_usdt': '0.61',
  'product': {'id': 'P_1', 'quantity': 1, 'unit_price_usdt': '0.61'},
  'delivery': {'ready': ready},
};

class MemoryJournal implements SupplierJournal {
  final records = <String, Map<String, dynamic>>{};
  bool failWrites = false;
  @override
  Future<List<SupplierOrder>> load() async =>
      records.values.map(SupplierOrder.new).toList();
  @override
  Future<SupplierOrder> prepare(
    String body,
    String receipt,
    String retail,
  ) async {
    if (failWrites) throw StateError('disk write failed');
    for (final record in records.values) {
      if (record['receipt'] == receipt) {
        if (record['request_body'] != body ||
            record['retail_unit_price'] != retail) {
          throw const SupplierException('Payment already used.');
        }
        return SupplierOrder(record);
      }
    }
    final identity = 'test-order-${records.length}';
    final record = <String, dynamic>{
      'local_id': identity,
      'identity': identity,
      'request_body': body,
      'receipt': receipt,
      'retail_unit_price': retail,
      'state': 'prepared',
      'supplier_id': '',
      'delivery_ready': false,
    };
    records[identity] = record;
    return SupplierOrder(record);
  }

  @override
  Future<void> update(String id, Map<String, dynamic> patch) async {
    if (failWrites) throw StateError('disk write failed');
    records[id]!.addAll(patch);
  }
}

void main() {
  test(
    'Copied API key formatting is removed without changing secret bytes or case',
    () {
      final full =
          'qd_rk_${List.filled(24, '0').join()}.${List.filled(43, 'A').join()}';
      expect(normalizeQuickDigiKey(full), full);
      expect(normalizeQuickDigiKey('  $full\r\n'), full);
      expect(normalizeQuickDigiKey('X-API-Key: "$full"'), full);
      expect(normalizeQuickDigiKey('`X-API-Key: $full`'), full);
      expect(normalizeQuickDigiKey('\u200fX-API-Key: "$full"\u200e'), full);
    },
  );
  test('Public management IDs and incomplete secrets fail locally', () async {
    var calls = 0;
    for (final key in [
      'rk_public-id',
      'qd_rk_public-id',
      'qd_rk_public-id.',
      'qd_rk_.secret',
      'two keys',
      'key\nOther-Header: value',
    ]) {
      final client = QuickDigiClient(
        key: () async => key,
        transport: (method, path, body, headers) async {
          calls++;
          return const ApiReply(200, {});
        },
      );
      await expectLater(client.balance(), throwsA(isA<SupplierException>()));
    }
    expect(calls, 0);
  });
  test(
    'Saved formatted credentials are normalized before setting X-API-Key',
    () async {
      final full = 'qd_rk_fixture.${['Mixed', 'CASE', 'secret'].join('_')}';
      final client = QuickDigiClient(
        key: () async => '\u200fX-API-Key: "$full"\u200e',
        transport: (method, path, body, headers) async {
          expect(headers, {'X-API-Key': full});
          return const ApiReply(200, {
            'currency': 'USDT',
            'available_usdt': '1.00000000',
            'reserved_usdt': '0.00000000',
          });
        },
      );
      await client.balance();
    },
  );
  test(
    '401 explains replacement credentials and preserves a safe support reference',
    () async {
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async => const ApiReply(401, {
          'error': {
            'code': 'unauthorized',
            'request_id': 'support-401',
            'message': 'test-secret',
          },
        }),
      );
      try {
        await client.balance();
        fail('Expected unauthorized response');
      } on SupplierException catch (error) {
        expect(error.status, 401);
        expect(error.code, 'unauthorized');
        expect(error.requestId, 'support-401');
        expect('$error', contains('complete active API secret'));
        expect('$error', contains('support-401'));
        expect('$error', isNot(contains('test-secret')));
      }
    },
  );
  test(
    'An upstream request ID containing the secret is never displayed',
    () async {
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async => const ApiReply(401, {
          'error': {'code': 'unauthorized', 'request_id': 'test-secret'},
        }),
      );
      await expectLater(
        client.balance(),
        throwsA(predicate((error) => !'$error'.contains('test-secret'))),
      );
    },
  );

  test(
    'QuickDigi sends the full key in X-API-Key, not a URL or Bearer header',
    () async {
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async {
          expect(method, 'GET');
          expect(path, '/balance');
          expect(headers, {'X-API-Key': 'test-secret'});
          return const ApiReply(200, {
            'currency': 'USDT',
            'available_usdt': '10.00000001',
            'reserved_usdt': '0.00000001',
          });
        },
      );
      expect((await client.balance())['available_usdt'], '10.00000001');
    },
  );
  test(
    'Catalog follows pagination through empty filtered pages and retains unlimited stock',
    () async {
      final seen = <String>[];
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async {
          seen.add(path);
          return seen.length == 1
              ? const ApiReply(200, {'items': [], 'next_after': 10})
              : ApiReply(200, {
                  'items': [offer(stock: null)],
                  'next_after': null,
                });
        },
      );
      final items = await client.products();
      expect(seen, [
        '/products?limit=100&after=0',
        '/products?limit=100&after=10',
      ]);
      expect(items.single.stock, isNull);
      expect(items.single.cost, 61);
    },
  );
  test('Catalog rejects non-advancing cursors', () async {
    final client = QuickDigiClient(
      key: () async => 'test-secret',
      transport: (method, path, body, headers) async =>
          const ApiReply(200, {'items': [], 'next_after': 0}),
    );
    await expectLater(client.products(), throwsA(isA<SupplierException>()));
  });
  test('Product limits, two-decimal USDT and empty inputs are enforced', () {
    final product = SupplierProduct.fromJson(offer());
    expect(product.purchaseBody(2)['inputs'], isEmpty);
    expect(product.purchaseBody(2)['unit_price_usdt'], '0.61');
    expect(() => product.purchaseBody(25), throwsA(isA<SupplierException>()));
    expect(() => product.purchaseBody(0), throwsA(isA<SupplierException>()));
    expect(
      () => SupplierProduct.fromJson(offer(cost: '15.00')).purchaseBody(1),
      throwsA(isA<SupplierException>()),
    );
    expect(
      SupplierProduct.fromJson(
        offer(cost: '14.99'),
      ).purchaseBody(1)['unit_price_usdt'],
      '14.99',
    );
    expect(
      () => SupplierProduct.fromJson(offer(available: false)).purchaseBody(1),
      throwsA(isA<SupplierException>()),
    );
    expect(
      () => SupplierProduct.fromJson({...offer(), 'unit_price_usdt': 0.61}),
      throwsA(isA<SupplierException>()),
    );
    expect(
      () => SupplierProduct.fromJson({
        ...offer(),
        'required_inputs': {
          'properties': {'email': {}},
          'required': ['email'],
        },
      }),
      throwsA(isA<SupplierException>()),
    );
  });
  test(
    'Readiness is unauthenticated and disabled purchasing fails closed',
    () async {
      final client = QuickDigiClient(
        key: () async => throw StateError('Must not read key'),
        transport: (method, path, body, headers) async {
          expect(path, '/health/ready');
          expect(headers, isEmpty);
          return const ApiReply(200, {
            'status': 'ready',
            'purchasing_enabled': false,
          });
        },
      );
      await expectLater(client.ready(), throwsA(isA<SupplierException>()));
    },
  );
  test(
    '429 blocks immediate retries and upstream text is never reflected',
    () async {
      var time = DateTime.utc(2026, 10, 23, 12);
      var calls = 0;
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        now: () => time,
        transport: (method, path, body, headers) async {
          calls++;
          return const ApiReply(429, {
            'error': {
              'code': 'rate_limited',
              'request_id': 'request-1',
              'message': 'test-secret',
            },
          });
        },
      );
      await expectLater(
        client.balance(),
        throwsA(
          predicate(
            (e) =>
                '$e'.contains('rate_limited') && !'$e'.contains('test-secret'),
          ),
        ),
      );
      await expectLater(client.balance(), throwsA(isA<SupplierException>()));
      expect(calls, 1);
      time = time.add(const Duration(seconds: 62));
      await expectLater(client.balance(), throwsA(isA<SupplierException>()));
      expect(calls, 2);
    },
  );
  test(
    'Purchase is durable before sending; timeout replay preserves original key and body',
    () async {
      final journal = MemoryJournal();
      final bodies = <String>[];
      final identities = <String>[];
      var fail = true;
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async {
          expect(journal.records.length, 1);
          expect(journal.records.values.single['state'], 'uncertain');
          expect(path, '/orders');
          bodies.add(jsonEncode(body));
          identities.add(headers['Idempotency-Key']!);
          if (fail) throw TimeoutException('response lost');
          return ApiReply(202, {'order': remoteOrder()});
        },
      );
      await expectLater(
        SupplierOrders(client, journal).buy(
          SupplierProduct.fromJson(offer()),
          1,
          'customer-receipt-1',
          '4.61',
        ),
        throwsA(isA<TimeoutException>()),
      );
      final saved = (await journal.load()).single;
      expect(saved.state, 'uncertain');
      fail = false;
      // A fresh coordinator simulates reopening the screen after a crash.
      await SupplierOrders(client, journal).submit(saved);
      expect(bodies[0], bodies[1]);
      expect(bodies[0], saved.body);
      expect(identities[0], identities[1]);
      expect((await journal.load()).single.supplierId, 'QD-1');
      expect((await journal.load()).single.ready, isFalse);
    },
  );
  test(
    'An existing customer payment cannot silently become a different purchase',
    () async {
      final journal = MemoryJournal();
      await journal.prepare(
        jsonEncode(SupplierProduct.fromJson(offer()).purchaseBody(1)),
        'receipt-1',
        '4.61',
      );
      var calls = 0;
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async {
          calls++;
          return ApiReply(202, {'order': remoteOrder()});
        },
      );
      final changed = SupplierProduct.fromJson(offer(cost: '0.62'));
      await expectLater(
        SupplierOrders(client, journal).buy(changed, 1, 'receipt-1', '4.62'),
        throwsA(isA<SupplierException>()),
      );
      expect(calls, 0);
    },
  );
  test(
    'Failure to save purchase intent prevents the financial request',
    () async {
      final journal = MemoryJournal()..failWrites = true;
      var calls = 0;
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async {
          calls++;
          return ApiReply(202, {'order': remoteOrder()});
        },
      );
      await expectLater(
        SupplierOrders(
          client,
          journal,
        ).buy(SupplierProduct.fromJson(offer()), 1, 'receipt', '4.61'),
        throwsStateError,
      );
      expect(calls, 0);
    },
  );
  test(
    'Known orders use GET even when failed; no automatic replacement purchase or refund',
    () async {
      final journal = MemoryJournal();
      final draft = await journal.prepare(
        jsonEncode(SupplierProduct.fromJson(offer()).purchaseBody(1)),
        'receipt',
        '4.61',
      );
      await journal.update(draft.id, {
        'state': 'accepted',
        'supplier_id': 'QD-1',
      });
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async {
          expect(method, 'GET');
          expect(path, '/orders/QD-1');
          return ApiReply(200, remoteOrder(status: 'failed'));
        },
      );
      await SupplierOrders(
        client,
        journal,
      ).submit((await journal.load()).single);
      expect((await journal.load()).single.status, 'failed');
      expect(journal.records.length, 1);
    },
  );
  test('Delivery preserves complete opaque strings and whitespace', () async {
    const item = '  {"delivery":"opaque|value"}\r\n\tunchanged  ';
    final journal = MemoryJournal();
    final record = await journal.prepare(
      jsonEncode(SupplierProduct.fromJson(offer()).purchaseBody(1)),
      'receipt',
      '4.61',
    );
    await journal.update(record.id, {
      'state': 'accepted',
      'supplier_id': 'QD-1',
      'delivery_ready': true,
    });
    final client = QuickDigiClient(
      key: () async => 'test-secret',
      transport: (method, path, body, headers) async {
        expect(method, 'GET');
        expect(path, '/orders/QD-1/delivery');
        return const ApiReply(200, {
          'order_id': 'QD-1',
          'items': [item],
        });
      },
    );
    expect(
      await SupplierOrders(
        client,
        journal,
      ).delivery((await journal.load()).single),
      [item],
    );
    expect(journal.records.values.single.containsKey('items'), isFalse);
  });
  test(
    'An unrelated supplier order or mismatched charge is not accepted',
    () async {
      final journal = MemoryJournal();
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async => ApiReply(202, {
          'order': {...remoteOrder(), 'total_usdt': '9.99'},
        }),
      );
      await expectLater(
        SupplierOrders(
          client,
          journal,
        ).buy(SupplierProduct.fromJson(offer()), 1, 'receipt', '4.61'),
        throwsA(isA<SupplierException>()),
      );
      expect((await journal.load()).single.supplierId, isEmpty);
      expect((await journal.load()).single.state, 'uncertain');
    },
  );
}
