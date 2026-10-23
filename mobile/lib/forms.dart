import 'package:flutter/material.dart';

class Field {
  final String key, label, initial;
  final Map<String, String>? options;
  final bool multiline, numeric;
  const Field(
    this.key,
    this.label, [
    this.initial = '',
    this.options,
    this.multiline = false,
    this.numeric = false,
  ]);
}

class EntryDialog extends StatefulWidget {
  final String title;
  final List<Field> fields;
  final String Function(String) translate;
  final Future<void> Function(Map<String, String>) save;
  final void Function(String, String, Map<String, TextEditingController>)?
  change;
  const EntryDialog({
    super.key,
    required this.title,
    required this.fields,
    required this.translate,
    required this.save,
    this.change,
  });
  @override
  State<EntryDialog> createState() => _EntryDialogState();
}

class _EntryDialogState extends State<EntryDialog> {
  late final controllers = {
    for (final field in widget.fields)
      field.key: TextEditingController(text: field.initial),
  };
  String? error;
  bool saving = false;
  @override
  void dispose() {
    for (final controller in controllers.values) {
      controller.dispose();
    }
    super.dispose();
  }

  Future<void> submit() async {
    setState(() {
      saving = true;
      error = null;
    });
    try {
      await widget.save({
        for (final entry in controllers.entries) entry.key: entry.value.text,
      });
      if (mounted) Navigator.pop(context);
    } catch (e) {
      if (mounted) {
        setState(() {
          saving = false;
          error = '$e';
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !saving,
    child: AlertDialog(
      title: Text(widget.title),
      scrollable: true,
      content: SizedBox(
        width: 430,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (final field in widget.fields)
              Padding(
                padding: const EdgeInsets.only(bottom: 14),
                child: field.options != null
                    ? DropdownButtonFormField<String>(
                        initialValue: controllers[field.key]!.text,
                        isExpanded: true,
                        decoration: InputDecoration(
                          labelText: widget.translate(field.label),
                        ),
                        items: field.options!.entries
                            .map(
                              (e) => DropdownMenuItem(
                                value: e.key,
                                child: Text(
                                  e.value,
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                            )
                            .toList(),
                        onChanged: saving
                            ? null
                            : (value) {
                                controllers[field.key]!.text = value!;
                                widget.change?.call(
                                  field.key,
                                  value,
                                  controllers,
                                );
                              },
                      )
                    : TextField(
                        controller: controllers[field.key],
                        enabled: !saving,
                        minLines: field.multiline ? 3 : 1,
                        maxLines: field.multiline ? 5 : 1,
                        keyboardType: field.numeric
                            ? const TextInputType.numberWithOptions(
                                decimal: true,
                              )
                            : TextInputType.multiline,
                        decoration: InputDecoration(
                          labelText: widget.translate(field.label),
                        ),
                        textDirection: field.numeric ? TextDirection.ltr : null,
                      ),
              ),
            if (error != null)
              Text(error!, style: const TextStyle(color: Color(0xffef9c98))),
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: saving ? null : () => Navigator.pop(context),
          child: Text(widget.translate('Cancel')),
        ),
        FilledButton(
          onPressed: saving ? null : submit,
          child: Text(widget.translate('Save changes')),
        ),
      ],
    ),
  );
}
