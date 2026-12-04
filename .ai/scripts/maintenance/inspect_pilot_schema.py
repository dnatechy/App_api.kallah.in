"""Read-only pre-deployment metadata report; no records, secrets, DDL or defaults.

Can run from a private candidate checkout against the existing .env BEFORE
deployment. Metadata visibility is not proof of migration or backup correctness.
"""
import argparse
import hashlib
import json
import re
from pathlib import Path
from dotenv import dotenv_values, load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from app.core.database import get_engine
from maintenance.check_phase1_readiness import REQUIRED, INDEXES


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}', value):
        raise ValueError('Unsupported metadata identifier')
    return value


def inspect(db):
    if not db.execute(text('SELECT DATABASE()')).scalar_one():
        raise ValueError('No database selected')
    model = Path(__file__).resolve().parents[3] / '.ai/database/staging/01_phase1_qa_FRESH_REVIEW_ONLY.sql'
    known = set(re.findall(r'CREATE TABLE IF NOT EXISTS (\w+)', model.read_text(encoding='utf-8')))
    tables = []
    for row in db.execute(text('SELECT table_name AS table_name,table_type AS table_type,engine AS engine FROM information_schema.tables WHERE table_schema=DATABASE() ORDER BY table_name')).mappings():
        tables.append({'table':_name(row['table_name']), 'type':row['table_type'], 'engine':row['engine']})
    columns = []
    found = {}
    for row in db.execute(text('''SELECT table_name AS table_name,column_name AS column_name,data_type AS data_type,
        column_type AS column_type,is_nullable AS is_nullable,numeric_precision AS numeric_precision,
        numeric_scale AS numeric_scale,character_maximum_length AS character_maximum_length
        FROM information_schema.columns WHERE table_schema=DATABASE() ORDER BY table_name,ordinal_position''')).mappings():
        table, column = _name(row['table_name']), _name(row['column_name'])
        found.setdefault(table,set()).add(column)
        if table in known:
            columns.append({'table':table,'column':column,'type':row['data_type'],
                'unsigned':'unsigned' in (row['column_type'] or '').lower(),
                'nullable':row['is_nullable']=='YES','precision':row['numeric_precision'],
                'scale':row['numeric_scale'],'length':row['character_maximum_length']})
    indexes = []
    for row in db.execute(text('''SELECT table_name AS table_name,index_name AS index_name,column_name AS column_name,
        seq_in_index AS seq_in_index,non_unique AS non_unique
        FROM information_schema.statistics WHERE table_schema=DATABASE() ORDER BY table_name,index_name,seq_in_index''')).mappings():
        if row['table_name'] in known:
            indexes.append({'table':_name(row['table_name']),'index':_name(row['index_name']),
                'column':_name(row['column_name']) if row['column_name'] else None,
                'position':int(row['seq_in_index']),'unique':not bool(row['non_unique'])})
    objects = {}
    for kind, query in {
        'routines':'SELECT COUNT(*) FROM information_schema.routines WHERE routine_schema=DATABASE()',
        'triggers':'SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema=DATABASE()',
        'events':'SELECT COUNT(*) FROM information_schema.events WHERE event_schema=DATABASE()',
    }.items():
        objects[kind]=db.execute(text(query)).scalar_one()
    available={(r['table'],r['index']) for r in indexes}
    gaps={table:sorted(fields-found.get(table,set())) for table,fields in REQUIRED.items() if fields-found.get(table,set())}
    missing_indexes=sorted(INDEXES-available)
    metadata={'tables':tables,'phase01_columns':columns,'phase01_indexes':indexes,'visible_objects':objects}
    return {'status':'METADATA_REVIEW_REQUIRED','metadata_sha256':hashlib.sha256(json.dumps(metadata,sort_keys=True).encode()).hexdigest(),
        'metadata':metadata,'columns_not_visible_or_absent':gaps,'indexes_not_visible_or_absent':missing_indexes,
        'limitations':'No records/defaults/credentials/DDL read or changed. Counts may be privilege-filtered. Review private SHOW CREATE for ENUM, defaults, FK/CHECK/trigger compatibility; no migration/backup/restore acceptance implied.'}



class SafeConfigError(ValueError):
    """A deliberately sanitized configuration or target-validation error."""


ENV_DATABASES = {
    "DEV": "dnatechy_kallah",
    "TST": "dnatechy_kallah_tst",
    "PRD": "dnatechy_kallah_prd",
}

