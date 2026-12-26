// SPDX-License-Identifier: Apache-2.0
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:lalune/api/api_client.dart';
import 'package:lalune/models/routing_rules.dart';
import 'package:lalune/models/settings.dart';
import 'package:lalune/pages/settings_page.dart';
import 'package:lalune/state/providers.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  testWidgets(
    'routing import validates before changing UI; confirm, save and export',
    (tester) async {
      SharedPreferences.setMockInitialValues({});
      tester.view.physicalSize = const Size(800, 1400);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      var stored = Settings(
        ipRoutingMode: 'blacklist',
        ipRoutingIps: '192.0.2.1',
        iosRoutingDomains: 'before.example',
        password: 'fixture-only',
        vkHashes: 'fixture-hashes',
      ).toJson();
      var saves = 0;
      var invalid = true;
      RoutingRules? exported;
      final client = MockClient((request) async {
        if (request.url.path == '/settings' && request.method != 'GET') {
          stored = jsonDecode(request.body) as Map<String, dynamic>;
          saves++;
        }
        return http.Response(switch (request.url.path) {
          '/settings' => jsonEncode(stored),
          '/configs' => '[{"id":11,"protocol":"CSQTT","name":"Fixture","password":"fixture-only"}]',
          '/configs/selected' => '{"id":11}',
          '/vk/token/state' => '{"hasToken":false}',
          _ => '{"ok":true}',
        }, 200);
      });
      addTearDown(client.close);
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            apiClientProvider.overrideWithValue(ApiClient(httpClient: client)),
          ],
          child: MaterialApp(
            home: Scaffold(
              body: SettingsPage(
                routingImport: () async {
                  if (invalid) {
                    return RoutingRules.decode('{"broken":true}');
                  }
                  return RoutingRules.fromFields(
                    ipMode: 'whitelist',
                    ipText: '198.51.100.0/24',
                    domainText: 'after.example',
                  );
                },
                routingExport: (rules) async {
                  exported = rules;
                  return true;
                },
              ),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      final list = find.byType(Scrollable).first;
      final importButton = find.byKey(const ValueKey('routing-import'));
      await tester.scrollUntilVisible(importButton, 220, scrollable: list);
      await tester.tap(importButton);
      await tester.pumpAndSettle();
      expect(saves, 0);
      expect(find.text('192.0.2.1'), findsOneWidget);
      await tester.pump(const Duration(seconds: 3));

      invalid = false;
      await tester.tap(importButton);
      await tester.pumpAndSettle();
      expect(find.text('Импортировать правила?'), findsOneWidget);
      await tester.tap(find.text('Отмена'));
      await tester.pumpAndSettle();
      expect(find.text('192.0.2.1'), findsOneWidget);
      expect(saves, 0);

      await tester.tap(importButton);
      await tester.pumpAndSettle();
      await tester.tap(find.text('Импортировать'));
      await tester.pumpAndSettle();
      expect(find.text('198.51.100.0/24'), findsOneWidget);
      expect(saves, 0); // explicitly staged, not written before user Save.
      final exportButton = find.byKey(const ValueKey('routing-export'));
      await tester.tap(exportButton);
      await tester.pumpAndSettle();
      expect(exported?.ipMode, 'whitelist');
      expect(exported?.iosDomains, ['after.example']);
      expect(exported?.encode(), isNot(contains('fixture-only')));

      final save = find.text('Сохранить настройки');
      await tester.scrollUntilVisible(save, 280, scrollable: list);
      await tester.tap(save);
      await tester.pumpAndSettle();
      expect(saves, 1);
      expect(stored['ipRoutingMode'], 'whitelist');
      expect(stored['ipRoutingIps'], '198.51.100.0/24');
      expect(stored['iosRoutingDomains'], 'after.example');
      expect(stored['password'], 'fixture-only');
      expect(stored['vkHashes'], 'fixture-hashes');
      expect(tester.takeException(), isNull);
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      await tester.pumpWidget(const SizedBox.shrink());
    },
    variant: TargetPlatformVariant({TargetPlatform.iOS}),
  );
}
