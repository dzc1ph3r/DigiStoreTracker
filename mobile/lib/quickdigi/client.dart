import 'dart:convert';
import 'dart:io';
import '../supplier_pricing.dart';

const quickDigiBase = 'https://api.quickdigi.store/api/v1';

class SupplierException implements Exception {
  final String message;
  final int? status;
  final String? code, requestId;
  const SupplierException(
    this.message, {
    this.status,
    this.code,
    this.requestId,
  });
  String describe(String Function(String) translate) =>
      '${translate(message)}${requestId == null ? '' : '\n${translate('Request ID')}: $requestId'}';
  @override
  String toString() => describe((message) => message);
}

/// Remove copy/paste formatting, preserving the secret's case and characters.
/// This validates input, not whether QuickDigi has issued or revoked a key.
String normalizeQuickDigiKey(String input) {
  var value = input
      .replaceAll(
        RegExp('[\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]'),
        '',
      )
      .trim();
  for (var pass = 0; pass < 3; pass++) {
    final before = value;
    value = value
        .replaceFirst(RegExp(r'^X-API-Key\s*:\s*', caseSensitive: false), '')
        .trim();
    if (value.length >= 2 &&
        ['"', "'", '`'].contains(value[0]) &&
        value.endsWith(value[0])) {
      value = value.substring(1, value.length - 1).trim();
    }
    if (before == value) break;
  }
  if (value.isEmpty) {
    throw const SupplierException('Enter your QuickDigi API key.');
  }
  if (value.length > 4096 || !RegExp(r'^[\x21-\x7e]+$').hasMatch(value)) {
    throw const SupplierException(
      'Paste one complete API key without spaces, line breaks, or surrounding messages.',
    );
  }
  final prefix = value.startsWith('qd_rk_')
      ? 'qd_rk_'
      : value.startsWith('rk_')
      ? 'rk_'
      : null;
  if (prefix != null) {
    final separator = value.indexOf('.');
    if (separator == -1) {
      throw const SupplierException(
        'This is a public key ID, not the API secret. Use Copy API Key in the private QuickDigi API panel.',
      );
    }
    if (separator <= prefix.length || separator == value.length - 1) {
      throw const SupplierException(
        'The API key is incomplete. Copy the complete secret from QuickDigi.',
      );
    }
  }
  return value;
}

class ApiReply {
  final int status;
  final Map<String, dynamic> body;
  final String? requestId;
  const ApiReply(this.status, this.body, [this.requestId]);
}

typedef SupplierTransport =
    Future<ApiReply> Function(
      String method,
      String path,
      Map<String, dynamic>? body,
      Map<String, String> headers,
    );

Future<ApiReply> supplierHttp(
  String method,
  String path,
  Map<String, dynamic>? body,
  Map<String, String> headers,
) async {
  final http = HttpClient()..connectionTimeout = const Duration(seconds: 15);
  try {
    final uri = path == '/health/ready'
        ? Uri.parse('https://api.quickdigi.store/health/ready')
        : Uri.parse('$quickDigiBase$path');
    final request = await http
        .openUrl(method, uri)
        .timeout(const Duration(seconds: 20));
    request.followRedirects = false;
    headers.forEach((key, value) => request.headers.set(key, value));
    request.headers.set('Accept', 'application/json');
    if (body != null) {
      request.headers.contentType = ContentType.json;
      request.write(jsonEncode(body));
    }
    final response = await request.close().timeout(const Duration(seconds: 30));
    final bytes = <int>[];
    await for (final chunk in response.timeout(const Duration(seconds: 30))) {
      bytes.addAll(chunk);
      if (bytes.length > 4 * 1024 * 1024) {
        throw const SupplierException('QuickDigi response is too large.');
      }
    }
    Map<String, dynamic> result;
    try {
      result = Map<String, dynamic>.from(jsonDecode(utf8.decode(bytes)) as Map);
    } catch (_) {
      throw SupplierException(
        'QuickDigi returned an invalid response (HTTP ${response.statusCode}).',
      );
    }
    return ApiReply(
      response.statusCode,
      result,
      response.headers.value('x-request-id'),
    );
  } on SupplierException {
    rethrow;
  } catch (_) {
    throw const SupplierException(
      'Cannot reach QuickDigi. Check saved orders before retrying a purchase.',
    );
  } finally {
    http.close(force: true);
  }
}

