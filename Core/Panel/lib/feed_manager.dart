// SPDX-License-Identifier: Apache-2.0
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

typedef _Json = Map<String, dynamic>;
typedef FeedRequest = Future<_Json> Function(
  String path, {
  String method,
  Map<String, dynamic>? body,
});

String _day(int seconds) => seconds == 0
    ? '0'
    : DateTime.fromMillisecondsSinceEpoch(
        (seconds - 1) * 1000,
        isUtc: true,
      ).toIso8601String().substring(0, 10);

class FeedManager extends StatefulWidget {
  const FeedManager({super.key, required this.api, required this.profiles});
  final FeedRequest api;
  final List<Map<String, dynamic>> profiles;
  @override
  State<FeedManager> createState() => _FeedManagerState();
}

class _FeedManagerState extends State<FeedManager> {
  List<_Json> items = [];
  bool busy = true;
  String? error;
  String? freshLink;
  bool copied = false;

  @override
  void initState() {
    super.initState();
    refresh();
  }

  Future<void> run(Future<void> Function() task) async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await task();
    } catch (e) {
      if (mounted)
        setState(
          () => error = e is StateError
              ? e.message
              : 'Запрос не выполнен. Повторите ещё раз.',
        );
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> load() async {
    final result = await widget.api('subscriptions');
    if (mounted)
      setState(() => items = List<_Json>.from(result['subscriptions'] as List));
  }

  Future<void> refresh() => run(load);

  Future<void> edit([_Json? item]) async {
    final data = await showDialog<_Json>(
      context: context,
      builder: (_) => _FeedForm(profiles: widget.profiles, item: item),
    );
    if (data == null || !mounted) return;
    await run(() async {
      final result = await widget.api(
        item == null ? 'subscriptions' : 'subscriptions/${item['id']}',
        method: item == null ? 'POST' : 'PUT',
        body: data,
      );
      if (mounted && item == null) {
        setState(() {
          freshLink =
              result['url'] as String? ??
              Uri.base.resolve(result['path'] as String).toString();
          copied = false;
        });
      }
      await load();
    });
  }

  Future<void> revoke(_Json item) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text('Отозвать «${item['name']}»?'),
        content: const Text(
          'Ссылка перестанет обновляться. Уже импортированные профили не отключатся.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Отмена'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('Отозвать ссылку'),
          ),
        ],
      ),
    );
    if (ok != true || !mounted) return;
    await run(() async {
      await widget.api(
        'subscriptions/${item['id']}/revoke',
        method: 'POST',
        body: {},
      );
      await load();
    });
  }

  Widget card(_Json item) {
    final active = item['status'] == 'active';
    final state = switch (item['status']) {
      'revoked' => 'Отозвана',
      'expired' => 'Истекла',
      _ => 'Активна',
    };
    final date = _day(item['expiry'] as int);
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              item['name'] as String,
              style: Theme.of(context).textTheme.titleMedium,
            ),
            Text(
              '$state · Профилей: ${(item['config_ids'] as List).length} · ${date == '0' ? 'Бессрочно' : 'До $date'}',
            ),
            if (active)
              Wrap(
                children: [
                  TextButton(
                    onPressed: busy ? null : () => edit(item),
                    child: const Text('Изменить'),
                  ),
                  TextButton(
                    onPressed: busy ? null : () => revoke(item),
                    child: const Text('Отозвать'),
                  ),
                ],
              ),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final link = freshLink;
    return AlertDialog(
      title: Text(link == null ? 'Подписки' : 'Ссылка готова'),
      content: SizedBox(
        width: 520,
        child: SingleChildScrollView(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            mainAxisSize: MainAxisSize.min,
            children: [
              if (busy) const LinearProgressIndicator(),
              if (error != null)
                Text(
                  error!,
                  style: TextStyle(color: Theme.of(context).colorScheme.error),
                ),
              if (link != null) ...[
                const Text(
                  'Скопируйте ссылку сейчас: её нельзя будет посмотреть снова. Передайте только получателю. В LaLune вставьте её в поле добавления подписки.',
                ),
                const SizedBox(height: 12),
                if ([
                  'localhost',
                  '127.0.0.1',
                  '::1',
                ].contains(Uri.parse(link).host))
                  const Text(
                    'Это локальный адрес панели. Для импорта с другого устройства настройте публичный HTTPS-адрес панели.',
                  ),
                SelectableText(link),
                const SizedBox(height: 12),
                FilledButton.icon(
                  icon: const Icon(Icons.copy),
                  label: Text(copied ? 'Скопировано' : 'Копировать ссылку'),
                  onPressed: () async {
                    try {
                      await Clipboard.setData(ClipboardData(text: link));
                      if (mounted) setState(() => copied = true);
                    } catch (_) {
                      if (mounted)
                        setState(
                          () => error = 'Выделите ссылку и скопируйте вручную',
                        );
                    }
                  },
                ),
              ] else ...[
                const Text(
                  'Одна ссылка для обновления выбранных профилей в приложении LaLune.',
                ),
                if (items.isEmpty && !busy)
                  const Padding(
                    padding: EdgeInsets.symmetric(vertical: 14),
                    child: Text('Подписок пока нет.'),
                  ),
                ...items.map(card),
                if (widget.profiles.isEmpty)
                  const Text(
                    'Создайте первый профиль в разделе «Пользователи».',
                  ),
              ],
            ],
          ),
        ),
      ),
      actions: [
        if (link == null)
          TextButton(
            onPressed: busy ? null : refresh,
            child: const Text('Обновить'),
          ),
        if (link == null && widget.profiles.isNotEmpty)
          FilledButton(
            onPressed: busy ? null : () => edit(),
            child: const Text('Создать подписку'),
          ),
        TextButton(
          onPressed: busy
              ? null
              : () {
                  if (link == null) {
                    Navigator.pop(context);
                  } else {
                    setState(() {
                      freshLink = null;
                      error = null;
                    });
                  }
                },
          child: Text(link == null ? 'Закрыть' : 'Готово'),
        ),
      ],
    );
  }
}

