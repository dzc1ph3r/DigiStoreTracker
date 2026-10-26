/// Supplier markup calculations use cents, matching the shared accounting engine.
const maximumPriceCents = 100000000000;

int parsePriceCents(String input) {
  const arabic = '٠١٢٣٤٥٦٧٨٩';
  const persian = '۰۱۲۳۴۵۶۷۸۹';
  var value = input.trim().replaceAll('٫', '.').replaceAll('٬', '');
  for (var digit = 0; digit < 10; digit++) {
    value = value
        .replaceAll(arabic[digit], '$digit')
        .replaceAll(persian[digit], '$digit');
  }
  if (!RegExp(r'^\d+(?:\.\d{1,2})?$').hasMatch(value)) {
    throw const FormatException(
      'Enter a non-negative amount with at most two decimal places.',
    );
  }
  final parts = value.split('.');
  final whole = int.tryParse(parts[0]);
  if (whole == null || whole > maximumPriceCents ~/ 100) {
    throw const FormatException(
      'The resulting price exceeds the supported limit.',
    );
  }
  final cents =
      whole * 100 +
      (parts.length == 2 ? int.parse(parts[1].padRight(2, '0')) : 0);
  if (cents > maximumPriceCents) {
    throw const FormatException(
      'The resulting price exceeds the supported limit.',
    );
  }
  return cents;
}

String formatPriceCents(int cents) =>
    '${cents ~/ 100}.${(cents % 100).toString().padLeft(2, '0')}';

String supplierSellingPrice(String cost, String markup) {
  final total = parsePriceCents(cost) + parsePriceCents(markup);
  if (total > maximumPriceCents) {
    throw const FormatException(
      'The resulting price exceeds the supported limit.',
    );
  }
  return formatPriceCents(total);
}

const supplierArabic = {
  'Receiving details': 'بيانات الاستلام',
  'Copy BEP20 address': 'نسخ عنوان BEP20',
  'Copy Binance ID': 'نسخ معرّف Binance',
  'Binance ID': 'معرّف Binance',
  'Copied': 'تم النسخ',
  'These are receiving details. Verify payment before recording a sale.':
      'هذه بيانات الاستلام. تحقّق من الدفع قبل تسجيل البيع.',
  'Supplier markup (USD)': 'الزيادة على سعر المورد (دولار)',
  'Apply supplier price + markup': 'تطبيق سعر المورد مع الزيادة',
  'Markup is before payment and network fees.':
      'الزيادة قبل خصم رسوم الدفع والشبكة.',
  'Enter a non-negative amount with at most two decimal places.':
      'أدخل مبلغًا غير سالب بمنزلتين عشريتين كحد أقصى.',
  'The resulting price exceeds the supported limit.':
      'السعر الناتج يتجاوز الحد المدعوم.',
};
