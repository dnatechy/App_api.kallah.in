import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from maintenance import inspect_pilot_schema as tool


class Result:
    def __init__(self, rows=(), scalar=None):self.rows,self.value=rows,scalar
    def mappings(self):return iter(self.rows)
    def scalar_one(self):return self.value


class PilotSchemaInspectionTests(unittest.TestCase):
    def test_only_selects_and_no_record_or_default_values_reported(self):
        queries=[]
        class DB:
            def execute(self,query):
                query=str(query);queries.append(query)
                assert query.startswith('SELECT ')
                if 'SELECT DATABASE()' in query:return Result(scalar='PRIVATE_DATABASE')
                if 'information_schema.columns' in query:
                    return Result([dict(table_name='org_users',column_name='user_id',data_type='bigint',
                        column_type='bigint unsigned',is_nullable='NO',numeric_precision=20,numeric_scale=0,character_maximum_length=None)])
                if 'COUNT(*)' in query:return Result(scalar=0)
                return Result()
        report=tool.inspect(DB())
        self.assertIn('org_users',report['columns_not_visible_or_absent'])
        self.assertTrue(report['metadata']['phase01_columns'][0]['unsigned'])
        self.assertNotIn('PRIVATE_DATABASE',str(report))
        self.assertFalse(any('column_default' in query.lower() for query in queries))
        self.assertFalse(any('FROM org_' in query for query in queries))

    def test_connection_failure_is_redacted_and_cannot_imply_missing_tables(self):
        with tempfile.TemporaryDirectory() as root:
            source=Path(root)/'.env';source.write_text('')
            output=io.StringIO()
            with patch.object(tool,'get_engine',side_effect=RuntimeError('PRIVATE_PASSWORD_CONNECTION_STRING')),contextlib.redirect_stdout(output):
                self.assertEqual(tool.main(['--env-file',str(source)]),2)
            self.assertNotIn('PRIVATE_PASSWORD',output.getvalue())
            self.assertIn('UNKNOWN',output.getvalue())
