"""Scoped purchase reads over existing invoices; no posting or DDL side effects."""
from datetime import date, datetime
from decimal import Decimal
import re

from sqlalchemy import text

from app.core.business_access import require_business_read
from app.core.errors import ApiError
from app.modules.phase1.service import paise
from app.modules.sync import service as sync

STATUSES = {"draft", "confirmed", "posted", "cancelled"}
SELECT_DOCUMENT = """SELECT d.*,s.supplier_name,s.supplier_code
    FROM ops_documents d LEFT JOIN mst_suppliers s
      ON s.supplier_id=d.supplier_id AND s.tenant_id=d.tenant_id
    WHERE d.tenant_id=:tid AND d.branch_id=:bid AND d.doc_type='purchase'"""


def _integer(value, default, maximum, minimum=0):
    if value is None:
        return default
    raw = str(value)
    if not raw.isascii() or not raw.isdigit() or len(raw) > 16:
        raise ApiError(400, "INVALID_PURCHASE_QUERY", "Invalid purchase pagination or supplier")
    number = int(raw)
    if not minimum <= number <= maximum:
        raise ApiError(400, "INVALID_PURCHASE_QUERY", "Purchase filter is outside the supported range")
    return number


def _timestamp(value):
    # Preserve the stored DATETIME; do not infer a timezone for legacy records
    # or manufacture missing dates. No client-side financial date conversion.
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value) if value is not None else None


def _document(row):
    result = {key: row[key] for key in ("doc_status", "doc_number", "supplier_name", "supplier_code", "document_note")}
    result.update(document_id=int(row["document_id"]), supplier_id=row["supplier_id"],
                  record_version=int(row["record_version"]), document_at=_timestamp(row["document_at"]),
                  posted_at=_timestamp(row["posted_at"]))
    request_key = row['request_key'] or ''
    client = request_key[9:] if request_key.startswith('purchase:') else ''
    result['client_document_id'] = client if re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', client) else None
    prefix = 'P-' + str(row['supplier_id']) + '-'
    result['invoice_number'] = row['doc_number'][len(prefix):] if result['client_document_id'] and row['doc_number'].startswith(prefix) else None
    for column in ("subtotal_amount", "item_discount_amount", "bill_discount_amount", "tax_amount", "grand_total_amount"):
        result[column.replace("_amount", "_paise")] = paise(row[column])
    return result


def list_purchases(session, before_document_id=None, limit=None, search="", status="", supplier_id=None):
    before = _integer(before_document_id, 0, 9007199254740991)
    count = _integer(limit, 30, 100, 1)
    supplier = _integer(supplier_id, 0, 9007199254740991, 1) if supplier_id is not None else 0
    if len(search) > 80 or any(ord(char) < 32 for char in search) or status not in STATUSES | {""}:
        raise ApiError(400, "INVALID_PURCHASE_QUERY", "Invalid invoice search or status")
    predicates = []
    params = {"before": before, "count": count + 1, "supplier": supplier, "status": status}
    if before:
        predicates.append("d.document_id<:before")
    if supplier:
        predicates.append("d.supplier_id=:supplier")
    if status:
        predicates.append("d.doc_status=:status")
    if search.strip():
        # Literal substring; user wildcard characters are not SQL patterns.
        params["search"] = "%" + search.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        predicates.append("(d.doc_number LIKE :search ESCAPE '!' OR s.supplier_name LIKE :search ESCAPE '!')")
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, "purchase.view")
        rows = db.execute(text(SELECT_DOCUMENT + (" AND " + " AND ".join(predicates) if predicates else "")
                               + " ORDER BY d.document_id DESC LIMIT :count"), {**scope, **params}).mappings().all()
        documents = [_document(row) for row in rows[:count]]
        return {"authorization": authorization, "documents": documents,
                "next_before_document_id": documents[-1]["document_id"] if len(rows) > count else None}


def purchase_detail(session, document_id):
    document_id = _integer(document_id, 0, 9007199254740991, 1)
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, "purchase.view")
        params = {**scope, "doc": document_id}
        row = db.execute(text(SELECT_DOCUMENT + " AND d.document_id=:doc"), params).mappings().first()
        if row is None:
            raise ApiError(404, "PURCHASE_NOT_FOUND", "Purchase is unavailable in the current branch")
        document = _document(row)
        lines = []
        for line in db.execute(text("""SELECT * FROM ops_document_items
            WHERE document_id=:doc AND tenant_id=:tid AND branch_id=:bid ORDER BY line_number"""), params).mappings():
            quantity = Decimal(str(line["quantity"]))
            if not quantity.is_finite() or quantity <= 0 or quantity * 1000 != (quantity * 1000).to_integral_value():
                raise ApiError(409, "PURCHASE_RECONCILIATION_REQUIRED", "Invalid stored purchase quantity")
            item = {"line_id": int(line["line_id"]), "line_number": int(line["line_number"]),
                    "product_id": int(line["product_id"]), "product_name": line["product_name_snapshot"],
                    "unit": line["unit_symbol_snapshot"], "quantity": format(quantity, ".3f")}
            for column in ("unit_price", "line_subtotal", "line_discount_amount", "line_tax_amount", "line_total"):
                item[column + "_paise"] = paise(line[column])
            item["tax_rate_pct"] = str(line["tax_rate_pct"])
            lines.append(item)
        document["lines"] = lines
        # Payment records are evidence, not an inferred supplier settlement or due.
        document["payments"] = [{"payment_id": int(p["payment_id"]), "direction": p["direction"],
                                  "method": p["payment_method"], "status": p["payment_status"],
                                  "amount_paise": paise(p["amount"]), "confirmed_at": _timestamp(p["confirmed_at"])}
                                 for p in db.execute(text("""SELECT * FROM fin_payments WHERE document_id=:doc
                                     AND tenant_id=:tid AND branch_id=:bid ORDER BY payment_id"""), params).mappings()]
        return {"authorization": authorization, "document": document}
