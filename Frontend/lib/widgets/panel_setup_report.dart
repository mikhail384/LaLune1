// SPDX-License-Identifier: Apache-2.0
import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import '../models/panel_setup.dart';

class PanelSetupIntro extends StatelessWidget {
  const PanelSetupIntro({super.key});
  @override
  Widget build(BuildContext context) => const Padding(
    padding: EdgeInsets.only(bottom: 12),
    child: Text(
      'Панель ещё в разработке.\n\n'
      '1. Выберите адрес панели и подтвердите доступ к своему VPS.\n'
      '2. После запуска мастер покажет, какие компоненты готовы, а какие нужно настроить в панели. '
      'Данные провайдеров здесь не запрашиваются. Для Soar потребуется собственная конфигурация.',
    ),
  );
}

class PanelSetupReport extends StatelessWidget {
  const PanelSetupReport({super.key, required this.snapshot});
  final PanelSetupSnapshot snapshot;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 8),
    child: Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          'Компоненты панели',
          style: Theme.of(context).textTheme.titleMedium,
        ),
        const SizedBox(height: 4),
        Text(snapshot.summary),
        for (final item in snapshot.items)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  '${item.protocol} · ${item.status}',
                  style: Theme.of(context).textTheme.titleSmall,
                ),
                Text(
                  [
                    if (item.serviceLabel != null) item.serviceLabel!,
                    item.hint,
                  ].join('. '),
                ),
              ],
            ),
          ),
        const SizedBox(height: 8),
        const Text(
          'Актуальные сведения и поля владельца: веб-панель → «Ядра и настройки».',
        ),
        if (snapshot.panel case final uri?)
          TextButton.icon(
            icon: const Icon(Icons.open_in_new),
            label: const Text('Открыть веб-панель'),
            onPressed: () async {
              try {
                if (await launchUrl(
                  uri,
                  mode: LaunchMode.externalApplication,
                )) {
                  return;
                }
              } catch (_) {}
              if (context.mounted) {
                ScaffoldMessenger.maybeOf(context)?.showSnackBar(
                  const SnackBar(
                    content: Text(
                      'Не удалось открыть браузер. Скопируйте адрес из результата установки.',
                    ),
                  ),
                );
              }
            },
          ),
      ],
    ),
  );
}
