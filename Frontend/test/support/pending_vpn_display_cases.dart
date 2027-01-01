// SPDX-License-Identifier: Apache-2.0
import '../../lib/models/pending_vpn_display.dart';
import '../../lib/models/vpn_status.dart';

typedef StatusResolver = VpnStatus Function({
  required VpnStatus previous,
  required VpnStatus reported,
  required bool connecting,
  required bool disconnecting,
});

/// Pure cases can also run without an Android device or Flutter engine.
int verifyPendingDisplay([StatusResolver resolve = displayPolledVpnStatus]) {
  const prior = VpnStatus(state: 'connecting', configId: 7, message: 'start');
  var passed = 0;
  for (final connecting in [true, false]) {
    for (final disconnecting in [false, true]) {
      for (final label in [
        'error',
        'checking',
        'disconnecting',
        'connecting',
        'connected',
        'unexpected',
        'disconnected',
      ]) {
        final next = VpnStatus(
          state: label,
          connected: label == 'connected',
          message: label == 'error' ? 'test error' : '',
          configId: 11,
        );
        final actual = resolve(
          previous: prior,
          reported: next,
          connecting: connecting,
          disconnecting: disconnecting,
        );
        String? pending;
        if (label == 'disconnected') {
          if (connecting) {
            pending = 'connecting';
          } else if (disconnecting) {
            pending = 'disconnecting';
          }
        }
        if (pending == null) {
          if (!identical(actual, next)) {
            throw StateError(
              'Expected authoritative $label; got '
              '${actual.state} (connecting=$connecting, disconnecting=$disconnecting)',
            );
          }
        } else if (actual.state != pending ||
            actual.connected ||
            actual.message != prior.message ||
            actual.configId != prior.configId) {
          throw StateError(
            'Expected pending $pending with prior command context',
          );
        }
        passed++;
      }
    }
  }
  final plainWithMessage = VpnStatus(state: 'disconnected', message: 'wait');
  final pending = resolve(
    previous: prior,
    reported: plainWithMessage,
    connecting: true,
    disconnecting: false,
  );
  if (pending.message != 'wait') throw StateError('Lost status message');
  return passed + 1;
}

void main() {
  print('Pending VPN display: ${verifyPendingDisplay()} cases passed.');
}
