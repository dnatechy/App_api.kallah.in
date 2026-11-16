"""Private artifact preparation: no engine, SQL execution or secret output."""
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from werkzeug.security import check_password_hash
from maintenance import prepare_phase1_qa as tool


class QaFixturePreparationTests(unittest.TestCase):
    def build(self, **kwargs):
        return tool.build_fixture('operator_kallah_qa', datetime.now(timezone.utc) + timedelta(days=2), **kwargs)

    def test_real_credentials_digests_explicit_features_and_unclaimed_devices(self):
        sql, private = self.build()
        password_hash = sql.split("'qa-owner@example.invalid','")[1].split("'")[0]
        self.assertTrue(check_password_hash(password_hash, private['password']))
        self.assertNotIn(private['password'], sql)
        codes = [private['activation_key']] + [d['installation_key'] for d in private['devices']]
        self.assertEqual(len(set(codes)), 3)
        for code in codes:
            self.assertRegex(code, r'^[A-HJ-NP-Z2-9]{4}(?:-[A-HJ-NP-Z2-9]{4}){3}$')
            self.assertNotIn(code, sql)
            self.assertIn(hashlib.sha256(code.encode()).hexdigest(), sql)
        self.assertNotIn('INSERT INTO org_auth_sessions', sql)
        self.assertNotIn('INSERT INTO org_device_sqlite_keys', sql)
        self.assertNotIn('activation_claimed_at', sql)
        self.assertNotIn('UPDATE ', sql)
        self.assertNotIn('DELETE ', sql)
        self.assertNotIn('DROP ', sql)
        self.assertIn('inventory.adjust', tool.FEATURES)
        self.assertFalse(any('employee' in f or 'refund' in f for f in tool.FEATURES))

    def test_production_or_injected_database_expiry_and_web_platform_rejected(self):
        future = datetime.now(timezone.utc) + timedelta(days=1)
        for database in ['kallah', 'production', 'x_kallah_qa`; DROP TABLE t', 'x'*65 + '_kallah_qa']:
            with self.assertRaises(ValueError): tool.build_fixture(database, future)
        for expiry in [datetime.now(), datetime.now(timezone.utc) - timedelta(days=1)]:
            with self.assertRaises(ValueError): tool.build_fixture('operator_kallah_qa', expiry)
        with self.assertRaises(ValueError): self.build(second_platform='web')

    def test_files_private_exclusive_and_no_secret_console_output(self):
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / '.kallah-staging-private' / 'run1'
            with patch.object(Path, 'home', return_value=Path(root)):
                console = io.StringIO()
                with contextlib.redirect_stdout(console):
                    result = tool.main(['--database', 'operator_kallah_qa', '--license-expires-at',
                        (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), '--output-directory', str(output)])
                self.assertEqual(result, 0)
                import json
                private = json.loads((output / 'activation-private.json').read_text())
                original = (output / 'activation-private.json').read_bytes()
                self.assertNotIn(private['password'], console.getvalue())
                self.assertNotIn(private['activation_key'], console.getvalue())
                with contextlib.redirect_stdout(console):
                    self.assertEqual(tool.main(['--database', 'operator_kallah_qa', '--license-expires-at',
                        (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), '--output-directory', str(output)]), 2)
                self.assertEqual((output / 'activation-private.json').read_bytes(), original)
                if os.name != 'nt':
                    self.assertEqual(output.stat().st_mode & 0o777, 0o700)
                    self.assertEqual((output / 'activation-private.json').stat().st_mode & 0o777, 0o600)

    def test_web_root_output_rejected_without_writing(self):
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / 'public_html' / 'qa'
            with patch.object(Path, 'home', return_value=Path(root)), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(tool.main(['--database', 'operator_kallah_qa', '--license-expires-at',
                    (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), '--output-directory', str(output)]), 2)
            self.assertFalse(output.exists())
