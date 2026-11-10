"""Explicit, audited CSV generation from the same bounded source snapshot."""
import csv
import hashlib
import io
import re
from sqlalchemy import text
from app.core.errors import ApiError

MAX_BYTES = 2_000_000
COMMON = ('id', 'reference', 'recorded_at', 'status', 'amount_paise')
COLUMNS = {
    'sales': COMMON, 'purchases': COMMON, 'expenses': COMMON,
    'payments': COMMON + ('method', 'direction', 'document_status'),
    'items': COMMON + ('document_id', 'product_id', 'product_name', 'quantity', 'unit'),
    'cashbook': COMMON + ('direction', 'entry_kind', 'session_id', 'actor_user_id', 'document_id'),
    'attendance': ('id', 'reference', 'recorded_at', 'status', 'user_id', 'clock_out_at', 'elapsed_seconds'),
}
NOTES = {
    'sales': 'Posted gross before returns; not net profit.',
    'purchases': 'Posted purchase totals; not supplier settlement.',
    'expenses': 'Recorded references by status; not verified cash outflow or tax accounting.',
    'payments': 'Sales payments only. Pending is not collected; confirmed requires a posted sale.',
    'items': 'Original units; line amounts precede bill-level adjustments and returns; not COGS or margin.',
    'cashbook': 'Entry cash in/out only; excludes opening cash and variance; no closing balance or profit.',
    'attendance': 'Closed intervals by clock-in date. Elapsed seconds are not payroll or overtime.',
}


def cell(value):
    value = '' if value is None else str(value)
    # CSV quoting alone does not stop spreadsheet formula evaluation.
    if re.match(r'^[\s\x00-\x1f\ufeff]*[=+\-@]', value) or value.startswith(('\t', '\r', '\n', '\ufeff')):
        return "'" + value
    return value


def create(db, scope, authorization, metadata, records, snapshot, generated):
    output = io.StringIO(newline='')
    writer = csv.writer(output, quoting=csv.QUOTE_ALL, lineterminator='\r\n')
    kind = metadata['kind']
    for key in ('tenant_id', 'branch_id', 'kind', 'date_from', 'date_to', 'time_basis', 'event_field', 'source_count'):
        writer.writerow([key, cell(metadata[key])])
    writer.writerow(['snapshot', snapshot])
    writer.writerow(['generated_at_utc', generated])
    writer.writerow(['notes', NOTES[kind]])
    writer.writerow(['number_handling', 'IDs and paise are exact decimal text; import as text to avoid spreadsheet rounding.'])
    writer.writerow(['text_safety', 'Formula-like text is prefixed with an apostrophe.'])
    for key, value in metadata['totals'].items():
        writer.writerow(['total.' + key, value])
    writer.writerow([])
    writer.writerow(COLUMNS[kind])
    for record in records:
        writer.writerow([cell(record.get(key)) for key in COLUMNS[kind]])
    content = output.getvalue()
    raw = content.encode('utf-8')
    if len(raw) > MAX_BYTES:
        raise ApiError(413, 'EXPORT_TOO_LARGE', 'Export exceeds 2 MB; select a smaller report period')
    audit = db.execute(text("""INSERT INTO org_audit_logs(tenant_id,branch_id,actor_user_id,device_id,
        event_code,outcome,reason_code) VALUES(:tid,:bid,:uid,:did,:event,'allowed','SNAPSHOT_VERIFIED')"""),
        {**scope, 'event': 'REPORT_EXPORT_' + kind.upper()}).lastrowid
    return {'authorization': authorization, **metadata, 'snapshot': snapshot, 'generated_at_utc': generated,
            'filename': f"kallah_{kind}_branch_{scope['bid']}_{metadata['date_from']}_{metadata['date_to']}.csv",
            'media_type': 'text/csv; charset=utf-8', 'csv': content,
            'content_sha256': hashlib.sha256(raw).hexdigest(), 'audit_id': int(audit)}


def read(session, kind, payload):
    from . import reports
    if not isinstance(payload, dict) or set(payload) - {'snapshot', 'date_from', 'date_to'} or 'snapshot' not in payload:
        raise ApiError(400, 'INVALID_EXPORT', 'Exact report snapshot and optional paired dates required')
    if payload['snapshot'] is None:
        raise ApiError(400, 'INVALID_EXPORT', 'A verified report snapshot is required')
    contracts = {key: ('reports.export',) + features for key, features in reports.CONTRACTS.items()}
    return reports._read(session, kind, contracts=contracts, export_payload=True, **payload)
