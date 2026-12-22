// SPDX-License-Identifier: Apache-2.0

import 'package:flutter_test/flutter_test.dart';
import 'package:lalune/utils/vpn_label.dart';

void main() {
  test('empty and default messages show "Подключено"', () {
    expect(vpnConnectedLabel(''), kVpnMessageConnected);
    expect(vpnConnectedLabel('   '), kVpnMessageConnected);
    expect(vpnConnectedLabel('Подключено'), kVpnMessageConnected);
  });

  test('auto-sleep messages win over the default label', () {
    // Regression: the Android service kept reporting "Туннель спит" even with
    // the screen on. The label must follow the backend verbatim.
    expect(vpnConnectedLabel('Туннель спит'), kVpnMessageSleeping);
    expect(vpnConnectedLabel('Возвращаю туннель'), kVpnMessageReattaching);
    expect(vpnConnectedLabel('  Туннель спит  '), kVpnMessageSleeping);
  });

  test('ToTS startup rejection remains visible without an active configuration', () {
    const message = 'Kill Switch: защита недоступна, ToTS не запущен';
    expect(vpnInactiveLabel('error', message), 'ToTS: нет защиты');
    expect(vpnInactiveLabel('disconnected', message), 'Отключено');
  });

  test('ToTS does not turn a TUN or a worker count into a healthy connection', () {
    expect(vpnConnectedLabel('Подключено', isTots: true), 'Ждём статистику ToTS');
    expect(vpnConnectedLabel('', isTots: true, workersKnown: true), 'Нет воркеров ToTS');
    expect(vpnConnectedLabel('', isTots: true, workersKnown: true, workers: 100), 'Воркеры ToTS: 100');
    expect(vpnConnectedLabel('Ожидание сети', isTots: true, workersKnown: true), 'Ожидание сети');
  });

  test('any other backend message is shown as is', () {
    expect(vpnConnectedLabel('Переподключение'), 'Переподключение');
  });
}