int supplierPrice(dynamic value) {
  if (value is! String || !RegExp(r'^\d+\.\d{2}$').hasMatch(value)) {
    throw const SupplierException(
      'QuickDigi returned an invalid product price.',
    );
  }
  try {
    return parsePriceCents(value);
  } on FormatException {
    throw const SupplierException(
      'QuickDigi returned an invalid product price.',
    );
  }
}

class SupplierProduct {
  final String id, name, description, fingerprint, instructions;
  final int cost, minimum, maximum;
  final int? stock;
  final bool available;
  const SupplierProduct({
    required this.id,
    required this.name,
    required this.description,
    required this.fingerprint,
    required this.instructions,
    required this.cost,
    required this.minimum,
    required this.maximum,
    required this.stock,
    required this.available,
  });

  factory SupplierProduct.fromJson(Map<String, dynamic> value) {
    final id = value['id'];
    final name = value['name'];
    final fingerprint = value['price_fingerprint'];
    final limits = value['quantity_limits'];
    final stock = value['stock'];
    final inputs = value['required_inputs'];
    if (id is! String ||
        id.isEmpty ||
        name is! String ||
        name.isEmpty ||
        value['currency'] != 'USDT' ||
        fingerprint is! String ||
        !RegExp(r'^[0-9a-f]{64}$').hasMatch(fingerprint) ||
        limits is! Map ||
        limits['minimum'] is! int ||
        limits['maximum'] is! int ||
        limits['minimum'] < 1 ||
        limits['maximum'] < limits['minimum'] ||
        (stock != null && (stock is! int || stock < 0)) ||
        value['available'] is! bool ||
        (inputs != null &&
            (inputs is! Map ||
                (inputs['required'] is List &&
                    (inputs['required'] as List).isNotEmpty) ||
                (inputs['properties'] is Map &&
                    (inputs['properties'] as Map).isNotEmpty)))) {
      throw const SupplierException(
        'QuickDigi returned an unsupported product.',
      );
    }
    return SupplierProduct(
      id: id,
      name: name,
      description: value['description'] as String? ?? '',
      fingerprint: fingerprint,
      instructions: value['purchase_instructions'] as String? ?? '',
      cost: supplierPrice(value['unit_price_usdt']),
      minimum: limits['minimum'] as int,
      maximum: limits['maximum'] as int,
      stock: stock as int?,
      available: value['available'] as bool,
    );
  }

  Map<String, dynamic> purchaseBody(int quantity) {
    if (!available ||
        quantity < minimum ||
        quantity > maximum ||
        quantity > 100 ||
        (stock != null && quantity > stock!) ||
        cost * quantity >= 1500) {
      throw const SupplierException(
        'Quantity or supplier order value is outside the current purchase limits (total below 15 USDT).',
      );
    }
    return {
      'product_id': id,
      'quantity': quantity,
      'unit_price_usdt': formatPriceCents(cost),
      'price_fingerprint': fingerprint,
      'inputs': <String, dynamic>{},
    };
  }
}

class QuickDigiClient {
  final Future<String?> Function() key;
  final SupplierTransport transport;
  final DateTime Function() now;
  DateTime? blockedUntil;
  DateTime? window;
  int requests = 0;
  QuickDigiClient({
    required this.key,
    SupplierTransport? transport,
    DateTime Function()? now,
  }) : transport = transport ?? supplierHttp,
       now = now ?? DateTime.now;