# Metadata-only SELECTs. Deliberately excludes rows, secrets, defaults and DDL.
_SCHEMA_QUERIES = {
    "tables": """SELECT table_name AS table_name, table_type AS table_type,
        engine AS engine, table_collation AS table_collation
        FROM information_schema.tables WHERE table_schema=DATABASE()
        ORDER BY table_name""",
    "columns": """SELECT table_name AS table_name, column_name AS column_name,
        ordinal_position AS ordinal_position, column_type AS column_type,
        is_nullable AS is_nullable, character_maximum_length AS character_maximum_length,
        numeric_precision AS numeric_precision, numeric_scale AS numeric_scale,
        datetime_precision AS datetime_precision, character_set_name AS character_set_name,
        collation_name AS collation_name, extra AS extra
        FROM information_schema.columns WHERE table_schema=DATABASE()
        ORDER BY table_name, ordinal_position""",
    "indexes": """SELECT table_name AS table_name, index_name AS index_name,
        non_unique AS non_unique, seq_in_index AS seq_in_index,
        column_name AS column_name, collation AS collation, sub_part AS sub_part,
        index_type AS index_type
        FROM information_schema.statistics WHERE table_schema=DATABASE()
        ORDER BY table_name, index_name, seq_in_index""",
    "foreign_keys": """SELECT table_name AS table_name, constraint_name AS constraint_name,
        column_name AS column_name, ordinal_position AS ordinal_position,
        referenced_table_name AS referenced_table_name,
        referenced_column_name AS referenced_column_name,
        position_in_unique_constraint AS position_in_unique_constraint
        FROM information_schema.key_column_usage
        WHERE table_schema=DATABASE() AND referenced_table_name IS NOT NULL
        ORDER BY table_name, constraint_name, ordinal_position""",
    "constraints": """SELECT table_name AS table_name, constraint_name AS constraint_name,
        constraint_type AS constraint_type
        FROM information_schema.table_constraints
        WHERE table_schema=DATABASE()
        ORDER BY table_name, constraint_name""",
    "triggers": """SELECT trigger_name AS trigger_name,
        event_manipulation AS event_manipulation, event_object_table AS event_object_table,
        action_timing AS action_timing, action_orientation AS action_orientation
        FROM information_schema.triggers WHERE trigger_schema=DATABASE()
        ORDER BY trigger_name""",
    "routines": """SELECT routine_name AS routine_name, routine_type AS routine_type,
        data_type AS data_type, sql_data_access AS sql_data_access,
        security_type AS security_type, is_deterministic AS is_deterministic
        FROM information_schema.routines WHERE routine_schema=DATABASE()
        ORDER BY routine_name, routine_type""",
    "events": """SELECT event_name AS event_name, status AS status,
        event_type AS event_type, time_zone AS time_zone, on_completion AS on_completion
        FROM information_schema.events WHERE event_schema=DATABASE()
        ORDER BY event_name""",
}


def _environment_configs(values):
    """Resolve three fixed DB targets without mutating process environment."""
    configs = {}
    for sector, expected_db in ENV_DATABASES.items():
        db_name = (values.get(f"DB_NAME_{sector}") or "").strip()
        db_user = (values.get(f"DB_USER_{sector}") or "").strip()
        db_password = (values.get(f"DB_PASSWORD_{sector}") or "").strip()
        if db_name != expected_db:
            raise SafeConfigError(f"DB_NAME_{sector} is missing or does not match the approved target")
        if not db_user or not db_password:
            raise SafeConfigError(f"DB_USER_{sector} or DB_PASSWORD_{sector} is missing")
        configs[sector] = {
            "database": db_name, "username": db_user, "password": db_password,
        }

    users = [item["username"] for item in configs.values()]
    passwords = [item["password"] for item in configs.values()]
    if len(set(users)) != len(users):
        raise SafeConfigError("DB_USER_DEV, DB_USER_TST and DB_USER_PRD must be distinct")
    if len(set(passwords)) != len(passwords):
        raise SafeConfigError("DB_PASSWORD_DEV, DB_PASSWORD_TST and DB_PASSWORD_PRD must be distinct")

    host = (values.get("DB_HOST") or "").strip()
    if not host:
        raise SafeConfigError("DB_HOST is missing")
    try:
        port = int(values.get("DB_PORT") or "3306")
    except ValueError as exc:
        raise SafeConfigError("DB_PORT must be an integer from 1 to 65535") from exc
    if not 1 <= port <= 65535:
        raise SafeConfigError("DB_PORT must be an integer from 1 to 65535")
    charset = (values.get("DB_CHARSET") or "utf8mb4").strip()
    if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", charset):
        raise SafeConfigError("DB_CHARSET contains unsupported characters")
    for item in configs.values():
        item.update(host=host, port=port, charset=charset)
    return configs


