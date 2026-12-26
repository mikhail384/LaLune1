// SPDX-License-Identifier: Apache-2.0
import 'dart:convert';
import 'dart:io';

/// A deliberately narrow, local portable document. Never serialize Settings
/// directly: it also holds account tokens, profiles, passwords and server data.
class RoutingRules {
  static const format = 'lalune-routing-rules';
  static const version = 1;
  static const maxBytes = 256 * 1024;
  static const maxEntries = 4096;

  final String ipMode;
  final List<String> ips;
  final List<String>? iosDomains;
  final String? androidMode;
  final List<String>? androidApps;

  RoutingRules._(
    this.ipMode,
    List<String> ips,
    List<String>? domains,
    this.androidMode,
    List<String>? apps,
  ) : ips = List.unmodifiable(ips),
      iosDomains = domains == null ? null : List.unmodifiable(domains),
      androidApps = apps == null ? null : List.unmodifiable(apps);

  factory RoutingRules.fromFields({
    required String ipMode,
    required String ipText,
    String? domainText,
    String? androidMode,
    Iterable<String>? androidApps,
    bool ipComments = false,
    bool ipSemicolons = true,
  }) {
    return RoutingRules._validated(
      ipMode,
      _split(ipText, comments: ipComments, semicolons: ipSemicolons),
      domainText == null ? null : _split(domainText),
      androidMode,
      androidApps?.toList(),
    );
  }

  /// Parse the entire file before callers mutate form state. Unknown keys and
  /// versions are rejected rather than silently dropping policy.
  factory RoutingRules.decode(String text) {
    if (utf8.encode(text).length > maxBytes) {
      throw const FormatException('Файл правил превышает 256 КБ');
    }
    final Object? raw;
    try {
      raw = jsonDecode(text);
    } on FormatException {
      throw const FormatException('Некорректный JSON-файл правил');
    }
    final root = _object(raw, {
      'format',
      'version',
      'ip',
      'iosDomains',
      'android',
    });
    if (root['format'] != format ||
        root['version'] is! int ||
        root['version'] != version) {
      throw const FormatException('Неподдерживаемый формат или версия файла');
    }
    final ip = _object(root['ip'], {'mode', 'entries'});
    final domains = root.containsKey('iosDomains')
        ? _strings(root['iosDomains'], 'домены')
        : null;
    final android = root.containsKey('android')
        ? _object(root['android'], {'mode', 'packages'})
        : null;
    return RoutingRules._validated(
      _mode(ip['mode']),
      _strings(ip['entries'], 'IP / CIDR'),
      domains,
      android == null ? null : _mode(android['mode']),
      android == null ? null : _strings(android['packages'], 'приложения'),
    );
  }

  factory RoutingRules._validated(
    String ipMode,
    List<String> ips,
    List<String>? domains,
    String? androidMode,
    List<String>? apps,
  ) {
    if ((androidMode == null) != (apps == null)) {
      throw const FormatException('Укажите режим и список Android вместе');
    }
    final validIps = _entries(ips, _ip, 'IP / CIDR');
    final validDomains = domains == null
        ? null
        : _entries(domains, _domain, 'домен');
    final validApps = apps == null
        ? null
        : _entries(apps, _package, 'приложение');
    return RoutingRules._(
      _mode(ipMode),
      validIps,
      validDomains,
      androidMode == null ? null : _mode(androidMode),
      validApps,
    );
  }

  String encode() {
    final text = const JsonEncoder.withIndent('  ').convert({
      'format': format,
      'version': version,
      'ip': {'mode': ipMode, 'entries': ips},
      if (iosDomains != null) 'iosDomains': iosDomains,
      if (androidApps != null)
        'android': {'mode': androidMode, 'packages': androidApps},
    });
    if (utf8.encode(text).length + 1 > maxBytes) {
      throw const FormatException('Файл правил превышает 256 КБ');
    }
    return '$text\n';
  }

