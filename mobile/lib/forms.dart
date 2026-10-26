import 'package:flutter/material.dart';
import 'supplier_pricing.dart';

class Field {
  final String key, label, initial;
  final Map<String, String>? options;
  final bool multiline, numeric, secret;
  const Field(
    this.key,
    this.label, [
    this.initial = '',
    this.options,
    this.multiline = false,
    this.numeric = false,
    this.secret = false,
  ]);
}

class EntryDialog extends StatefulWidget {
  final String title;
  final String? description;
  final List<Field> fields;
  final bool supplierPricing;
  final String initialMarkup;
  final String Function(String) translate;
  final Future<void> Function(Map<String, String>) save;
  final String Function(Object)? formatError;
  final void Function(String, String, Map<String, TextEditingController>)?
  change;
  const EntryDialog({
    super.key,
    required this.title,
    this.description,
    required this.fields,
    required this.translate,
    required this.save,
    this.formatError,
    this.change,
    this.supplierPricing = false,
    this.initialMarkup = '4.00',
  });
  @override
  State<EntryDialog> createState() => _EntryDialogState();
}

class _EntryDialogState extends State<EntryDialog> {
  late final controllers = {
    for (final field in widget.fields)
      field.key: TextEditingController(text: field.initial),
  };
  late final markup = TextEditingController(text: widget.initialMarkup);
  String? error;
  bool saving = false;
  @override
  void dispose() {
    for (final controller in controllers.values) {
      controller.dispose();
    }
    markup.dispose();
    super.dispose();
  }

  void applySupplierPrice() {
    try {
      final price = supplierSellingPrice(
        controllers['cost']!.text,
        markup.text,
      );
      controllers['price']!.text = price;
      setState(() => error = null);
    } on FormatException catch (exception) {
      setState(() => error = widget.translate(exception.message));
    }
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
          error = widget.formatError?.call(e) ?? '$e';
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
            if (widget.description != null)
              Padding(
                padding: const EdgeInsets.only(bottom: 16),
                child: Text(widget.description!),
              ),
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
                        key: Key('field-${field.key}'),
                        controller: controllers[field.key],
                        obscureText: field.secret,
                        enableSuggestions: !field.secret,
                        autocorrect: !field.secret,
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
            if (widget.supplierPricing) ...[
              TextField(
                key: const Key('supplier-markup'),
                controller: markup,
                enabled: !saving,
                textDirection: TextDirection.ltr,
                keyboardType: const TextInputType.numberWithOptions(
                  decimal: true,
                ),
                decoration: InputDecoration(
                  labelText: widget.translate('Supplier markup (USD)'),
                ),
              ),
              const SizedBox(height: 8),
              OutlinedButton.icon(
                onPressed: saving ? null : applySupplierPrice,
                icon: const Icon(Icons.calculate_outlined),
                label: Text(widget.translate('Apply supplier price + markup')),
              ),
              Text(
                widget.translate('Markup is before payment and network fees.'),
                style: const TextStyle(fontSize: 12, color: Colors.white60),
              ),
              const SizedBox(height: 14),
            ],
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
