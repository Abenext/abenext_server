import tempfile
import unittest
from pathlib import Path
from abenext_server.engage_key_setup import initialize_key

class KeySetupTests(unittest.TestCase):
    def test_existing_key_preserved(self):
        with tempfile.TemporaryDirectory() as p:
            pub=initialize_key(p)
            path=Path(p)/"engage-central-signing.key"
            before=path.read_bytes()
            self.assertEqual(initialize_key(p),pub)
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(path.stat().st_mode&0o777,0o600)
    def test_unsafe_key_denied(self):
        with tempfile.TemporaryDirectory() as p:
            path=Path(p)/"engage-central-signing.key"
            path.symlink_to(Path(p)/"missing")
            with self.assertRaises(OSError):initialize_key(p)
