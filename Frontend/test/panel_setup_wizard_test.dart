// SPDX-License-Identifier: Apache-2.0
import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:lalune/api/server_ssh_install.dart';
import 'package:lalune/models/panel_setup.dart';
import 'package:lalune/state/server_install_job.dart';
import 'package:lalune/widgets/panel_setup_report.dart';
import 'package:lalune/widgets/server_ssh_dialog.dart';

void main() {
  const unknown = 'private-fixture';
  String message(String state, List rows) =>
      '${panelStatusMarker}1|${jsonEncode({'job': state, 'items': rows})}';
  test('unknown and malformed messages are not component statuses', () {
    for (final m in [
      '',
      '${panelStatusMarker}9|$unknown',
      '${panelStatusMarker}1|{',
      message(unknown, []),
    ]) {
      final s = PanelSetupSnapshot.parse(m);
      expect(s.job, 'unavailable');
      expect(s.items, isEmpty);
    }
    final s = PanelSetupSnapshot.parse(
      message('running', [
        [unknown, 'done', 'active', true],
        ['MRTT', unknown, 'active', true],
        ['Soar', 'needs_setup', unknown, unknown],
        ['Soar', 'done', 'active', true],
      ]),
    );
    expect(s.items.length, 1);
    expect(s.items.single.service, 'unknown');
    expect(s.items.single.confirmed, false);
  });
  test('opens only the https origin of the verified installation target', () {
    const target = 'panel.example';
    for (final value in [
      'https://else.example',
      'https://admin:x@panel.example',
      'http://panel.example',
      'https://panel.example/?auth=x',
      'https://panel.example/#x',
      'https://panel.example/other',
      'https://panel.example:99999',
    ]) {
      expect(
        panelSetupOrigin(value, expectedHost: target),
        isNull,
        reason: value,
      );
    }
    expect(
      panelSetupOrigin(
        'https://panel.example:8443',
        expectedHost: target,
      )?.port,
      8443,
    );
  });
  testWidgets(
    'panel install entry explains the steps, allows cancelling without a connection',
    (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Builder(
              builder:
                  (ctx) => TextButton(
                    onPressed:
                        () => chooseServerForInstall(
                          ctx,
                          SshServerProtocol.panel,
                        ),
                    child: const Text('Установить LaLune Panel'),
                  ),
            ),
          ),
        ),
      );
      await tester.tap(find.text('Установить LaLune Panel'));
      await tester.pumpAndSettle();
      expect(find.text('Установка LaLune Panel'), findsOneWidget);
      expect(find.textContaining('Панель ещё в разработке.'), findsOneWidget);
      expect(
        find.textContaining('Данные провайдеров здесь не запрашиваются'),
        findsOneWidget,
      );
      expect(find.byType(TextField), findsNothing);
      await tester.tap(find.text('Отмена'));
      await tester.pumpAndSettle();
      expect(find.text('Выбрать VPS'), findsNothing);
    },
  );
  testWidgets(
    'queue, active service and owner input are distinct; no credential fields',
    (tester) async {
      final s = PanelSetupSnapshot.parse(
        message('running', [
          ['RoVS', 'queued', 'not_checked', false],
          ['MRTT', 'done', 'active', true],
          ['CSQTT', 'retained', 'present', false],
          ['Soar', 'needs_setup', 'unknown', false],
          ['ToTS', 'done', 'unknown', false],
        ]),
      );
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: SingleChildScrollView(child: PanelSetupReport(snapshot: s)),
          ),
        ),
      );
      expect(find.textContaining('ещё не результат установки'), findsOneWidget);
      expect(find.text('RoVS · В очереди'), findsOneWidget);
      expect(find.textContaining('Служба запущена'), findsOneWidget);
      expect(
        find.textContaining('Работоспособность не проверялась'),
        findsOneWidget,
      );
      expect(find.textContaining('Мастер не меняет DNS'), findsOneWidget);
      expect(find.textContaining('не подтверждена'), findsOneWidget);
      expect(find.byType(TextField), findsNothing);
      expect(find.text('Открыть веб-панель'), findsNothing);
    },
  );
  test(
    'status survives progress and completion but is cleared for next installation',
    () async {
      debugDefaultTargetPlatformOverride = TargetPlatform.linux;
      addTearDown(() => debugDefaultTargetPlatformOverride = null);
      final c = ProviderContainer();
      addTearDown(c.dispose);
      final job = c.read(serverInstallJobProvider.notifier);
      final finish = Completer<ServerInstallResult>();
      final waiting = job.run((progress) {
        job.updatePanelSetup(
          PanelSetupSnapshot.parse(
            message('running', [
              ['MRTT', 'queued', 'unknown', false],
            ]),
          ),
        );
        progress('Панель запущена', 95);
        return finish.future;
      });
      final mid = c.read(serverInstallJobProvider);
      expect(mid.panelSetup?.job, 'running');
      expect(mid.logs.join(), isNot(contains(panelStatusMarker)));
      finish.complete((
        panel: null,
        panelUser: null,
        password: null,
        tunnelPassword: null,
        updated: false,
      ));
      await waiting;
      expect(c.read(serverInstallJobProvider).panelSetup?.job, 'running');
      await job.run((_) async => (await finish.future));
      expect(c.read(serverInstallJobProvider).panelSetup, isNull);
    },
  );
}
