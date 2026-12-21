// SPDX-License-Identifier: Apache-2.0
import 'dart:convert';

const panelStatusMarker = 'LALUNE_COMPONENTS|';
const _cores = {
  'RoVS',
  'ToTS',
  'MRTT',
  'CSQTTR',
  'Jorey',
  'CSQTT',
  'qWDTT',
  'MDTT',
  'Soar',
};
const _jobs = {'idle', 'running', 'done', 'partial', 'needs_setup', 'error'};
const _states = {
  'queued',
  'running',
  'done',
  'error',
  'unconfigured',
  'retained',
  'needs_setup',
};
const _services = {
  'active',
  'present',
  'absent',
  'unknown',
  'not_checked',
  'not_specified',
};

class PanelComponent {
  const PanelComponent(this.protocol, this.state, this.service, this.confirmed);
  final String protocol, state, service;
  final bool confirmed;

  String get status => switch (state) {
    'queued' => 'В очереди',
    'running' => 'Проверяется или устанавливается',
    'done' =>
      confirmed
          ? 'Установка и проверка API завершены'
          : 'Шаг установки завершён',
    'retained' => 'Существующие настройки сохранены',
    'unconfigured' => 'Управление не настроено',
    'needs_setup' => 'Требуется настройка владельцем',
    _ => 'Ошибка этого шага',
  };

  String get hint {
    if (state == 'queued' || state == 'running') return 'Результата пока нет.';
    if (state == 'error') {
      return 'Откройте веб-панель, чтобы проверить этот компонент.';
    }
    if (state == 'retained') {
      return 'На этом шаге ввод не требуется. Работоспособность не проверялась.';
    }
    if (state == 'done') {
      return confirmed
          ? 'На этом шаге ввод не требуется. Профиль пользователя ещё не проверялся.'
          : 'Проверка API управления не подтверждена. Смотрите состояние в панели.';
    }
    if (protocol == 'Soar') {
      return 'Используйте только собственную авторизованную конфигурацию Soar. Мастер не меняет DNS.';
    }
    return 'Перейдите в «Ядра и настройки» своей панели. Здесь вводить данные не нужно.';
  }

  String? get serviceLabel => switch (service) {
    'active' => 'Служба запущена',
    'present' => 'Служба обнаружена',
    'absent' => 'Служба не обнаружена',
    _ => null,
  };
}

Uri? panelSetupOrigin(String? raw, {required String expectedHost}) {
  final uri = Uri.tryParse(raw ?? '');
  if (uri == null ||
      uri.scheme != 'https' ||
      uri.host.toLowerCase() != expectedHost.toLowerCase() ||
      uri.userInfo.isNotEmpty ||
      uri.hasQuery ||
      uri.hasFragment ||
      !{'', '/'}.contains(uri.path)) {
    return null;
  }
  try {
    if (uri.port < 1 || uri.port > 65535) return null;
  } on FormatException {
    return null;
  }
  return uri;
}

class PanelSetupSnapshot {
  const PanelSetupSnapshot(this.job, this.items, {this.panel});
  const PanelSetupSnapshot.unavailable() : this('unavailable', const []);
  final String job;
  final Uri? panel;
  PanelSetupSnapshot withPanel(Uri? uri) =>
      PanelSetupSnapshot(job, items, panel: uri);
  final List<PanelComponent> items;

  // Unknown schema / invalid records cannot become untrusted UI or log text.
  static PanelSetupSnapshot parse(String line) {
    const prefix = '${panelStatusMarker}1|';
    if (!line.startsWith(prefix) || line.length > 8192) {
      return const PanelSetupSnapshot.unavailable();
    }
    try {
      final obj = jsonDecode(line.substring(prefix.length));
      if (obj is! Map || !_jobs.contains(obj['job']) || obj['items'] is! List) {
        return const PanelSetupSnapshot.unavailable();
      }
      final rows = obj['items'] as List;
      if (rows.length > 32) return const PanelSetupSnapshot.unavailable();
      final items = <PanelComponent>[];
      final seen = <String>{};
      for (final row in rows) {
        if (row is! List ||
            row.length != 4 ||
            !_cores.contains(row[0]) ||
            !_states.contains(row[1])) {
          continue;
        }
        final name = row[0] as String;
        if (!seen.add(name)) continue;
        items.add(
          PanelComponent(
            name,
            row[1] as String,
            _services.contains(row[2]) ? row[2] as String : 'unknown',
            row[1] == 'done' && row[3] == true,
          ),
        );
      }
      return PanelSetupSnapshot(obj['job'] as String, List.unmodifiable(items));
    } on FormatException {
      return const PanelSetupSnapshot.unavailable();
    }
  }

  String get summary => switch (job) {
    'running' => 'Очередь работает. Это ещё не результат установки.',
    'done' => 'Очередь завершена.',
    'needs_setup' => 'Для некоторых компонентов нужна настройка.',
    'partial' => 'Очередь завершена частично.',
    'error' => 'Очередь завершилась с ошибкой.',
    'idle' => 'Активной очереди нет. Это не список установленных программ.',
    _ =>
      'Сервер не предоставил сведения о компонентах. Для старого комплекта панели это ожидаемо.',
  };
}