class _FeedForm extends StatefulWidget {
  const _FeedForm({required this.profiles, this.item});
  final List<_Json> profiles;
  final _Json? item;
  @override
  State<_FeedForm> createState() => _FeedFormState();
}

class _FeedFormState extends State<_FeedForm> {
  late final name = TextEditingController(
    text: widget.item?['name'] as String? ?? '',
  );
  late final expiry = TextEditingController(
    text: widget.item == null
        ? DateTime.now()
              .toUtc()
              .add(const Duration(days: 30))
              .toIso8601String()
              .substring(0, 10)
        : _day(widget.item!['expiry'] as int),
  );
  late final selected = Set<String>.from(
    widget.item?['config_ids'] as List? ?? const [],
  );
  final form = GlobalKey<FormState>();

  @override
  void dispose() {
    name.dispose();
    expiry.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text(widget.item == null ? 'Новая подписка' : 'Изменить подписку'),
    content: SizedBox(
      width: 520,
      child: SingleChildScrollView(
        child: Form(
          key: form,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              TextFormField(
                controller: name,
                maxLength: 80,
                decoration: const InputDecoration(
                  labelText: 'Название подписки',
                ),
                validator: (v) =>
                    (v ?? '').trim().isEmpty ? 'Введите название' : null,
              ),
              TextFormField(
                controller: expiry,
                decoration: const InputDecoration(
                  labelText: 'Действует до (UTC)',
                  helperText: 'ГГГГ-ММ-ДД включительно или 0 без срока',
                ),
                validator: (v) =>
                    v?.trim() == '0' ||
                        RegExp(r'^\d{4}-\d{2}-\d{2}$')
                            .hasMatch((v ?? '').trim())
                    ? null
                    : 'Введите дату или 0',
              ),
              const SizedBox(height: 16),
              Text(
                'Профили · выбрано ${selected.length} из 64',
                style: Theme.of(context).textTheme.titleMedium,
              ),
              for (final p in widget.profiles)
                CheckboxListTile(
                  contentPadding: EdgeInsets.zero,
                  title: Text(p['name'] as String),
                  subtitle: Text(p['protocol'] as String),
                  value: selected.contains(p['id']),
                  onChanged:
                      !selected.contains(p['id']) && selected.length >= 64
                      ? null
                      : (v) => setState(() {
                          if (v == true) {
                            selected.add(p['id'] as String);
                          } else {
                            selected.remove(p['id']);
                          }
                        }),
                ),
            ],
          ),
        ),
      ),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('Отмена'),
      ),
      FilledButton(
        onPressed: selected.isEmpty
            ? null
            : () {
                if (form.currentState!.validate())
                  Navigator.pop(context, {
                    'name': name.text.trim(),
                    'expiry': expiry.text.trim(),
                    'config_ids': selected.toList(),
                  });
              },
        child: Text(widget.item == null ? 'Создать' : 'Сохранить'),
      ),
    ],
  );
}