  /// Fail closed on policies the target cannot apply; do not turn an allow-list
  /// into a deny-list or quietly discard meaningful platform-specific rules.
  void validateTarget({
    required bool allowWhitelist,
    required bool allowIpv6,
    required bool allowIosDomains,
    required bool allowAndroidApps,
  }) {
    if (!allowWhitelist && ipMode == 'whitelist') {
      throw const FormatException(
        'Белый список IP не поддерживается выбранной платформой или протоколом',
      );
    }
    if (!allowIpv6 && ips.any((e) => e.contains(':'))) {
      throw const FormatException(
        'IPv6 не поддерживается выбранной платформой',
      );
    }
    if (!allowIosDomains && (iosDomains?.isNotEmpty ?? false)) {
      throw const FormatException(
        'Файл содержит домены iOS, недоступные в текущем режиме',
      );
    }
    if (!allowAndroidApps &&
        ((androidApps?.isNotEmpty ?? false) || androidMode == 'whitelist')) {
      throw const FormatException(
        'Файл содержит правила приложений Android, недоступные на этой платформе',
      );
    }
    if (allowAndroidApps &&
        androidMode == 'whitelist' &&
        androidApps!.isEmpty) {
      throw const FormatException(
        'Белый список приложений не может быть пустым',
      );
    }
  }

  static Map<String, dynamic> _object(Object? value, Set<String> allowed) {
    if (value is! Map<String, dynamic> ||
        value.keys.any((key) => !allowed.contains(key))) {
      throw const FormatException('Недопустимая структура файла правил');
    }
    return value;
  }

  static String _mode(Object? value) {
    if (value != 'blacklist' && value != 'whitelist') {
      throw const FormatException('Неизвестный режим маршрутизации');
    }
    return value as String;
  }

  static List<String> _strings(Object? value, String label) {
    if (value is! List ||
        value.length > maxEntries ||
        value.any((e) => e is! String)) {
      throw FormatException('Некорректный список: $label');
    }
    return value.cast<String>();
  }

  static List<String> _split(
    String text, {
    bool comments = false,
    bool semicolons = true,
  }) {
    if (utf8.encode(text).length > maxBytes) {
      throw const FormatException('Слишком много правил');
    }
    return text
        .split(RegExp(r'[\r\n]'))
        .expand(
          (line) => (comments ? line.split('#').first : line).split(
            semicolons ? RegExp(r'[,;]') : ',',
          ),
        )
        .map((s) => s.trim())
        .where((s) => s.isNotEmpty)
        .toList();
  }

  static List<String> _entries(
    List<String> values,
    String? Function(String) parse,
    String label,
  ) {
    if (values.length > maxEntries) {
      throw FormatException('Слишком много правил: $label');
    }
    final result = <String>{};
    for (var i = 0; i < values.length; i++) {
      final input = values[i].trim();
      final parsed = input.length <= 253 ? parse(input) : null;
      if (parsed == null) {
        // Do not echo arbitrary imported file content into notifications/logs.
        throw FormatException('Неверное правило: $label, строка ${i + 1}');
      }
      result.add(parsed);
    }
    return result.toList(growable: false);
  }

  static String? _ip(String value) {
    final parts = value.split('/');
    if (parts.length > 2 || value.contains('%')) return null;
    final address = InternetAddress.tryParse(parts[0].trim());
    if (address == null) return null;
    if (parts.length == 1) return address.address;
    final prefixText = parts[1].trim();
    if (!RegExp(r'^\d{1,3}$').hasMatch(prefixText)) return null;
    final prefix = int.tryParse(prefixText);
    final max = address.type == InternetAddressType.IPv4 ? 32 : 128;
    if (prefix == null || prefix > max) return null;
    return '${address.address}/$prefix';
  }

  static String? _domain(String value) {
    final domain = value
        .toLowerCase()
        .replaceFirst(RegExp(r'^\.'), '')
        .replaceFirst(RegExp(r'\.$'), '');
    if (domain.isEmpty ||
        domain.length > 253 ||
        InternetAddress.tryParse(domain) != null)
      return null;
    final labels = domain.split('.');
    final label = RegExp(
      r'^[\p{L}\p{N}](?:[\p{L}\p{N}-]*[\p{L}\p{N}])?$',
      unicode: true,
    );
    return labels.every(
              (e) => utf8.encode(e).length <= 63 && label.hasMatch(e),
            ) &&
            utf8.encode(domain).length <= 253
        ? domain
        : null;
  }

  static String? _package(String value) =>
      RegExp(r'^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*$')
          .hasMatch(value)
      ? value
      : null;
}
