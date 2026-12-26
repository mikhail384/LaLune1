// SPDX-License-Identifier: Apache-2.0
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:lalune/models/routing_rules.dart';

void main() {
  RoutingRules fixture() => RoutingRules.fromFields(
    ipMode: 'blacklist',
    ipText: '192.0.2.1 # local\n198.51.100.0/24; 192.0.2.1\n2001:db8::/32',
    ipComments: true,
    domainText: '.EXAMPLE.org.\nпример.рф',
    androidMode: 'whitelist',
    androidApps: ['com.example.client', 'android', 'com.example.client'],
  );

  test('round trip preserves only allowed routing sections', () {
    final original = fixture();
    final text = original.encode();
    final decoded = RoutingRules.decode(text);
    expect(decoded.ipMode, 'blacklist');
    expect(decoded.ips, hasLength(3));
    expect(decoded.ips.first, '192.0.2.1');
    expect(decoded.iosDomains, ['example.org', 'пример.рф']);
    expect(decoded.androidMode, 'whitelist');
    expect(decoded.androidApps, ['com.example.client', 'android']);
    expect(decoded.encode(), text);
    expect((jsonDecode(text) as Map).keys.toSet(), {
      'format',
      'version',
      'ip',
      'iosDomains',
      'android',
    });
    expect(text, isNot(contains('password')));
    expect(text, isNot(contains('profile')));
    expect(text, isNot(contains('token')));
  });

  test('missing platform sections are distinct from explicit empty lists', () {
    final absent = RoutingRules.fromFields(ipMode: 'blacklist', ipText: '');
    final decoded = RoutingRules.decode(absent.encode());
    expect(decoded.iosDomains, isNull);
    expect(decoded.androidApps, isNull);
    final empty = RoutingRules.fromFields(
      ipMode: 'blacklist',
      ipText: '',
      domainText: '',
      androidMode: 'blacklist',
      androidApps: [],
    );
    expect(RoutingRules.decode(empty.encode()).iosDomains, isEmpty);
    expect(RoutingRules.decode(empty.encode()).androidApps, isEmpty);
  });

  for (final bad in [
    'https://example.org',
    '192.0.2.1/33',
    '2001:db8::/129',
    '192.0.2.1/',
    '192.0.2.1/24/8',
    '192.0.2.256',
    'fe80::1%eth0',
    '192.0.2.1/1e0',
  ]) {
    test('rejects invalid IP entry without echoing its contents', () {
      expect(
        () => RoutingRules.fromFields(ipMode: 'blacklist', ipText: bad),
        throwsA(
          isA<FormatException>().having(
            (e) => e.message,
            'message',
            isNot(contains(bad)),
          ),
        ),
      );
    });
  }

  test('rejects malformed, oversized, foreign and secret-containing files', () {
    final data = jsonDecode(fixture().encode()) as Map<String, dynamic>;
    for (final bad in [
      '{',
      '[]',
      jsonEncode({...data, 'password': 'secret'}),
      jsonEncode({...data, 'version': 2}),
      jsonEncode({...data, 'version': 1.0}),
      jsonEncode({
        ...data,
        'ip': {'mode': 'other', 'entries': []},
      }),
      jsonEncode({
        ...data,
        'ip': {
          'mode': 'blacklist',
          'entries': [4],
        },
      }),
      jsonEncode({
        ...data,
        'android': {
          'mode': 'blacklist',
          'packages': ['a/b'],
        },
      }),
      jsonEncode({
        ...data,
        'iosDomains': ['https://evil.test'],
      }),
      jsonEncode({
        ...data,
        'ip': {'mode': 'blacklist', 'entries': List.filled(4097, '192.0.2.1')},
      }),
      List.filled(RoutingRules.maxBytes + 1, ' ').join(),
    ]) {
      expect(() => RoutingRules.decode(bad), throwsFormatException);
    }
  });

  test('rejects unsupported policies instead of silently dropping them', () {
    final rule = fixture();
    void validate(
      RoutingRules r, {
      bool white = true,
      bool ipv6 = true,
      bool domains = true,
      bool apps = true,
    }) => r.validateTarget(
      allowWhitelist: white,
      allowIpv6: ipv6,
      allowIosDomains: domains,
      allowAndroidApps: apps,
    );
    expect(() => validate(rule, ipv6: false), throwsFormatException);
    expect(() => validate(rule, domains: false), throwsFormatException);
    expect(() => validate(rule, apps: false), throwsFormatException);
    expect(() => validate(rule), returnsNormally);
    final white = RoutingRules.fromFields(
      ipMode: 'whitelist',
      ipText: '192.0.2.1',
    );
    expect(() => validate(white, white: false), throwsFormatException);
    final bad = RoutingRules.fromFields(
      ipMode: 'blacklist',
      ipText: '',
      androidMode: 'whitelist',
      androidApps: [],
    );
    expect(() => validate(bad), throwsFormatException);
  });

  test('desktop export cannot materialize ignored comments or semicolons', () {
    expect(
      () => RoutingRules.fromFields(
        ipMode: 'blacklist',
        ipText: '192.0.2.1 # comment',
        ipSemicolons: false,
      ),
      throwsFormatException,
    );
    expect(
      () => RoutingRules.fromFields(
        ipMode: 'blacklist',
        ipText: '192.0.2.1;192.0.2.2',
        ipSemicolons: false,
      ),
      throwsFormatException,
    );
  });
}
