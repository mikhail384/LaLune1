// SPDX-License-Identifier: Apache-2.0
//
// Подписи состояния подключения.
//
// Backend может держать ядро живым, но отцеплять TUN (Android auto-sleep), и
// сообщает об этом через `message`: «Туннель спит», «Возвращаю туннель». UI
// должен показывать это как есть, а не всегда «Подключено».

const String kVpnMessageConnected = 'Подключено';
const String kVpnMessageSleeping = 'Туннель спит';
const String kVpnMessageReattaching = 'Возвращаю туннель';

// The terminal error is still meaningful after Android clears the active config ID.
String vpnInactiveLabel(String state, String message) =>
    state == 'error' && message == 'Kill Switch: защита недоступна, ToTS не запущен'
        ? 'ToTS: нет защиты'
        : 'Отключено';

/// Подпись для состояния «connected».
///
/// Любое непустое сообщение бэкенда, кроме дефолтного «Подключено», имеет
/// приоритет: именно так сервис сообщает о сне и возврате туннеля.
String vpnConnectedLabel(String message, {
  bool isTots = false,
  bool workersKnown = false,
  int workers = 0,
}) {
  final text = message.trim();
  if (text.isNotEmpty && text != kVpnMessageConnected) return text;
  if (!isTots) return kVpnMessageConnected;
  if (!workersKnown) return 'Ждём статистику ToTS';
  if (workers == 0) return 'Нет воркеров ToTS';
  // A worker count is not proof of end-to-end traffic.
  return 'Воркеры ToTS: $workers';
}
