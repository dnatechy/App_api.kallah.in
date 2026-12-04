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


    def test_environment_database_targets_and_unique_credentials_are_required(self):
        values = {
            "DB_NAME_DEV": "dnatechy_kallah",
            "DB_NAME_TST": "dnatechy_kallah_tst",
            "DB_NAME_PRD": "dnatechy_kallah_prd",
            "DB_USER_DEV": "dev_user", "DB_PASSWORD_DEV": "dev_password",
            "DB_USER_TST": "tst_user", "DB_PASSWORD_TST": "tst_password",
            "DB_USER_PRD": "prd_user", "DB_PASSWORD_PRD": "prd_password",
            "DB_HOST": "localhost", "DB_PORT": "3306", "DB_CHARSET": "utf8mb4",
        }
        configs = tool._environment_configs(values)
        self.assertEqual(configs["PRD"]["database"], "dnatechy_kallah_prd")
        values["DB_NAME_PRD"] = "dnatechy_kallah"
        with self.assertRaises(ValueError):
            tool._environment_configs(values)
        values["DB_NAME_PRD"] = "dnatechy_kallah_prd"
        values["DB_USER_PRD"] = "dev_user"
        with self.assertRaises(ValueError):
            tool._environment_configs(values)

    def test_schema_comparison_reports_exact_metadata_differences_only(self):
        baseline = {
            "tables": [{"table_name": "org_tenants", "table_type": "BASE TABLE"}],
            "columns": [{"table_name": "org_tenants", "column_name": "branch_id", "column_type": "bigint"}],
            "indexes": [], "foreign_keys": [], "constraints": [],
            "triggers": [], "routines": [], "events": [],
        }
        candidate = {
            **baseline,
            "columns": [{"table_name": "org_tenants", "column_name": "branch_id", "column_type": "int"}],
        }
        diff = tool._schema_difference(baseline, candidate)
        self.assertEqual(diff["columns"]["missing_from_environment_count"], 1)
        self.assertEqual(diff["columns"]["extra_in_environment_count"], 1)
        self.assertNotIn("org_branches", str(diff))


    def test_environment_comparison_loads_dotenv_values_and_redacts_error_class(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / ".env"
            source.write_text("")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(
                    tool.main(["--env-file", str(source), "--compare-environments"]),
                    2,
                )
            # This proves dotenv_values is imported and executed. Before the
            # fix this path raised NameError before it could validate DB config.
            self.assertIn("ENVIRONMENT_SCHEMA_COMPARISON_FAILED: DB_NAME_DEV is missing or does not match the approved target", output.getvalue())
            self.assertNotIn("NameError", output.getvalue())
            self.assertIn("No database changes made", output.getvalue())
            self.assertNotIn("password", output.getvalue().lower())


    def test_missing_environment_database_credentials_are_named_without_values(self):
        with self.assertRaises(tool.SafeConfigError) as caught:
            tool._environment_configs({
                "DB_NAME_DEV": "dnatechy_kallah",
                "DB_NAME_TST": "dnatechy_kallah_tst",
                "DB_NAME_PRD": "dnatechy_kallah_prd",
            })
        self.assertIn("DB_USER_DEV or DB_PASSWORD_DEV is missing", str(caught.exception))
        self.assertNotIn("password-value", str(caught.exception))

    def test_duplicate_database_users_have_safe_actionable_diagnostic(self):
        values = {
            "DB_NAME_DEV": "dnatechy_kallah",
            "DB_NAME_TST": "dnatechy_kallah_tst",
            "DB_NAME_PRD": "dnatechy_kallah_prd",
            "DB_USER_DEV": "same_user", "DB_PASSWORD_DEV": "dev_password",
            "DB_USER_TST": "same_user", "DB_PASSWORD_TST": "tst_password",
            "DB_USER_PRD": "prd_user", "DB_PASSWORD_PRD": "prd_password",
            "DB_HOST": "localhost", "DB_PORT": "3306", "DB_CHARSET": "utf8mb4",
        }
        with self.assertRaises(tool.SafeConfigError) as caught:
            tool._environment_configs(values)
        self.assertEqual(
            str(caught.exception),
            "DB_USER_DEV, DB_USER_TST and DB_USER_PRD must be distinct",
        )
        self.assertNotIn("same_user", str(caught.exception))
