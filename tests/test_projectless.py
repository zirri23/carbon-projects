from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'provider'))
import domain
import projectless


class ProjectlessText(unittest.TestCase):
    def test_activation_preserves_the_first_time(self):
        with TemporaryDirectory() as scratch:
            state = Path(scratch)
            self.assertFalse(projectless.available(state, str(uuid.uuid4())))
            projectless.activate(state)
            marker = state / 'projectless-activation.json'
            first = marker.read_bytes()
            self.assertGreater(domain.load(marker)['since_ms'], 0)
            projectless.activate(state)
            self.assertEqual(marker.read_bytes(), first)

    def test_binding_refuses_to_add_file_access(self):
        with TemporaryDirectory() as scratch:
            state = Path(scratch)
            chat = str(uuid.uuid4())
            directory = state / 'chats' / chat
            directory.mkdir(parents=True)
            domain.dump(directory / 'projectless-text.json', {})
            with self.assertRaisesRegex(ValueError, 'empty workspace'):
                domain.bind(state, chat, None, None, ['app.py'], [], None)
            self.assertFalse((directory / 'binding.json').exists())
