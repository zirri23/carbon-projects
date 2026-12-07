"""Local command parsing and native provenance checks, with no network or account."""
from pathlib import Path
import sys
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'provider'))
import inchat_control as controls


class InChatControls(unittest.TestCase):
    @staticmethod
    def turn(role, text):
        return {'role': role, 'content': [{'type': 'input_text', 'text': text}]}

    def test_native_command_is_the_final_user_item(self):
        message = self.turn('user', 'Open Standard Codex')
        self.assertEqual(controls.candidate([message]), ('Open Standard Codex', ('handoff', '')))
        for item in (self.turn('assistant', 'Open Standard Codex'),
                     {'type': 'function_call_output', 'output': 'Open Standard Codex'}):
            with self.subTest(item=item):
                self.assertIsNone(controls.candidate([message, item]))

    def test_forwarded_action_asks_for_direct_confirmation(self):
        envelope = (f'<codex_delegation><source_thread_id>{uuid.uuid4()}</source_thread_id>'
                    '<input>Confirm restore Standard default</input></codex_delegation>')
        item = {'type': 'function_call_output', 'namespace': 'codex_app',
                'name': 'send_message_to_thread', 'output': envelope}
        self.assertEqual(controls.candidate([item])[1], ('type_directly', ''))

    def test_commands_do_not_match_regular_project_work(self):
        self.assertIsNone(controls.command('Explain how Open Standard Codex works.'))
        self.assertEqual(controls.command('Find Standard chats cameras'), ('search', 'cameras'))
        self.assertEqual(controls.command('Open Standard chat broken'), ('usage', ''))
        self.assertEqual(controls.command('Restore Standard default'), ('restore', ''))
        self.assertEqual(controls.command('Confirm restore Standard default'), ('confirm', ''))

    def test_link_comes_from_a_valid_native_id(self):
        ident = str(uuid.uuid4())
        self.assertTrue(controls.link(ident, 'Camera [Tools]').endswith(f'(codex://threads/{ident})'))
        self.assertIn('Camera \\[Tools\\]', controls.link(ident, 'Camera [Tools]'))
        with self.assertRaises(ValueError):
            controls.link('https://example.org', 'Click here')
