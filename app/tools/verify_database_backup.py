"""Read-only full-schema/row restore comparison; never print records or secrets.

Compares semantic metadata rather than SHOW CREATE formatting, then exact typed
row multisets for every base table. Use compatible engines and a quiet snapshot.
Connections require separate private client option files; no restore/write here.
"""
import argparse
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import hashlib
import json
import re
import pymysql
from pymysql.cursors import SSCursor

QUERIES = {
 'schema': 'SELECT default_character_set_name,default_collation_name FROM information_schema.schemata WHERE schema_name=DATABASE()',
 'tables': 'SELECT table_name,table_type,engine,table_collation,auto_increment,create_options,table_comment FROM information_schema.tables WHERE table_schema=DATABASE()',
 'columns': 'SELECT table_name,column_name,ordinal_position,column_default,is_nullable,data_type,column_type,character_set_name,collation_name,extra,generation_expression,column_comment FROM information_schema.columns WHERE table_schema=DATABASE()',
 'indexes': 'SELECT * FROM information_schema.statistics WHERE table_schema=DATABASE()',
 'constraints': 'SELECT table_name,constraint_name,constraint_type FROM information_schema.table_constraints WHERE constraint_schema=DATABASE()',
 'keys': "SELECT table_name,constraint_name,column_name,ordinal_position,position_in_unique_constraint,CASE WHEN referenced_table_schema=DATABASE() THEN '__SELF__' ELSE referenced_table_schema END,referenced_table_name,referenced_column_name FROM information_schema.key_column_usage WHERE constraint_schema=DATABASE()",
 'references': 'SELECT constraint_name,table_name,referenced_table_name,match_option,update_rule,delete_rule FROM information_schema.referential_constraints WHERE constraint_schema=DATABASE()',
 'checks': 'SELECT constraint_name,check_clause FROM information_schema.check_constraints WHERE constraint_schema=DATABASE()',
 'views': 'SELECT table_name,view_definition,check_option,is_updatable,definer,security_type,character_set_client,collation_connection FROM information_schema.views WHERE table_schema=DATABASE()',
 'routines': 'SELECT routine_name,routine_type,data_type,routine_definition,is_deterministic,sql_data_access,security_type,definer,sql_mode,character_set_client,collation_connection,database_collation FROM information_schema.routines WHERE routine_schema=DATABASE()',
 'parameters': 'SELECT specific_name,ordinal_position,parameter_mode,parameter_name,data_type,dtd_identifier,character_set_name,collation_name FROM information_schema.parameters WHERE specific_schema=DATABASE()',
 'triggers': 'SELECT trigger_name,event_manipulation,event_object_table,action_order,action_condition,action_statement,action_orientation,action_timing,sql_mode,definer,character_set_client,collation_connection,database_collation FROM information_schema.triggers WHERE trigger_schema=DATABASE()',
 'events': 'SELECT event_name,event_definition,event_type,execute_at,interval_value,interval_field,starts,ends,status,on_completion,sql_mode,definer,time_zone,character_set_client,collation_connection,database_collation FROM information_schema.events WHERE event_schema=DATABASE()',
}


class Mismatch(Exception):
    pass


def _value(value):
    if value is None: return ['null']
    if isinstance(value, bytes): return ['bytes',value.hex()]
    if isinstance(value, (datetime,date,time)): return [type(value).__name__,value.isoformat()]
    if isinstance(value, timedelta): return ['timedelta',value.days,value.seconds,value.microseconds]
    if isinstance(value, Decimal): return ['decimal',str(value)]
    if isinstance(value, float): return ['float',value.hex()]
    if type(value) in (int,str,bool): return [type(value).__name__,value]
    raise ValueError('unsupported database type')


def _encode(row):
    return json.dumps([_value(value) for value in row],ensure_ascii=True,separators=(',',':')).encode()


def _metadata(db):
    result={}
    with db.cursor() as cursor:
        for name, query in QUERIES.items():
            cursor.execute(query)
            rows=cursor.fetchall()
            if name=='indexes':
                fields=[column[0].lower() for column in cursor.description]
                # Keep engine-specific visibility/expression/index attributes;
                # exclude only database identity and volatile planner statistics.
                ignored={'table_catalog','table_schema','index_schema','cardinality'}
                result[name]=sorted(json.dumps({key:_value(value) for key,value in zip(fields,row)
                    if key not in ignored},sort_keys=True,separators=(',',':')).encode() for row in rows)
            else:
                result[name]=sorted(_encode(row) for row in rows)
    return result


def _rows(db, table):
    if not isinstance(table,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',table):
        raise ValueError('unsupported table identifier')
    hashes=[]
    with db.cursor(SSCursor) as cursor:
        cursor.execute('SELECT * FROM `'+table+'`')
        for row in cursor:
            hashes.append(hashlib.sha256(_encode(row)).digest())
    # Sorting row hashes handles unordered/duplicate rows and tables with no PK
    # without storing plaintext records. Multiplicity is preserved exactly.
    hashes.sort()
    digest=hashlib.sha256()
    for value in hashes: digest.update(value)
    return len(hashes),digest.digest()


def compare(source, restored):
    original,recovery=_metadata(source),_metadata(restored)
    for kind in QUERIES:
        if original[kind]!=recovery[kind]: raise Mismatch('METADATA_'+kind.upper())
    with source.cursor() as cursor:
        cursor.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() AND table_type='BASE TABLE'")
        tables=sorted(row[0] for row in cursor.fetchall())
    count=0
    for table in tables:
        expected=_rows(source,table)
        if expected!=_rows(restored,table): raise Mismatch('ROW_CONTENT')
        count+=expected[0]
    return len(tables),count


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('source-cnf','source-database','restore-cnf','restore-database'):
        parser.add_argument('--'+name,required=True)
    args=parser.parse_args(argv)
    try:
        source=pymysql.connect(read_default_file=args.source_cnf,read_default_group='client',database=args.source_database,
            charset='utf8mb4',autocommit=True,connect_timeout=5,read_timeout=120,init_command="SET time_zone='+00:00'")
        try:
            restored=pymysql.connect(read_default_file=args.restore_cnf,read_default_group='client',database=args.restore_database,
                charset='utf8mb4',autocommit=True,connect_timeout=5,read_timeout=120,init_command="SET time_zone='+00:00'")
            try: tables,rows=compare(source,restored)
            finally: restored.close()
        finally: source.close()
    except Mismatch as error:
        # All mismatch categories are fixed strings defined above, no values.
        print('BACKUP_VERIFICATION_FAILED category='+str(error))
        return 1
    except Exception:
        print('BACKUP_VERIFICATION_UNAVAILABLE: inspect configuration/permissions/metadata privately; no credentials or records printed.')
        return 2
    print('BACKUP_RESTORE_VERIFIED tables='+str(tables)+' rows='+str(rows)+' (quiet snapshot required; no writes)')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
