// SPDX-License-Identifier: Apache-2.0

import 'package:flutter/material.dart';

import '../theme/seasonal_theme.dart';
import '../theme/app_theme.dart';
import '../theme/effect_budget.dart';
import 'glass_dialog.dart';
import 'point_dialog.dart';
import 'toast.dart';

/// Kept next to QR and Add in the connection toolbar on every platform.
class ThemePickerButton extends StatelessWidget {
  const ThemePickerButton({super.key});

  Future<void> _open(BuildContext context, SeasonalTheme theme) async {
    if (theme.changing) return;
    final selected = await showPointDialog<LaLuneSeason>(
      context: context,
      barrierDismissible: true,
      fade: !compactEffects,
      barrierColor: Colors.black.withValues(alpha: 0.42),
      builder: (dialogContext) => _ThemePickerDialog(theme: theme),
    );
    if (!context.mounted || selected == null) return;
    final current = SeasonalTheme.maybeOf(context) ?? theme;
    if (current.changing) return;
    final changed = await current.onSelect(selected);
    if (!changed && context.mounted) {
      Toast.show(context, 'Не удалось загрузить тему');
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = SeasonalTheme.maybeOf(context);
    if (theme == null) return const SizedBox.shrink();
    final colors = Theme.of(context).colorScheme;
    return SizedBox.square(
      dimension: 44,
      child: DecoratedBox(
        decoration: BoxDecoration(
          shape: BoxShape.circle,
          color: Colors.white.withValues(alpha: 0.07),
          border: Border.all(color: colors.primary.withValues(alpha: 0.48)),
        ),
        child: IconButton(
          tooltip: 'Тема: ${theme.season.label}',
          onPressed: theme.changing ? null : () => _open(context, theme),
          iconSize: 21,
          icon: theme.changing
              ? const SizedBox.square(
                  dimension: 18,
                  child: CircularProgressIndicator(strokeWidth: 2),
                )
              : Icon(theme.season.icon),
        ),
      ),
    );
  }
}

/// Uses the same glass dialog and route as the selection fields in Settings.
class _ThemePickerDialog extends StatefulWidget {
  const _ThemePickerDialog({required this.theme});

  final SeasonalTheme theme;

  @override
  State<_ThemePickerDialog> createState() => _ThemePickerDialogState();
}

class _ThemePickerDialogState extends State<_ThemePickerDialog> {
  late bool _drifts = widget.theme.drifts;

  @override
  Widget build(BuildContext context) {
    final current = SeasonalTheme.maybeOf(context) ?? widget.theme;
    final palette = SeasonPalette.of(current.season);
    return GlassAlertDialog(
      title: const Text('Тема оформления'),
      blurBackdrop: !compactEffects,
      contentPadding: const EdgeInsets.fromLTRB(12, 4, 12, 12),
      scrollable: true,
      content: Material(
        color: Colors.transparent,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (final season in LaLuneSeason.values) ...[
              if (season != LaLuneSeason.values.first) const Divider(height: 1),
              _ThemeOption(
                season: season,
                active: season == current.season,
                palette: palette,
                onTap: () => Navigator.of(context).pop(season),
              ),
            ],
            if (current.season == LaLuneSeason.christmas) ...[
              const SizedBox(height: 8),
              const Divider(height: 1),
              SwitchListTile(
                contentPadding: const EdgeInsets.symmetric(horizontal: 12),
                secondary: Icon(
                  Icons.ac_unit_rounded,
                  size: 20,
                  color: palette.highlight,
                ),
                title: const Text('Сугробы'),
                value: _drifts,
                onChanged: current.onDrifts == null
                    ? null
                    : (value) {
                        setState(() => _drifts = value);
                        current.onDrifts!(value);
                      },
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(10),
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

class _ThemeOption extends StatelessWidget {
  const _ThemeOption({
    required this.season,
    required this.active,
    required this.palette,
    required this.onTap,
  });

  final LaLuneSeason season;
  final bool active;
  final SeasonPalette palette;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return ListTile(
      contentPadding: const EdgeInsets.symmetric(horizontal: 12),
      selected: active,
      selectedTileColor: palette.accent.withValues(alpha: 0.18),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
      leading: Icon(
        season.icon,
        size: 20,
        color: active ? palette.highlight : Colors.white60,
      ),
      title: Text(
        season.label,
        style: TextStyle(
          color: kAccentWhite,
          fontWeight: active ? FontWeight.w700 : FontWeight.w500,
        ),
      ),
      trailing: Icon(
        active ? Icons.radio_button_checked : Icons.radio_button_off,
        size: 18,
        color: active ? palette.highlight : Colors.white60,
      ),
      onTap: onTap,
    );
  }
}
