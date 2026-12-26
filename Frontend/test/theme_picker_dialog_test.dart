// SPDX-License-Identifier: Apache-2.0

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:lalune/theme/app_theme.dart';
import 'package:lalune/theme/seasonal_theme.dart';
import 'package:lalune/widgets/glass_dialog.dart';
import 'package:lalune/widgets/theme_picker_button.dart';

void main() {
  testWidgets('theme dialog uses the shared glass modal and cancels cleanly', (
    tester,
  ) async {
    var selectionCount = 0;
    await tester.pumpWidget(
      SeasonalTheme(
        season: LaLuneSeason.classic,
        pack: null,
        changing: false,
        onSelect: (_) async {
          selectionCount++;
          return true;
        },
        child: MaterialApp(
          theme: buildAppTheme(),
          home: const Scaffold(body: Center(child: ThemePickerButton())),
        ),
      ),
    );
    await tester.tap(find.byTooltip('Тема: Классическая'));
    await tester.pumpAndSettle();
    expect(find.byType(GlassAlertDialog), findsOneWidget);
    expect(find.text('Тема оформления'), findsOneWidget);
    expect(find.byIcon(Icons.radio_button_checked), findsOneWidget);
    expect(find.byIcon(Icons.radio_button_off), findsNWidgets(2));
    expect(find.byType(SwitchListTile), findsNothing);
    await tester.tapAt(const Offset(4, 4));
    await tester.pumpAndSettle();
    expect(find.byType(GlassAlertDialog), findsNothing);
    expect(selectionCount, 0);
    // The current selection can retry a failed pack load (pack is null).
    await tester.tap(find.byTooltip('Тема: Классическая'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Классическая'));
    await tester.pumpAndSettle();
    expect(selectionCount, 1);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'snow preference updates without selecting or closing the theme',
    (tester) async {
      var drifts = true;
      var selectionCount = 0;
      await tester.pumpWidget(
        StatefulBuilder(
          builder: (context, update) => SeasonalTheme(
            season: LaLuneSeason.christmas,
            pack: null,
            changing: false,
            drifts: drifts,
            onDrifts: (value) => update(() => drifts = value),
            onSelect: (_) async {
              selectionCount++;
              return true;
            },
            child: MaterialApp(
              theme: buildAppTheme(season: LaLuneSeason.christmas),
              home: const Scaffold(body: Center(child: ThemePickerButton())),
            ),
          ),
        ),
      );
      await tester.tap(find.byTooltip('Тема: Новогодняя'));
      await tester.pumpAndSettle();
      expect(
        tester.widget<SwitchListTile>(find.byType(SwitchListTile)).value,
        true,
      );
      await tester.tap(find.text('Сугробы'));
      await tester.pumpAndSettle();
      expect(drifts, false);
      expect(
        tester.widget<SwitchListTile>(find.byType(SwitchListTile)).value,
        false,
      );
      expect(find.byType(GlassAlertDialog), findsOneWidget);
      expect(selectionCount, 0);
      await tester.tap(find.text('Хэллоуин'));
      await tester.pumpAndSettle();
      expect(selectionCount, 1);
      expect(find.byType(GlassAlertDialog), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('theme dialog fits a narrow screen with larger system text', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 480);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(
      SeasonalTheme(
        season: LaLuneSeason.christmas,
        pack: null,
        changing: false,
        onSelect: (_) async => true,
        child: MaterialApp(
          theme: buildAppTheme(season: LaLuneSeason.christmas),
          builder: (context, child) => MediaQuery(
            data: MediaQuery.of(context)
                .copyWith(textScaler: const TextScaler.linear(1.5)),
            child: child!,
          ),
          home: const Scaffold(body: Center(child: ThemePickerButton())),
        ),
      ),
    );
    await tester.tap(find.byTooltip('Тема: Новогодняя'));
    await tester.pumpAndSettle();
    expect(find.byType(GlassAlertDialog), findsOneWidget);
    expect(find.text('Новогодняя'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
