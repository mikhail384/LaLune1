// SPDX-License-Identifier: Apache-2.0
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:file_picker/file_picker.dart';

import '../models/routing_rules.dart';

/// Local file I/O only; no share, network, or app-account access.
Future<RoutingRules?> pickRoutingRulesFile() async {
  final picked = await FilePicker.platform.pickFiles(
    dialogTitle: 'Импорт правил маршрутизации',
    allowMultiple: false,
    type: FileType.custom,
    allowedExtensions: const ['json'],
    withData: false,
  );
  if (picked == null) return null;
  final path = picked.files.single.path;
  if (path == null) throw const FileSystemException('Файл недоступен');
  final file = File(path);
  if (picked.files.single.size > RoutingRules.maxBytes ||
      await file.length() > RoutingRules.maxBytes) {
    throw const FormatException('Файл правил превышает 256 КБ');
  }
  // Limit bytes independently of reported size, in case the file changes.
  final bytes = BytesBuilder(copy: false);
  await for (final chunk in file.openRead()) {
    if (bytes.length + chunk.length > RoutingRules.maxBytes) {
      throw const FormatException('Файл правил превышает 256 КБ');
    }
    bytes.add(chunk);
  }
  final String text;
  try {
    text = utf8.decode(bytes.takeBytes());
  } on FormatException {
    throw const FormatException('Файл должен быть сохранён в UTF-8');
  }
  return RoutingRules.decode(text);
}

Future<bool> saveRoutingRulesFile(RoutingRules rules) async {
  final text = rules.encode();
  final writeLocally = Platform.isLinux || Platform.isMacOS;
  final path = await FilePicker.platform.saveFile(
    dialogTitle: 'Экспорт правил маршрутизации',
    fileName: 'lalune-routing-rules.json',
    type: FileType.custom,
    allowedExtensions: const ['json'],
    bytes: writeLocally ? null : Uint8List.fromList(utf8.encode(text)),
    lockParentWindow: true,
  );
  if (path == null) return false;
  if (writeLocally) await File(path).writeAsString(text, flush: true);
  return true;
}
