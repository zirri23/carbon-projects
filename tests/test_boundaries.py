"""Offline tests for source selection and first-party Mac task input."""
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "provider")]

import auth_recovery
import desktop_input
import scope


class SourceSelection(unittest.TestCase):
    def test_manifest_can_be_selected(self):
        scope.valid_name("package.json")
        scope.check_text(b'{"name":"sample","private":true}')

    def test_sensitive_name_and_contents_are_rejected(self):
        with self.assertRaises(ValueError):
            scope.valid_name(".env")
        with self.assertRaises(ValueError):
            scope.check_text(b'{"client_' + b'secret":"synthetic-example-value"}')


class NativeRequest(unittest.TestCase):
    def test_exact_text_is_projected(self):
        source = str(uuid.uuid4())
        message = "Review the camera count for A & B."
        envelope = (f"<codex_delegation><source_thread_id>{source}</source_thread_id>"
                    "<input>Review the camera count for A &amp; B.</input></codex_delegation>")
        self.assertEqual(desktop_input.envelope(envelope), (source, message))

    def test_unrelated_content_is_refused(self):
        value = (f"<codex_delegation><source_thread_id>{uuid.uuid4()}</source_thread_id>"
                 "<input>Request</input><other>Private attachment</other></codex_delegation>")
        with self.assertRaises(ValueError):
            desktop_input.envelope(value)


class ChildAuthentication(unittest.TestCase):
    def test_recovery_cannot_duplicate_a_submitted_task(self):
        receipt = {"provider_status":"ERROR", "num_turns":0, "init_seen":False,
                   "input_may_have_been_written":False, "usage":dict.fromkeys(("total_tokens","input_tokens","output_tokens","thinking_tokens","cache_read_tokens"),0)}
        evidence = True
        self.assertTrue(auth_recovery.eligible("read_only_child", None, receipt, 1, evidence))
        for change in ({"init_seen":True}, {"input_may_have_been_written":True},
                       {"num_turns":1}, {"usage":{"total_tokens":1}}):
            with self.subTest(change=change):
                self.assertFalse(auth_recovery.eligible("read_only_child",None,{**receipt,**change},1,evidence))


if __name__ == "__main__":
    unittest.main()
