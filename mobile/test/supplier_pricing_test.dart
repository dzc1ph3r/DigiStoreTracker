import 'package:flutter_test/flutter_test.dart';
import 'package:digibytes_mobile/supplier_pricing.dart';

void main() {
  test(
    'Supplier cost plus default markup produces the exact selling price',
    () {
      expect(supplierSellingPrice('10.00', '4.00'), '14.00');
      expect(supplierSellingPrice('0.01', '4.00'), '4.01');
      expect(supplierSellingPrice('19.99', '2.50'), '22.49');
      expect(supplierSellingPrice('0', '0'), '0.00');
    },
  );
  test('Arabic and Persian amounts retain exact cent values', () {
    expect(supplierSellingPrice('١٬٠٠٠٫٠١', '٤'), '1004.01');
    expect(supplierSellingPrice('۱۲٫۳۴', '۴٫۵۶'), '16.90');
  });
  test(
    'Negative, fractional-cent, non-finite and malformed values are rejected',
    () {
      for (final input in [
        '-1',
        '1.001',
        'NaN',
        'Infinity',
        '',
        '1,25',
        'abc',
      ]) {
        expect(() => supplierSellingPrice(input, '4'), throwsFormatException);
        expect(() => supplierSellingPrice('10', input), throwsFormatException);
      }
    },
  );
  test('Price range is enforced on both input and resulting total', () {
    expect(supplierSellingPrice('999999996.00', '4'), '1000000000.00');
    expect(
      () => supplierSellingPrice('1000000000.00', '0.01'),
      throwsFormatException,
    );
    expect(
      () => supplierSellingPrice('1000000000.01', '0'),
      throwsFormatException,
    );
    expect(
      () => supplierSellingPrice('999999999999999999999999', '0'),
      throwsFormatException,
    );
  });
}