def _plain_value(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _schema_snapshot(connection):
    if not connection.execute(text("SELECT DATABASE()")).scalar_one():
        raise ValueError("No database selected")
    snapshot = {}
    for category, query in _SCHEMA_QUERIES.items():
        rows = connection.execute(text(query)).mappings().all()
        snapshot[category] = [
            {key: _plain_value(value) for key, value in row.items()}
            for row in rows
        ]
    return snapshot


def _schema_difference(reference, candidate):
    result = {}
    for category in _SCHEMA_QUERIES:
        left = {json.dumps(row, sort_keys=True, separators=(",", ":")) for row in reference[category]}
        right = {json.dumps(row, sort_keys=True, separators=(",", ":")) for row in candidate[category]}
        missing, extra = sorted(left - right), sorted(right - left)
        if missing or extra:
            result[category] = {
                "missing_from_environment_count": len(missing),
                "extra_in_environment_count": len(extra),
                "missing_from_environment_sample": [json.loads(item) for item in missing[:10]],
                "extra_in_environment_sample": [json.loads(item) for item in extra[:10]],
            }
    return result


def compare_environments(env_file):
    """Compare DEV/TST/PRD schema metadata with the DEV schema as baseline."""
    values = dotenv_values(env_file, interpolate=False)
    configs = _environment_configs(values)
    snapshots, summaries = {}, {}

    for sector, cfg in configs.items():
        url = URL.create(
            "mysql+pymysql", username=cfg["username"], password=cfg["password"],
            host=cfg["host"], port=cfg["port"], database=cfg["database"],
            query={"charset": cfg["charset"]},
        )
        engine = create_engine(
            url, pool_size=1, max_overflow=0, pool_pre_ping=True,
            connect_args={"connect_timeout": 5, "read_timeout": 10, "write_timeout": 10},
        )
        try:
            with engine.connect() as connection:
                actual_db = connection.execute(text("SELECT DATABASE()")).scalar_one()
                if actual_db != cfg["database"]:
                    raise SafeConfigError(f"{sector} connection did not select its pinned database")
                snapshot = _schema_snapshot(connection)
        finally:
            engine.dispose()

        snapshots[sector] = snapshot
        table_rows = snapshot["tables"]
        summaries[sector] = {
            "database": cfg["database"],
            "base_tables": sum(row["table_type"] == "BASE TABLE" for row in table_rows),
            "views": sum(row["table_type"] == "VIEW" for row in table_rows),
            "metadata_sha256": hashlib.sha256(
                json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
        }

    baseline = snapshots["DEV"]
    differences = {
        sector: _schema_difference(baseline, snapshot)
        for sector, snapshot in snapshots.items() if sector != "DEV"
    }
    identical = all(not difference for difference in differences.values())
    return {
        "status": "SCHEMA_MATCH" if identical else "SCHEMA_DIFFERENCES_FOUND",
        "baseline": "DEV",
        "environments": summaries,
        "differences_vs_DEV": differences,
        "limitations": (
            "Read-only information_schema SELECTs only. No business rows, secrets, "
            "column defaults, view/routine definitions or DDL are read. Metadata "
            "visibility depends on DB grants. Matching metadata is not migration, "
            "backup/restore or application acceptance."
        ),
    }


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file',required=True)
    parser.add_argument('--compare-environments',action='store_true',
                        help='Compare DEV/TST/PRD metadata using scoped DB credentials in the private env file')
    args=parser.parse_args(argv)
    try:
        source=Path(args.env_file)
        if not source.is_absolute() or not source.is_file():
            raise ValueError('Existing private env file required')
        if args.compare_environments:
            report=compare_environments(source)
            print(json.dumps(report,sort_keys=True,indent=2))
            return 0 if report['status']=='SCHEMA_MATCH' else 1
        load_dotenv(source,override=False)
        with get_engine().connect() as db:
            report=inspect(db)
    except SafeConfigError as exc:
        label = 'ENVIRONMENT_SCHEMA_COMPARISON_FAILED' if args.compare_environments else 'PILOT_SCHEMA_INSPECTION_FAILED'
        # SafeConfigError messages are authored here and never include env values.
        print(f'{label}: {exc}. No database changes made.')
        return 2
    except Exception as exc:
        label = 'ENVIRONMENT_SCHEMA_COMPARISON_FAILED' if args.compare_environments else 'PILOT_SCHEMA_INSPECTION_FAILED'
        # Never print raw driver exception text because it may contain credentials.
        print(f'{label}: {type(exc).__name__}; database connectivity/permissions/metadata UNKNOWN; no raw exception or values printed.')
        return 2
    print(json.dumps(report,sort_keys=True,indent=2))
    return 0 if not report['columns_not_visible_or_absent'] and not report['indexes_not_visible_or_absent'] else 1


if __name__=='__main__':
    raise SystemExit(main())
