"""Parse supplier catalogs without changing inventory until preview is confirmed."""

import csv
from dataclasses import dataclass
import io
from pathlib import Path
import re
import unicodedata

from .i18n import tr
from .store import money, normalize_number, quantity


MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 10_000
REQUIRED = ('name', 'cost', 'price', 'information', 'purchase_instructions')
HEADINGS = {
    'name': 'Product name', 'cost': "Supplier's price", 'price': 'Reseller price',
    'information': 'Product description', 'purchase_instructions': 'Purchase guide',
}
ALIASES = {
    'name': ('product name', 'name', 'product', 'اسم المنتج', 'الاسم'),
    'cost': ("supplier's price", 'supplier price', 'unit cost', 'cost', 'purchase price', 'سعر المورد', 'تكلفة الوحدة'),
    'price': ('reseller price', 'resale price', 'unit sale price', 'sale price', 'price', 'سعر البيع', 'سعر الموزع'),
    'information': ('product description', 'description', 'product information', 'information', 'وصف المنتج', 'معلومات المنتج'),
    'purchase_instructions': ('purchase guide', 'how to purchase', 'purchase instructions', 'دليل الشراء', 'كيفية الشراء'),
    'currency': ('currency', 'العملة'), 'stock': ('stock', 'opening stock', 'initial stock', 'المخزون'),
    'category': ('category', 'الفئة'),
}


def header_key(value):
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', value).casefold())


LOOKUP = {header_key(alias): key for key, aliases in ALIASES.items() for alias in aliases}


class CsvImportError(ValueError):
    def __init__(self, key, **values):
        self.key, self.values = key, values
        super().__init__(tr('en', key, **values))

    def translated(self, language):
        return tr(language, self.key, **self.values)


@dataclass(frozen=True)
class ProductRow:
    line: int
    name: str
    cost: int
    price: int
    information: str
    purchase_instructions: str
    currency: str
    stock: int = 0
    category: str = ''


@dataclass(frozen=True)
class Issue:
    line: int
    message: str


@dataclass
class Preview:
    rows: list[ProductRow]
    issues: list[Issue]


def csv_money(value):
    value = normalize_number(value)
    # Semicolon-delimited spreadsheets commonly use a comma decimal separator.
    if value.count(',') == 1 and '.' not in value:
        value = value.replace(',', '.')
    return money(value)


def read_products(path, currency='USD'):
    if currency not in ('USD', 'DZD'):
        raise ValueError('Choose USD or DZD.')
    with Path(path).open('rb') as file:
        data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise CsvImportError('CSV files must be 5 MB or smaller.')
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise CsvImportError('Save the CSV as UTF-8 and try again.') from None
    if '\x00' in text:
        raise CsvImportError('This file is not a valid text CSV.')
    text = text.lstrip('\r\n')
    if not text.strip():
        raise CsvImportError('The CSV file is empty.')
    try:
        dialect = csv.Sniffer().sniff(text.splitlines()[0], delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text, newline=''), dialect, strict=True)
    rows, issues = [], []
    try:
        headings = next(reader)
        columns = {}
        for index, heading in enumerate(headings):
            key = LOOKUP.get(header_key(heading))
            if key in columns:
                raise CsvImportError('Multiple CSV columns map to the same product field.')
            if key:
                columns[key] = index
        missing = [HEADINGS[key] for key in REQUIRED if key not in columns]
        if missing:
            raise CsvImportError('Missing CSV columns: {columns}.', columns=', '.join(missing))
        count = 0
        while True:
            line = reader.line_num + 1
            values = next(reader, None)
            if values is None:
                break
            if not any(value.strip() for value in values):
                continue
            count += 1
            if count > MAX_ROWS:
                raise CsvImportError('CSV files can contain at most 10,000 products.')
            if len(values) != len(headings):
                issues.append(Issue(line, 'The row has a different number of fields than the header.'))
                continue
            item = {key: values[index].strip() for key, index in columns.items()}
            try:
                if not item['name']:
                    raise ValueError('Product name is required.')
                row_currency = item.get('currency', '').upper() or currency
                if row_currency not in ('USD', 'DZD'):
                    raise ValueError('Choose USD or DZD.')
                stock_text = normalize_number(item.get('stock', '') or '0')
                stock = 0 if stock_text == '0' else quantity(stock_text)
                rows.append(ProductRow(line, item['name'], csv_money(item['cost']), csv_money(item['price']),
                    item['information'], item['purchase_instructions'], row_currency, stock, item.get('category', '')))
            except ValueError as exc:
                issues.append(Issue(line, str(exc)))
    except csv.Error:
        raise CsvImportError('Invalid CSV format near row {row}.', row=reader.line_num) from None
    if not rows and not issues:
        raise CsvImportError('The CSV contains no products.')
    return Preview(rows, issues)
