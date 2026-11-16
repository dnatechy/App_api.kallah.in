"""Read-only pre-deployment metadata report; no records, secrets, DDL or defaults.

Can run from a private candidate checkout against the existing .env BEFORE
deployment. Metadata visibility is not proof of migration or backup correctness.
"""
import argparse
import hashlib
import json
import re
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import text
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


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file',required=True)
    args=parser.parse_args(argv)
    try:
        source=Path(args.env_file)
        if not source.is_absolute() or not source.is_file():
            raise ValueError('Existing private env file required')
        load_dotenv(source,override=False)
        with get_engine().connect() as db:
            report=inspect(db)
    except Exception:
        print('PILOT_SCHEMA_INSPECTION_FAILED: configuration/connectivity/permissions/metadata UNKNOWN; no raw exception or values printed.')
        return 2
    print(json.dumps(report,sort_keys=True,indent=2))
    return 0 if not report['columns_not_visible_or_absent'] and not report['indexes_not_visible_or_absent'] else 1


if __name__=='__main__':
    raise SystemExit(main())
