// SPDX-License-Identifier: Apache-2.0
import 'vpn_status.dart';

/// Polling may still see a plain disconnection while a user request is
/// starting. Never use a local pending label to hide an explicit report.
VpnStatus displayPolledVpnStatus({
  required VpnStatus previous,
  required VpnStatus reported,
  required bool connecting,
  required bool disconnecting,
}) {
  if (reported.connected || reported.state != 'disconnected') return reported;
  if (connecting) {
    return previous.copyWith(
      state: 'connecting',
      connected: false,
      message: reported.message.isNotEmpty
          ? reported.message
          : previous.message,
    );
  }
  if (disconnecting) {
    return previous.copyWith(state: 'disconnecting', connected: false);
  }
  return reported;
}
