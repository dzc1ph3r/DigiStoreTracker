import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

// Public receiving identifiers only. No API keys or signing keys belong here.
const merchantBinanceId = '776061494';
const merchantBep20Address = '0xa255bef31abe666abc23e89a1c055fdceb5c24ba';

class ReceivingDetailsCard extends StatelessWidget {
  final String Function(String) translate;
  final void Function(String) notify;
  const ReceivingDetailsCard({
    super.key,
    required this.translate,
    required this.notify,
  });

  Future<void> copy(String value) async {
    await Clipboard.setData(ClipboardData(text: value));
    notify(translate('Copied'));
  }

  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(18),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(
                Icons.account_balance_wallet_outlined,
                color: Color(0xffbda4ff),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: Text(
                  translate('Receiving details'),
                  style: const TextStyle(
                    fontSize: 19,
                    fontWeight: FontWeight.bold,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 14),
          const Text(
            'USDT · BNB Smart Chain (BEP20)',
            textDirection: TextDirection.ltr,
          ),
          const SizedBox(height: 6),
          const SelectableText(
            merchantBep20Address,
            textDirection: TextDirection.ltr,
          ),
          TextButton.icon(
            onPressed: () => copy(merchantBep20Address),
            icon: const Icon(Icons.copy_outlined),
            label: Text(translate('Copy BEP20 address')),
          ),
          const Divider(),
          Text(translate('Binance ID')),
          const SelectableText(
            merchantBinanceId,
            textDirection: TextDirection.ltr,
          ),
          TextButton.icon(
            onPressed: () => copy(merchantBinanceId),
            icon: const Icon(Icons.copy_outlined),
            label: Text(translate('Copy Binance ID')),
          ),
          Text(
            translate(
              'These are receiving details. Verify payment before recording a sale.',
            ),
            style: const TextStyle(fontSize: 12, color: Colors.white60),
          ),
        ],
      ),
    ),
  );
}
