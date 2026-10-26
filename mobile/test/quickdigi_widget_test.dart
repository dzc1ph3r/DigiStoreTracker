import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:digibytes_mobile/quickdigi/client.dart';
import 'package:digibytes_mobile/quickdigi/screen.dart';
import 'package:digibytes_mobile/quickdigi/translations.dart';
import 'quickdigi_test.dart' show offer, remoteOrder, MemoryJournal;

Future<void> tick(WidgetTester tester) async {
  // A purchase keeps its busy indicator active while a confirmation dialog is open.
  for (var frame = 0; frame < 3; frame++) {
    await tester.pump(const Duration(milliseconds: 200));
  }
}

void main() {
  const native = MethodChannel('digibytes/native');
  TestWidgetsFlutterBinding.ensureInitialized();
  setUp(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(native, (call) async {
          if (call.method == 'quickdigiGetKey') return 'test-secret';
          return null;
        });
  });
  tearDown(
    () => TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(native, null),
  );

  testWidgets(
    'Private delivery uses the sensitive clipboard channel without changing the unit',
    (tester) async {
      const unit = ' user | password | inner|payload\n\tآخر ';
      String? copied;
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(native, (call) async {
            if (call.method == 'quickdigiGetKey') return 'test-secret';
            if (call.method == 'copySensitiveText') {
              copied = (call.arguments as Map)['text'] as String;
            }
            return null;
          });
      final journal = MemoryJournal();
      final record = await journal.prepare(
        jsonEncode(SupplierProduct.fromJson(offer()).purchaseBody(1)),
        'receipt-private',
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
            'items': [unit],
          });
        },
      );
      await tester.pumpWidget(
        MaterialApp(
          home: QuickDigiScreen(
            translate: (text) => text,
            client: client,
            journal: journal,
            addToInventory: (_, _) async {},
          ),
        ),
      );
      await tick(tester);
      await tester.tap(find.text('Supplier orders'));
      await tick(tester);
      await tester.ensureVisible(find.text('Private delivery'));
      await tick(tester);
      await tester.tap(find.text('Private delivery'));
      await tick(tester);
      await tester.ensureVisible(find.text('Copy complete unit'));
      await tick(tester);
      await tester.tap(find.text('Copy complete unit'));
      await tick(tester);
      expect(copied, unit);
      expect(tester.takeException(), isNull);
      await tester.tap(find.text('Close'));
      await tick(tester);
    },
  );

  testWidgets(
    'Supplier catalog loads with markup and Arabic phone layout without purchases',
    (tester) async {
      tester.view.physicalSize = const Size(360, 800);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final requests = <String>[];
      final journal = MemoryJournal();
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async {
          requests.add('$method $path');
          if (path == '/balance') {
            return const ApiReply(200, {
              'currency': 'USDT',
              'available_usdt': '10.00000001',
              'reserved_usdt': '0.00000000',
            });
          }
          return ApiReply(200, {
            'items': [offer()],
            'next_after': null,
          });
        },
      );
      await tester.pumpWidget(
        MaterialApp(
          home: Directionality(
            textDirection: TextDirection.rtl,
            child: QuickDigiScreen(
              translate: (key) => quickDigiArabic[key] ?? key,
              client: client,
              journal: journal,
              addToInventory: (_, _) async {},
            ),
          ),
        ),
      );
      await tick(tester);
      await tester.tap(find.byTooltip(quickDigiArabic['Refresh supplier']!));
      await tick(tester);
      expect(find.text('Example license'), findsOneWidget);
      // Supplier cost is USDT, while DigiBytes tracks the configured resale
      // price in USD using its 1:1 USDT proxy.
      expect(find.textContaining('4.61 USD'), findsOneWidget);
      expect(find.textContaining('10.00000001 USDT'), findsOneWidget);
      expect(requests, ['GET /balance', 'GET /products?limit=100&after=0']);
      expect(journal.records, isEmpty);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Opening and cancelling a supplier purchase never places a paid request',
    (tester) async {
      var posts = 0;
      final journal = MemoryJournal();
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async {
          if (method == 'POST') posts++;
          if (path == '/health/ready') {
            return const ApiReply(200, {
              'status': 'ready',
              'purchasing_enabled': true,
            });
          }
          if (path == '/products/P_1') return ApiReply(200, offer());
          if (path == '/balance') {
            return const ApiReply(200, {
              'currency': 'USDT',
              'available_usdt': '10.00000000',
              'reserved_usdt': '0.00000000',
            });
          }
          return ApiReply(200, {
            'items': [offer()],
            'next_after': null,
          });
        },
      );
      await tester.pumpWidget(
        MaterialApp(
          home: QuickDigiScreen(
            translate: (key) => key,
            client: client,
            journal: journal,
            addToInventory: (_, _) async {},
          ),
        ),
      );
      await tick(tester);
      await tester.tap(find.byTooltip('Refresh supplier'));
      await tick(tester);
      await tester.ensureVisible(find.text('Review supplier purchase'));
      await tick(tester);
      await tester.tap(find.text('Review supplier purchase'));
      await tick(tester);
      await tester.tap(find.text('Save changes'));
      await tick(tester);
      expect(
        find.textContaining('Verify the customer payment before buying'),
        findsOneWidget,
      );
      expect(posts, 0);
      expect(journal.records, isEmpty);
      await tester.tap(find.text('Cancel'));
      await tick(tester);
      expect(find.byType(AlertDialog), findsNothing);
      expect(posts, 0);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Confirmed supplier purchase saves one intent and displays pending order',
    (tester) async {
      var posts = 0;
      final journal = MemoryJournal();
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async {
          if (path == '/health/ready') {
            return const ApiReply(200, {
              'status': 'ready',
              'purchasing_enabled': true,
            });
          }
          if (path == '/products/P_1') return ApiReply(200, offer());
          if (path == '/balance') {
            return const ApiReply(200, {
              'currency': 'USDT',
              'available_usdt': '10.00000000',
              'reserved_usdt': '0.00000000',
            });
          }
          if (path == '/orders') {
            posts++;
            expect(journal.records.length, 1);
            return ApiReply(202, {'order': remoteOrder()});
          }
          return ApiReply(200, {
            'items': [offer()],
            'next_after': null,
          });
        },
      );
      await tester.pumpWidget(
        MaterialApp(
          home: QuickDigiScreen(
            translate: (key) => key,
            client: client,
            journal: journal,
            addToInventory: (_, _) async {},
          ),
        ),
      );
      await tick(tester);
      await tester.tap(find.byTooltip('Refresh supplier'));
      await tick(tester);
      await tester.ensureVisible(find.text('Review supplier purchase'));
      await tick(tester);
      await tester.tap(find.text('Review supplier purchase'));
      await tick(tester);
      await tester.enterText(
        find.byKey(const Key('field-receipt')),
        'transaction-123',
      );
      await tester.ensureVisible(find.byType(DropdownButtonFormField<String>));
      await tick(tester);
      await tester.tap(find.byType(DropdownButtonFormField<String>));
      await tick(tester);
      await tester.tap(find.text('Yes, I verified the full payment').last);
      await tick(tester);
      await tester.tap(find.text('Save changes'));
      await tick(tester);
      expect(find.text('Confirm paid supplier purchase'), findsOneWidget);
      expect(posts, 0);
      await tester.tap(find.text('Confirm'));
      await tick(tester);
      expect(posts, 1);
      expect(journal.records.length, 1);
      await tester.tap(find.text('Supplier orders'));
      await tick(tester);
      expect(find.text('QD-1'), findsOneWidget);
      expect(find.textContaining('Status: paid'), findsOneWidget);
      expect(find.text('Private delivery'), findsNothing);
      final request =
          jsonDecode(journal.records.values.single['request_body'] as String)
              as Map;
      expect(request['unit_price_usdt'], '0.61');
      expect(journal.records.values.single['retail_unit_price'], '4.61');
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'A changed quote requires renewed buyer confirmation before any paid request',
    (tester) async {
      var quotes = 0, posts = 0;
      final journal = MemoryJournal();
      final client = QuickDigiClient(
        key: () async => 'test-secret',
        transport: (method, path, body, headers) async {
          if (method == 'POST') posts++;
          if (path == '/health/ready') {
            return const ApiReply(200, {
              'status': 'ready',
              'purchasing_enabled': true,
            });
          }
          if (path == '/products/P_1') {
            quotes++;
            return ApiReply(200, offer(cost: quotes == 1 ? '0.61' : '0.62'));
          }
          if (path == '/balance') {
            return const ApiReply(200, {
              'currency': 'USDT',
              'available_usdt': '10.00000000',
              'reserved_usdt': '0.00000000',
            });
          }
          return ApiReply(200, {
            'items': [offer()],
            'next_after': null,
          });
        },
      );
      await tester.pumpWidget(
        MaterialApp(
          home: QuickDigiScreen(
            translate: (key) => key,
            client: client,
            journal: journal,
            addToInventory: (_, _) async {},
          ),
        ),
      );
      await tick(tester);
      await tester.tap(find.byTooltip('Refresh supplier'));
      await tick(tester);
      await tester.ensureVisible(find.text('Review supplier purchase'));
      await tick(tester);
      await tester.tap(find.text('Review supplier purchase'));
      await tick(tester);
      await tester.ensureVisible(find.byKey(const Key('field-receipt')));
      await tick(tester);
      await tester.enterText(
        find.byKey(const Key('field-receipt')),
        'transaction-changed',
      );
      await tester.ensureVisible(find.byType(DropdownButtonFormField<String>));
      await tick(tester);
      await tester.tap(find.byType(DropdownButtonFormField<String>));
      await tick(tester);
      await tester.tap(find.text('Yes, I verified the full payment').last);
      await tick(tester);
      await tester.tap(find.text('Save changes'));
      await tick(tester);
      expect(
        find.textContaining('The supplier quote changed.'),
        findsOneWidget,
      );
      expect(find.text('Confirm paid supplier purchase'), findsNothing);
      expect(posts, 0);
      expect(journal.records, isEmpty);
      await tester.tap(find.text('Cancel'));
      await tick(tester);
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'Connection rejects a key ID, explains 401, and saves only a validated full secret',
    (tester) async {
      tester.view.physicalSize = const Size(360, 800);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final full =
          'qd_rk_${List.filled(24, '0').join()}.${List.filled(43, 'A').join()}';
      String? saved;
      var requests = 0, saves = 0;
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(native, (call) async {
            if (call.method == 'quickdigiGetKey') return saved;
            if (call.method == 'quickdigiSetKey') {
              saved = (call.arguments as Map)['key'] as String;
              saves++;
            }
            return null;
          });
      final client = QuickDigiClient(
        key: () async => saved,
        transport: (method, path, body, headers) async {
          requests++;
          expect(method, 'GET');
          expect(path, '/balance');
          if (headers['X-API-Key'] != full) {
            return const ApiReply(401, {
              'error': {'code': 'unauthorized', 'request_id': 'support-401'},
            });
          }
          return const ApiReply(200, {
            'currency': 'USDT',
            'available_usdt': '10.00000000',
            'reserved_usdt': '0.00000000',
          });
        },
      );
      await tester.pumpWidget(
        MaterialApp(
          home: QuickDigiScreen(
            translate: (key) => key,
            client: client,
            journal: MemoryJournal(),
            addToInventory: (_, _) async {},
          ),
        ),
      );
      await tick(tester);
      await tester.tap(find.text('Connect QuickDigi'));
      await tick(tester);
      final field = find.byKey(const Key('field-key'));
      expect(tester.widget<TextField>(field).obscureText, isTrue);
      await tester.enterText(field, 'qd_rk_public-id');
      await tester.tap(find.text('Save changes'));
      await tick(tester);
      expect(find.textContaining('This is a public key ID'), findsOneWidget);
      expect(requests, 0);
      expect(saves, 0);
      await tester.enterText(field, 'qd_rk_public-id.invalid-secret');
      await tester.tap(find.text('Save changes'));
      await tick(tester);
      expect(
        find.textContaining('QuickDigi rejected this key (401)'),
        findsOneWidget,
      );
      expect(find.textContaining('support-401'), findsOneWidget);
      expect(find.byType(AlertDialog), findsOneWidget);
      expect(saves, 0);
      await tester.enterText(field, '\u200fX-API-Key: "$full"\u200e');
      await tester.tap(find.text('Save changes'));
      await tick(tester);
      expect(find.byType(AlertDialog), findsNothing);
      expect(saved, full);
      expect(saves, 1);
      expect(requests, 2);
      expect(find.text('QuickDigi key configured'), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );
}
