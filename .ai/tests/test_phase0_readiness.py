"""Secret-safe read-only CLI regressions; no hosting or real DB connections."""
import contextlib
import io
import os
import unittest
from unittest.mock import patch

from sqlalchemy.exc import OperationalError
from pymysql.err import OperationalError as DriverError
from app.core import config
from maintenance import check_phase0_readiness as tool

CANARY = "NEVER_DISCLOSE_CREDENTIAL_7ad2"

class Result:
    def __init__(self, rows=(), scalar=None): self.rows, self.value = rows, scalar
    def mappings(self): return self
    def __iter__(self): return iter(self.rows)
    def scalar(self): return self.value
    def scalar_one(self): return self.value

class Connection:
    def __init__(self, fail_at=None, error=None, empty=False, missing=False):
        self.fail_at, self.error, self.empty, self.missing = fail_at, error, empty, missing
        self.queries=[]
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def execute(self, statement):
        sql=str(statement); self.queries.append(sql)
        upper=sql.upper()
        assert upper.lstrip().startswith("SELECT"), "Only SELECT permitted"
        if self.fail_at and self.fail_at in upper: raise self.error
        if "INFORMATION_SCHEMA.COLUMNS" in upper:
            return Result([] if self.empty else [
                {"table_name": table,"column_name": column}
                for table,columns in tool.REQUIRED.items() for column in columns
                if not (self.missing and table=="org_tenants" and column=="sync_revision")])
        if "INFORMATION_SCHEMA.STATISTICS" in upper:
            return Result([{"table_name":t,"index_name":i} for t,i in tool.REQUIRED_INDEX])
        if "DATABASE()" in upper: return Result(scalar="PRIVATE_SCHEMA_"+CANARY)
        if "VERSION()" in upper: return Result(scalar="10.6.18-MariaDB-PRIVATE_BANNER_"+CANARY)
        if "TIME_ZONE" in upper: return Result(scalar="+00:00")
        return Result(scalar=1)

class Engine:
    def __init__(self, connection=None, error=None): self.connection, self.error=connection or Connection(),error
    def connect(self):
        if self.error: raise self.error
        return self.connection

class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{},clear=True); self.env.start()
        self.addCleanup(self.env.stop)
    def settings(self):
        os.environ.update(DB_USER=CANARY,DB_PASSWORD=CANARY,DB_NAME="PRIVATE_SCHEMA_"+CANARY)
        return {}
    def run_cli(self, engine, loader=None):
        output=io.StringIO()
        with patch.object(config,"load_settings",side_effect=loader or self.settings), \
             patch.object(tool,"get_engine",return_value=engine), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            status=tool.main()
        text=output.getvalue()
        self.assertNotIn(CANARY,text)
        self.assertNotIn("PRIVATE_SCHEMA",text)
        self.assertNotIn("PRIVATE_BANNER",text)
        return status,text
    def test_settings_are_loaded_before_engine_access(self):
        events=[]
        def load(): events.append("settings"); return self.settings()
        def engine():
            self.assertEqual(events,["settings"])
            return Engine()
        with patch.object(config,"load_settings",side_effect=load), \
             patch.object(tool,"get_engine",side_effect=engine), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(tool.check())
    def test_valid_mariadb_metadata_uses_aliases_and_hides_database(self):
        connection=Connection()
        status,text=self.run_cli(Engine(connection))
        self.assertEqual(status,0,text)
        self.assertIn("SCHEMA_METADATA_READY",text)
        self.assertIn("MariaDB",text)
        columns=next(sql for sql in connection.queries if "information_schema.columns" in sql)
        self.assertIn("AS table_name",columns)
        self.assertIn("AS column_name",columns)
    def test_driver_categories_never_print_original_error_or_parameters(self):
        for code,category in [(1045,"DB_AUTHENTICATION_FAILED"),(1044,"DB_PERMISSION_DENIED"),
                (1142,"DB_PERMISSION_DENIED"),(2003,"DB_NETWORK_UNAVAILABLE"),
                (2013,"DB_CONNECTION_LOST"),(2026,"DB_TLS_FAILED"),
                (1064,"DB_SQL_COMPATIBILITY"),(1049,"DB_DATABASE_UNAVAILABLE"),
                (1040,"DB_CONNECTION_LIMIT"),(9999,"DB_DRIVER_ERROR")]:
            with self.subTest(code=code):
                error=OperationalError("SELECT "+CANARY,{"password":CANARY},DriverError(code,CANARY))
                status,text=self.run_cli(Engine(error=error))
                self.assertEqual(status,2)
                self.assertIn(category,text)
                self.assertIn("stage=CONNECT",text)
                self.assertNotIn("SCHEMA_GAPS_DETECTED",text)
    def test_failed_query_is_diagnostic_required_not_missing_schema(self):
        for query in ["SELECT 1","DATABASE()","VERSION()","INFORMATION_SCHEMA.COLUMNS",
                      "INFORMATION_SCHEMA.STATISTICS","TIME_ZONE"]:
            with self.subTest(query=query):
                status,text=self.run_cli(Engine(Connection(fail_at=query,
                    error=OperationalError(CANARY,{},DriverError(1064,CANARY)))))
                self.assertEqual(status,2)
                self.assertIn("DIAGNOSTIC_REQUIRED",text)
                self.assertNotIn("NOT_VISIBLE_OR_ABSENT",text)
    def test_empty_metadata_does_not_prove_tables_missing(self):
        status,text=self.run_cli(Engine(Connection(empty=True)))
        self.assertEqual(status,2)
        self.assertIn("METADATA_VISIBILITY_UNVERIFIED",text)
        self.assertNotIn("SCHEMA_GAPS_DETECTED",text)
    def test_observed_metadata_gap_is_separate_exit_one(self):
        status,text=self.run_cli(Engine(Connection(missing=True)))
        self.assertEqual(status,1)
        self.assertIn("SCHEMA_GAPS_DETECTED",text)
        self.assertIn("sync_revision",text)
    def test_missing_config_reports_only_field_name_without_connecting(self):
        with patch.object(config,"load_settings",return_value={}), \
             patch.object(tool,"get_engine") as get_engine, \
             contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(tool.main(),2)
            get_engine.assert_not_called()
    def test_configuration_file_access_failure_is_redacted(self):
        def fail(): raise PermissionError(13,CANARY,CANARY)
        status,text=self.run_cli(Engine(),loader=fail)
        self.assertEqual(status,2)
        self.assertIn("CONFIG_FILE_UNREADABLE",text)


    def test_os_network_errors_are_not_mysql_driver_codes(self):
        for error,category in [(TimeoutError(110,CANARY),"DB_CONNECTION_TIMEOUT"),
                               (ConnectionRefusedError(111,CANARY),"DB_NETWORK_UNAVAILABLE")]:
            with self.subTest(category=category):
                status,text=self.run_cli(Engine(error=error))
                self.assertEqual(status,2)
                self.assertIn(category,text)
                self.assertNotIn("driver_code=",text)
