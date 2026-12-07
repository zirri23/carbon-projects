"""A native fork can use the last completed turn even while its source is still active."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'provider'), str(ROOT / 'host')]
from continuation_host import cutoff_at_source


class ContinuationCutoff(unittest.TestCase):
    def setUp(self):
        parent = TemporaryDirectory()
        self.addCleanup(parent.cleanup)
        self.source = Path(parent.name) / 'fixture.jsonl'
        self.completed = str(uuid.uuid4())
        self.next_turn = str(uuid.uuid4())

    def add(self, kind, tid):
        with self.source.open('a') as stream:
            stream.write(json.dumps({'type': 'event_msg', 'payload': {'type': kind, 'turn_id': tid}}) + '\n')

    def test_latest_completion_agrees_with_native_metadata(self):
        self.add('task_started', self.completed)
        self.add('task_complete', self.completed)
        self.assertEqual(cutoff_at_source(self.source, self.completed), (self.completed, False))
        self.assertIsNone(cutoff_at_source(self.source, self.next_turn))

    def test_later_unfinished_or_interrupted_turn_is_excluded(self):
        self.add('task_complete', self.completed)
        self.add('task_started', self.next_turn)
        self.assertEqual(cutoff_at_source(self.source, self.completed), (self.completed, True))
        self.add('turn_aborted', self.next_turn)
        self.assertEqual(cutoff_at_source(self.source, self.completed), (self.completed, True))
        self.add('task_complete', self.next_turn)
        self.assertIsNone(cutoff_at_source(self.source, self.completed))

    def test_source_with_no_verified_completion_yields_no_fork(self):
        self.add('task_started', self.next_turn)
        self.assertIsNone(cutoff_at_source(self.source, self.next_turn))
