from decimal import Decimal
import contextlib
import io
import unittest
from unittest.mock import patch
from maintenance import verify_database_backup as tool


class Cursor:
    def __init__(self, rows):self.rows=rows
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def execute(self,sql):self.sql=sql;assert sql.startswith('SELECT ')
    def __iter__(self):return iter(self.rows)
    def fetchall(self):return [('records',)] if "table_type='BASE TABLE'" in self.sql else []


class DB:
    def __init__(self,rows):self.rows=rows
    def cursor(self,*args):return Cursor(self.rows)


class BackupVerificationTests(unittest.TestCase):
    def test_exact_typed_duplicate_rows_without_order_or_plaintext_storage(self):
        first=DB([(1,Decimal('12.00'),b'wrapped'),(2,None,'PRIVATE_RECORD')])
        second=DB(list(reversed(first.rows)))
        with patch.object(tool,'_metadata',return_value={k:[] for k in tool.QUERIES}):
            self.assertEqual(tool.compare(first,second),(1,2))
            for rows in [first.rows[:1],first.rows+[first.rows[0]],[(1,Decimal('12.01'),b'wrapped'),first.rows[1]]]:
                with self.assertRaises(tool.Mismatch):tool.compare(first,DB(rows))

    def test_metadata_difference_is_not_ignored_to_pass_restore(self):
        first={k:[] for k in tool.QUERIES};second={**first,'columns':[b'different']}
        with patch.object(tool,'_metadata',side_effect=[first,second]),self.assertRaises(tool.Mismatch):
            tool.compare(DB([]),DB([]))

    def test_connection_failures_do_not_expose_credentials_or_records(self):
        output=io.StringIO()
        with patch.object(tool.pymysql,'connect',side_effect=RuntimeError('PRIVATE_PASSWORD')),contextlib.redirect_stdout(output):
            self.assertEqual(tool.main(['--source-cnf','private','--source-database','db',
                '--restore-cnf','other','--restore-database','recovery']),2)
        self.assertNotIn('PRIVATE_PASSWORD',output.getvalue())
