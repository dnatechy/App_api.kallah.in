"""Normal supplier directory read API, without pilot/QA overrides or mutations.

All scope/entitlements come from the active server session and plan/role grants.
Deleting a supplier never erases invoice history; this directory only exposes
active/disabled records. Historical supplier names remain in purchase reads.
"""
from sqlalchemy import text

from app.core.business_access import require_business_read
from app.core.errors import ApiError
from app.modules.sync import service as sync

SELECT_COLUMNS = """supplier_id, tenant_id, client_record_id, supplier_code, supplier_name,
    contact_name, phone_e164, email, address_line, gstin, status, record_version"""
ALLOWED_STATUS = {"", "active", "disabled"}
MAX_ID = 9007199254740991


def _int(value, label, default, *, minimum=0, maximum=MAX_ID):
    if value is None:
        return default
    raw = str(value)
    if not raw.isascii() or not raw.isdigit() or len(raw) > 16:
        raise ApiError(400, "INVALID_SUPPLIER_QUERY", "Invalid supplier " + label)
    number = int(raw)
    if number < minimum or number > maximum:
        raise ApiError(400, "INVALID_SUPPLIER_QUERY", "Invalid supplier " + label)
    return number


def _record(row):
    from .service import legacy_client
    record = dict(row)
    for key in ("supplier_id", "tenant_id", "record_version"):
        record[key] = int(record[key])
    record['client_record_id'] = record['client_record_id'] or legacy_client(record['tenant_id'], record['supplier_id'])
    return record


def _criteria(search, status, after):
    if not isinstance(search, str) or len(search) > 80 or any(ord(c) < 32 for c in search):
        raise ApiError(400, "INVALID_SUPPLIER_QUERY", "Invalid supplier search")
    if status not in ALLOWED_STATUS:
        raise ApiError(400, "INVALID_SUPPLIER_QUERY", "Invalid supplier status")
    escaped = search.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return {
        "search": "%" + escaped + "%",
        "status": status,
        "after": after,
    }


def list_directory(session, search="", status="", after_supplier_id=None, limit=None):
    after = _int(after_supplier_id, "cursor", 0)
    page_size = _int(limit, "page size", 40, minimum=1, maximum=100)
    params = _criteria(search, status, after)
    with sync.get_engine().begin() as db:
        scope, auth = require_business_read(db, session, "supplier.view")
        rows = db.execute(text(f"""SELECT {SELECT_COLUMNS}
            FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id>:after
              AND status IN ('active','disabled')
              AND (:status='' OR status=:status)
              AND (supplier_name LIKE :search ESCAPE '!'
                   OR supplier_code LIKE :search ESCAPE '!')
            ORDER BY supplier_id LIMIT :count"""),
            {**scope, **params, "count": page_size + 1}).mappings().all()
        suppliers = [_record(row) for row in rows[:page_size]]
        return {
            "authorization": auth,
            "suppliers": suppliers,
            "next_after_supplier_id": suppliers[-1]["supplier_id"] if len(rows) > page_size else None,
        }


def supplier_detail(session, supplier_id):
    supplier_id = _int(supplier_id, "identity", 0, minimum=1)
    with sync.get_engine().begin() as db:
        scope, auth = require_business_read(db, session, "supplier.view")
        row = db.execute(text(f"""SELECT {SELECT_COLUMNS}
            FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id=:sid
              AND status IN ('active','disabled')"""),
            {**scope, "sid": supplier_id}).mappings().first()
        if row is None:
            raise ApiError(404, "SUPPLIER_UNAVAILABLE", "Supplier is not available in your current tenant")
        return {"authorization": auth, "supplier": _record(row)}
