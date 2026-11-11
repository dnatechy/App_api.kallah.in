"""Branch display preferences; no tax, payment, licensing or permission policy."""
import re
from sqlalchemy import inspect, text
from app.core.business_access import require_business_read
from app.core.errors import ApiError
from app.modules.suppliers.access import write_transaction
from app.modules.sync import service as sync

SECTIONS = {
    'contact': ('branches.branch_contact', 'branches.manage', {'contact_phone': 20, 'contact_email': 254, 'address_line': 255}),
    'hours': ('branches.branch_business_hours', 'branches.manage', {'opening_hours': 500}),
    'receipt': ('admin.receipt_template', 'admin.manage', {'receipt_footer': 255}),
}
KINDS = {'branch_contact_update': 'contact', 'branch_hours_update': 'hours', 'pos_receipt_update': 'receipt'}


def receipt_footer(db, scope):
    """Optional current branding must not require the display-only migration.

    Older installations have immutable invoices but no preferences table yet.
    Only that absent optional table means no footer; SQL/data errors still fail.
    Never create schema or alter the original invoice while reading a receipt.
    """
    if not inspect(db).has_table('org_branch_preferences'):
        return None
    value = db.execute(text(
        'SELECT receipt_footer FROM org_branch_preferences WHERE tenant_id=:tid AND branch_id=:bid'
    ), scope).scalar()
    return fields('receipt', {'receipt_footer': value})['receipt_footer']


def fields(section, raw):
    expected = SECTIONS[section][2]
    if not isinstance(raw, dict) or set(raw) != set(expected):
        raise ApiError(400, 'INVALID_DISPLAY_PREFERENCES', 'Exact display preference fields required')
    result = {}
    for key, maximum in expected.items():
        value = raw[key]
        if value is not None:
            if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 and c != '\n' for c in value):
                raise ApiError(400, 'INVALID_DISPLAY_PREFERENCES', 'Invalid display preference text')
            value = value.strip() or None
        result[key] = value
    phone, email = result.get('contact_phone'), result.get('contact_email')
    if phone and not re.fullmatch(r'\+[1-9][0-9]{6,14}', phone):
        raise ApiError(400, 'INVALID_DISPLAY_PREFERENCES', 'Use an international phone number')
    if email and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        raise ApiError(400, 'INVALID_DISPLAY_PREFERENCES', 'Invalid contact email')
    return result


def _row(db, scope):
    return db.execute(text('SELECT * FROM org_branch_preferences WHERE tenant_id=:tid AND branch_id=:bid'), scope).mappings().first()


def read(session, section):
    if section not in SECTIONS:
        raise ApiError(404, 'PREFERENCES_UNAVAILABLE', 'Unknown preference section')
    with write_transaction(sync.get_engine()) as db:
        scope, authorization = require_business_read(db, session, SECTIONS[section][0])
        row = _row(db, scope)
        projection = {'tenant_id': scope['tid'], 'branch_id': scope['bid'], 'section': section,
            'record_version': int(row['record_version']) if row else 0,
            'fields': {key: row[key] if row else None for key in SECTIONS[section][2]}}
        fields(section, projection['fields'])
        require_business_read(db, session, SECTIONS[section][0])
        return {'authorization': authorization, 'preferences': projection}


def change(db, scope, kind, payload):
    section = KINDS[kind]
    if set(payload) != {'expected_version', 'fields'}:
        raise ApiError(400, 'INVALID_DISPLAY_PREFERENCES', 'Exact version and display fields required')
    expected = sync._positive(payload['expected_version'], 'expected_version', allow_zero=True)
    values = fields(section, payload['fields'])
    current = _row(db, scope)
    if expected != (int(current['record_version']) if current else 0):
        raise ApiError(409, 'PREFERENCES_CHANGED', 'Branch preferences changed; refresh before saving')
    args = {**scope, **values}
    if current is None:
        db.execute(text('INSERT INTO org_branch_preferences(tenant_id,branch_id,updated_by_user_id,record_version,' + ','.join(values) +
            ') VALUES(:tid,:bid,:uid,1,' + ','.join(':' + k for k in values) + ')'), args)
    else:
        db.execute(text('UPDATE org_branch_preferences SET ' + ','.join(k + '=:' + k for k in values) +
            ',record_version=record_version+1,updated_by_user_id=:uid WHERE tenant_id=:tid AND branch_id=:bid'), args)
    return scope['bid'], expected + 1
