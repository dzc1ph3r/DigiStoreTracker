import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:digibytes_mobile/main.dart';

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
      expect(find.text('123.45 USD'), findsOneWidget);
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
    final context = tester.element(find.byType(NavigationBar));
    expect(Directionality.of(context), TextDirection.rtl);
    final translations = state['translations'] as Map;
    expect(find.text(translations['Inventory'] as String), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
