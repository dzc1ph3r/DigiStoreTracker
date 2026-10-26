"""Desktop CLI for configured Ollama/cloud conversations and private key setup."""

import argparse
import asyncio
import getpass
import json
import sys

from .agent import Copilot
from .context import CloudConsent
from .conversation import Conversation
from .credentials import CloudKeyStore
from .permissions import Policy, ProviderMode
from .providers import CloudProvider, OllamaProvider
from .schemas import CopilotError
from ..platform_paths import app_data_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default=str(app_data_path() / 'store.sqlite3'),
                        help='Existing local ledger; defaults to the standard DigiBytes data location and is checked before model calls.')
    parser.add_argument('--question', help='Business question, redacted before model context.')
    parser.add_argument('--require-evidence', action='store_true', help='Reject answers without fresh tool evidence; otherwise allow clearly labeled general guidance.')
    parser.add_argument('--mode', choices=[mode.value for mode in ProviderMode], default=ProviderMode.LOCAL_ONLY.value)
    parser.add_argument('--ollama-model', '--local-model', dest='ollama_model',
                        help='Installed Ollama model, including cloud-backed tags when cloud use is explicitly authorized. No model download.')
    parser.add_argument('--local-endpoint', default='http://127.0.0.1:11434')
    parser.add_argument('--cloud-model', help='Explicit model ID supported by the configured cloud endpoint.')
    parser.add_argument('--cloud-endpoint', help='Full HTTPS Chat Completions endpoint. No embedded credentials.')
    parser.add_argument('--allow-cloud', action='store_true', help='Enable cloud routing in application policy.')
    parser.add_argument('--consent-cloud', action='store_true', help='Consent to sending this redacted question and minimized aggregate tool results to the cloud endpoint.')
    parser.add_argument('--allow-balances', action='store_true', help='Enable the tracked account-balance tool.')
    parser.add_argument('--share-balances', action='store_true', help='Additionally consent to sharing balances in this cloud conversation.')
    parser.add_argument('--allow-drafts', action='store_true', help='Enable non-executable price previews.')
    parser.add_argument('--share-drafts', action='store_true', help='Additionally consent to sharing minimal price-preview values with cloud.')
    keys = parser.add_mutually_exclusive_group()
    keys.add_argument('--set-cloud-key', action='store_true', help='Prompt privately and save the key in the OS credential store; no model request.')
    keys.add_argument('--delete-cloud-key', action='store_true', help='Remove the configured endpoint key from the OS credential store.')
    args = parser.parse_args()
    try:
        if args.set_cloud_key or args.delete_cloud_key:
            if not args.cloud_endpoint:
                parser.error('--cloud-endpoint is required for key management')
            vault = CloudKeyStore(args.cloud_endpoint)
            if args.set_cloud_key:
                if not sys.stdin.isatty():
                    raise CopilotError('interactive_key_required', 'Set cloud keys from an interactive terminal; do not pass keys as command arguments.')
                vault.set(getpass.getpass('Cloud API key (hidden): '))
            else:
                vault.delete()
            print('Cloud key updated in the system credential store. No model request was made.')
            return 0
        if not args.question:
            parser.error('--question is required for conversations')
        policy = Policy(mode=ProviderMode(args.mode), cloud_sharing_enabled=args.allow_cloud,
                        allow_balances=args.allow_balances, allow_drafts=args.allow_drafts)
        consent = CloudConsent(args.consent_cloud, args.share_balances, args.share_drafts)
        providers = []
        if args.ollama_model:
            providers.append(OllamaProvider(args.ollama_model, args.local_endpoint,
                allow_cloud=args.allow_cloud and args.consent_cloud and policy.mode != ProviderMode.LOCAL_ONLY))
        if args.cloud_model:
            if not args.cloud_endpoint:
                parser.error('--cloud-endpoint is required with --cloud-model')
            vault = CloudKeyStore(args.cloud_endpoint)
            providers.append(CloudProvider(args.cloud_model, args.cloud_endpoint, key=vault.get))
        if not providers:
            parser.error('configure --ollama-model or --cloud-model before asking a question')

        def status(event):
            # Explicit data-sharing indicator; no prompts, amounts or credentials.
            print(f'[{event.locality}] {event.kind}' + (f' {event.tool}' if event.tool else ''), file=sys.stderr)
        conversation = Conversation(Copilot(args.database, policy=policy), providers, consent=consent, on_event=status)
        answer = asyncio.run(conversation.ask(args.question, require_evidence=args.require_evidence))
        print(json.dumps(answer.to_dict(), ensure_ascii=False, indent=2))
        return 0
    except CopilotError as exc:
        print(json.dumps(dict(ok=False, code=exc.code, error=str(exc))), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
