import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:digibytes_mobile/main.dart';
import 'package:digibytes_mobile/merchant.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('digibytes/native');
  late Map<String, dynamic> state;
  late List<Map<String, dynamic>> requests;

  setUp(() {
    state =
        jsonDecode(File('test/fixtures/snapshot.json').readAsStringSync())
            as Map<String, dynamic>;
    requests = [];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method != 'backend') return null;
          final request =
              jsonDecode(call.arguments as String) as Map<String, dynamic>;
          requests.add(request);
          final values = request['data'] as Map;
          if (request['action'] == 'setting') {
            state[values['key'] as String] = values['value'];
          }
          if (request['action'] == 'balance') {
            if (values['amount'] == 'bad') {
              return jsonEncode({
                'ok': false,
                'error': 'Enter a valid amount.',
              });
            }
            (state['accounts'] as List).first['balance'] = 12345;
          }
          return jsonEncode({'ok': true, 'data': state});
        });
  });
  tearDown(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, null);
  });

  testWidgets('Phone dashboard and inventory render without overflow', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(const DigiBytesApp());
    await tester.pumpAndSettle();
    expect(find.text('Your store, at a glance.'), findsOneWidget);
    expect(tester.takeException(), isNull);
    await tester.tap(find.byTooltip('Navigate'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Inventory').last);
    await tester.pumpAndSettle();
    expect(find.text('Game license'), findsOneWidget);
    expect(find.text('One device'), findsOneWidget);
    expect(find.text('How to purchase: Send your email'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'Balance validation preserves dialog and successful edit refreshes',
    (tester) async {
      await tester.pumpWidget(const DigiBytesApp());
      await tester.pumpAndSettle();
      await tester.tap(find.byTooltip('Navigate'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Accounts').last);
      await tester.pumpAndSettle();
      await tester.tap(find.text('Edit balance').first);
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextField).first, 'bad');
      await tester.tap(find.text('Save changes'));
      await tester.pumpAndSettle();
      expect(find.byType(AlertDialog), findsOneWidget);
      expect(find.textContaining('Enter a valid amount.'), findsOneWidget);
      await tester.enterText(find.byType(TextField).first, '123.45');
      await tester.tap(find.text('Save changes'));
      await tester.pumpAndSettle();
      expect(find.byType(AlertDialog), findsNothing);
      // The updated value appears in both the aggregate USD total and the
      // individual account balance.
      expect(find.text('123.45 USD'), findsNWidgets(2));
      expect(requests.where((r) => r['action'] == 'balance').length, 2);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('Arabic toggles persistent language and right-to-left layout', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(const DigiBytesApp());
    await tester.pumpAndSettle();
    await tester.tap(find.byIcon(Icons.language));
    await tester.pumpAndSettle();
    expect(state['language'], 'ar');
    final context = tester.element(find.byIcon(Icons.keyboard_arrow_down));
    expect(Directionality.of(context), TextDirection.rtl);
    final translations = state['translations'] as Map;
    await tester.tap(find.byIcon(Icons.keyboard_arrow_down));
    await tester.pumpAndSettle();
    expect(find.text(translations['Inventory'] as String), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
  testWidgets(
    'Supplier markup previews exact prices and saves through existing accounting',
    (tester) async {
      await tester.pumpWidget(const DigiBytesApp());
      await tester.pumpAndSettle();
      await tester.tap(find.text('Add product').first);
      await tester.pumpAndSettle();
      await tester.enterText(
        find.byKey(const Key('field-name')),
        'Supplier item',
      );
      await tester.ensureVisible(find.byKey(const Key('field-cost')));
      await tester.enterText(find.byKey(const Key('field-cost')), '5.99');
      expect(
        tester
            .widget<TextField>(find.byKey(const Key('field-price')))
            .controller!
            .text,
        '0.00',
      );
      expect(
        tester
            .widget<TextField>(find.byKey(const Key('supplier-markup')))
            .controller!
            .text,
        '4.00',
      );
      await tester.ensureVisible(find.text('Apply supplier price + markup'));
      await tester.tap(find.text('Apply supplier price + markup'));
      await tester.pumpAndSettle();
      expect(
        tester
            .widget<TextField>(find.byKey(const Key('field-price')))
            .controller!
            .text,
        '9.99',
      );
      expect(requests.where((r) => r['action'] == 'save_product'), isEmpty);
      await tester.ensureVisible(find.byKey(const Key('supplier-markup')));
      await tester.enterText(find.byKey(const Key('supplier-markup')), '3.01');
      await tester.ensureVisible(find.text('Apply supplier price + markup'));
      await tester.tap(find.text('Apply supplier price + markup'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Save changes'));
      await tester.pumpAndSettle();
      final saved =
          requests.singleWhere((r) => r['action'] == 'save_product')['data']
              as Map;
      expect(saved['cost'], '5.99');
      expect(saved['price'], '9.00');
      expect(find.byType(AlertDialog), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Receiving details copy the exact destination without crediting a balance',
    (tester) async {
      String? copied;
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(SystemChannels.platform, (call) async {
            if (call.method == 'Clipboard.setData') {
              copied = (call.arguments as Map)['text'] as String;
            }
            return null;
          });
      addTearDown(
        () => TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
            .setMockMethodCallHandler(SystemChannels.platform, null),
      );
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: ReceivingDetailsCard(
              translate: (text) => text,
              notify: (_) {},
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.text(merchantBep20Address), findsOneWidget);
      expect(find.text(merchantBinanceId), findsOneWidget);
      await tester.tap(find.text('Copy BEP20 address'));
      await tester.pumpAndSettle();
      expect(copied, merchantBep20Address);
      await tester.tap(find.text('Copy Binance ID'));
      await tester.pumpAndSettle();
      expect(copied, merchantBinanceId);
      expect(requests, isEmpty);
      expect(tester.takeException(), isNull);
    },
  );
}
