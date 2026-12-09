import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import mirror


class Validation(unittest.TestCase):
    def test_digest_rejects_equal_length_corruption(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture"
            path.write_bytes(b"abc")
            record = {"contentLength": 3, "md5": base64.b64encode(hashlib.md5(b"abc").digest()).decode()}
            self.assertEqual(mirror.digest(path, record), hashlib.sha256(b"abc").hexdigest())
            path.write_bytes(b"xyz")
            with self.assertRaisesRegex(ValueError, "MD5"):
                mirror.digest(path, record)
            path.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "byte count"):
                mirror.digest(path, record)

    def test_mixed_rollout_cannot_build(self):
        def fake(channel):
            _, group, arch, _, _ = channel
            return group, {"arch": arch, "version": "1.0.1" if group == "linux" else "1.0.0"}
        with patch.object(mirror, "resolve", side_effect=fake):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                mirror.discover()