  Future<Map<String, dynamic>> request(
    String method,
    String path, {
    Map<String, dynamic>? body,
    String? idempotencyKey,
    bool authenticated = true,
  }) async {
    final time = now().toUtc();
    if (blockedUntil != null && time.isBefore(blockedUntil!)) {
      throw const SupplierException(
        'QuickDigi rate limit reached. Wait at least one minute before refreshing.',
      );
    }
    final currentWindow = DateTime.utc(
      time.year,
      time.month,
      time.day,
      time.hour,
      time.minute,
    );
    if (window != currentWindow) {
      window = currentWindow;
      requests = 0;
    }
    if (requests >= 55) {
      throw const SupplierException(
        'QuickDigi request budget reached. Wait for the next minute.',
      );
    }
    final headers = <String, String>{};
    if (authenticated) {
      final secret = await key();
      if (secret == null || secret.trim().isEmpty) {
        throw const SupplierException('Connect your QuickDigi API key first.');
      }
      headers['X-API-Key'] = normalizeQuickDigiKey(secret);
    }
    if (idempotencyKey != null) headers['Idempotency-Key'] = idempotencyKey;
    requests++;
    final reply = await transport(method, path, body, headers);
    if (reply.status < 200 || reply.status >= 300) {
      if (reply.status == 429) {
        blockedUntil = time.add(const Duration(seconds: 61));
      }
      final error = reply.body['error'];
      final rawCode = error is Map ? error['code'] : null;
      final rawId =
          (error is Map ? error['request_id'] : null) ?? reply.requestId;
      // Never reflect arbitrary upstream text, credentials, or delivery contents.
      final code =
          rawCode is String &&
              !rawCode.contains(headers['X-API-Key'] ?? '\u0000') &&
              RegExp(r'^[a-z_]{1,80}$').hasMatch(rawCode)
          ? rawCode
          : 'request_failed';
      final requestId =
          rawId is String &&
              !rawId.contains(headers['X-API-Key'] ?? '\u0000') &&
              RegExp(r'^[a-zA-Z0-9_.:-]{1,120}$').hasMatch(rawId)
          ? rawId
          : null;
      final message = switch (reply.status) {
        401 =>
          'QuickDigi rejected this key (401). Copy a complete active API secret from @QuickDigiBot and reconnect. Regenerate it if it was lost or revoked.',
        403 =>
          'QuickDigi denied access (403). Check the key permissions and account status in the private API panel.',
        _ => 'QuickDigi HTTP ${reply.status}: $code',
      };
      throw SupplierException(
        message,
        status: reply.status,
        code: code,
        requestId: requestId,
      );
    }
    return reply.body;
  }

  Future<Map<String, dynamic>> balance() async {
    final value = await request('GET', '/balance');
    if (value['currency'] != 'USDT' ||
        !['available_usdt', 'reserved_usdt'].every(
          (key) =>
              value[key] is String &&
              RegExp(r'^\d+\.\d{8}$').hasMatch(value[key] as String),
        )) {
      throw const SupplierException(
        'QuickDigi returned an invalid wallet balance.',
      );
    }
    return value;
  }

  Future<List<SupplierProduct>> products() async {
    final products = <SupplierProduct>[];
    final seen = <int>{};
    var after = 0;
    while (true) {
      if (!seen.add(after) || seen.length > 50) {
        throw const SupplierException(
          'QuickDigi returned invalid catalog pagination.',
        );
      }
      final page = await request('GET', '/products?limit=100&after=$after');
      if (page['items'] is! List) {
        throw const SupplierException('QuickDigi returned an invalid catalog.');
      }
      for (final item in page['items'] as List) {
        products.add(
          SupplierProduct.fromJson(Map<String, dynamic>.from(item as Map)),
        );
      }
      final next = page['next_after'];
      if (next == null) break;
      if (next is! int || next <= after) {
        throw const SupplierException(
          'QuickDigi returned invalid catalog pagination.',
        );
      }
      after = next;
    }
    return products;
  }

  Future<SupplierProduct> freshProduct(String id) async {
    final value = await request('GET', '/products/${Uri.encodeComponent(id)}');
    final product = SupplierProduct.fromJson(value);
    if (product.id != id) {
      throw const SupplierException('QuickDigi returned a different product.');
    }
    return product;
  }

  Future<void> ready() async {
    final value = await request('GET', '/health/ready', authenticated: false);
    if (value['status'] != 'ready' || value['purchasing_enabled'] != true) {
      throw const SupplierException(
        'QuickDigi purchasing is currently unavailable.',
      );
    }
  }

  Future<Map<String, dynamic>> purchase(
    String originalBody,
    String identity,
  ) async {
    if (!RegExp(r'^[A-Za-z0-9_.:-]{8,128}$').hasMatch(identity)) {
      throw const SupplierException('Invalid saved purchase identity.');
    }
    return request(
      'POST',
      '/orders',
      body: Map<String, dynamic>.from(jsonDecode(originalBody) as Map),
      idempotencyKey: identity,
    );
  }

  Future<Map<String, dynamic>> order(String id) =>
      request('GET', '/orders/${Uri.encodeComponent(id)}');
  Future<Map<String, dynamic>> delivery(String id) async {
    final value = await request(
      'GET',
      '/orders/${Uri.encodeComponent(id)}/delivery',
    );
    if (value['order_id'] != id ||
        value['items'] is! List ||
        !(value['items'] as List).every((item) => item is String)) {
      throw const SupplierException(
        'QuickDigi returned invalid delivery content.',
      );
    }
    return value;
  }
}
