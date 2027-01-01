// SPDX-License-Identifier: Apache-2.0
import 'package:flutter_test/flutter_test.dart';

import 'support/pending_vpn_display_cases.dart' as cases;

void main() {
  test('polling preserves authoritative errors during local transitions', () {
    expect(cases.verifyPendingDisplay(), 29);
  });
}
