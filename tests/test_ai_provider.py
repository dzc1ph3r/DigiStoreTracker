"""Provider-independent contracts and pure privacy-aware routing tests."""

from dataclasses import FrozenInstanceError
import unittest

from digibytes.ai import CopilotError, Policy, ProviderMode, ToolCall
from digibytes.ai.provider import Locality, Message, ModelResponse, ProviderSpec, select_provider


class ProviderPolicyTests(unittest.TestCase):
    def setUp(self):
        self.local = ProviderSpec('local-test', Locality.LOCAL, True)
        self.cloud = ProviderSpec('cloud-test', Locality.CLOUD, True)

    def test_local_only_never_silently_selects_cloud(self):
        self.assertEqual(select_provider((self.local, self.cloud), Policy()), self.local)
        with self.assertRaises(CopilotError) as caught:
            select_provider((self.cloud,), Policy(cloud_sharing_enabled=True), conversation_cloud_consent=True)
        self.assertEqual(caught.exception.code, 'provider_unavailable')

    def test_automatic_requires_both_sharing_setting_and_conversation_consent(self):
        for sharing, consent in ((False, False), (False, True), (True, False)):
            with self.assertRaises(CopilotError) as caught:
                select_provider((self.cloud,), Policy(mode=ProviderMode.AUTOMATIC, cloud_sharing_enabled=sharing),
                                conversation_cloud_consent=consent)
            self.assertEqual(caught.exception.code, 'cloud_consent_required')
        policy = Policy(mode=ProviderMode.AUTOMATIC, cloud_sharing_enabled=True)
        self.assertEqual(select_provider((self.cloud,), policy, conversation_cloud_consent=True), self.cloud)
        self.assertEqual(select_provider((self.local, self.cloud), policy, conversation_cloud_consent=True), self.local)

    def test_unverified_tool_calling_provider_is_not_selected(self):
        unverified = ProviderSpec('unverified', Locality.LOCAL)
        with self.assertRaises(CopilotError):
            select_provider((unverified,), Policy())

    def test_cloud_only_does_not_silently_switch_to_local(self):
        with self.assertRaises(CopilotError):
            select_provider((self.local,), Policy(mode=ProviderMode.CLOUD_ONLY, cloud_sharing_enabled=True),
                            conversation_cloud_consent=True)

    def test_provider_response_normalizes_calls_to_an_immutable_tuple(self):
        calls = [ToolCall('one', 'get_exchange_rate', {})]
        response = ModelResponse(tool_calls=calls)
        calls.clear()
        self.assertEqual(len(response.tool_calls), 1)
        with self.assertRaises(FrozenInstanceError):
            response.text = 'changed'
        with self.assertRaises(CopilotError):
            ModelResponse(tool_calls=[ToolCall(str(i), 'get_exchange_rate', {}) for i in range(9)])

    def test_malformed_policy_and_messages_are_rejected(self):
        for build in (lambda: Policy(mode='automatic'), lambda: Policy(allow_drafts=1),
                      lambda: Message('administrator', 'text'), lambda: Message('user', 'x' * 16_001)):
            with self.assertRaises(CopilotError):
                build()
