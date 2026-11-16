import io
import unittest
from contextlib import redirect_stdout,redirect_stderr
from unittest.mock import patch
from maintenance import check_phase1_readiness as tool

class Phase1ReadinessTests(unittest.TestCase):
    def test_readonly_contract_and_safe_failure(self):
        output=io.StringIO()
        with patch.object(tool.foundation,'check',side_effect=tool.foundation.DiagnosticRequired('DB_PERMISSION_DENIED','COLUMNS')),redirect_stdout(output),redirect_stderr(output):
            self.assertEqual(tool.main(),2)
        self.assertIn('DIAGNOSTIC_REQUIRED',output.getvalue())
        self.assertNotIn('TABLES MISSING',output.getvalue())
        self.assertIn('Schema UNKNOWN',output.getvalue())
    def test_metadata_success_is_not_acceptance(self):
        output=io.StringIO()
        with patch.object(tool.foundation,'check',return_value=True) as check,redirect_stdout(output):
            self.assertEqual(tool.main(),0)
        check.assert_called_once_with(tool.REQUIRED,tool.INDEXES)
        self.assertIn('not migration correctness',output.getvalue())
