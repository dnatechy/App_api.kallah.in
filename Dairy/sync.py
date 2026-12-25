import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

import pymysql
from itsdangerous import BadData

from . import ledger, trades
from .store import (
    CORE,
    SCOPE,
    Problem,
    authorize,
    encode,
    identifier,
    insert,
    label,
    now,
    number,
    one,
    require,
    serializer,
    transaction,
    uid,
)

HANDLERS = {
    ("dairy_product", "create"): ledger.create_product,
    ("dairy_product", "update"): ledger.update_product,
    ("party", "create"): ledger.save_party,
    ("ledger_document", "post"): ledger.post,
    ("ledger_document", "reverse"): ledger.reverse,
    ("payment", "post"): ledger.payment,
    ("stock_movement", "post"): ledger.movement,
    ("customer_request", "create"): ledger.customer_request,
    ("customer_request", "update"): ledger.update_request,
}


def persist(c, user, op, fingerprint, result, change):
    s, eid, data = change
    peer = s != user["scope"]
    command = uid() if peer else op["op_id"]
    # A peer notification is server-originated. It has no claim on that phone's sequence.
    device = (
        "00000000-0000-0000-0000-000000000000" if peer else user["installation_uid"]
    )
    seq = one(
        c,
        f"""SELECT last_change_seq+1 n FROM {CORE}branches WHERE {SCOPE}
              FOR UPDATE""",
        s,
    )["n"]
    c.execute(f"UPDATE {CORE}branches SET last_change_seq=%s WHERE {SCOPE}", (seq, *s))
    name = op["entity_type"]
    insert(
        c,
        CORE + "command_receipts",
        s,
        command_uid=command,
        installation_uid=device,
        installation_seq=seq,
        actor_uid=user["principal_uid"],
        command_type=name + "." + op["action"],
        entity_uid=op["entity_id"],
        request_fingerprint=fingerprint,
        outcome="APPLIED",
        response_payload=encode(dict(result, op_id=command)),
        base_revision=op["base_version"],
        committed_at=now(),
    )
    kind = (
        "trade_decision"
        if name == "community_trade" and op["action"] not in ("propose", "update")
        else "posting"
        if op["action"] in ("post", "reverse")
        else "upsert"
    )
    insert(
        c,
        CORE + "change_events",
        s,
        change_seq=seq,
        event_uid=eid,
        command_uid=command,
        stream_code="dairy",
        entity_uid=op["entity_id"],
        entity_revision=result["version"],
        event_type=name + "." + op["action"],
        event_payload=encode(
            {
                "event_id": eid,
                "entity_type": name,
                "entity_id": op["entity_id"],
                "version": result["version"],
                "kind": kind,
                "data": data,
            }
        ),
        committed_at=now(),
        dispatch_state="pending" if peer else "none",
    )


def execute(c, user, op):
    s = user["scope"]
    key, oid = identifier(op.get("entity_id")), identifier(op.get("op_id"))
    name, action = label(op.get("entity_type"), 32), label(op.get("action"), 24)
    require(isinstance(op.get("payload"), dict))
    number(op.get("base_version"), 1)
    try:
        # Android Instant can emit nine fractional digits. Python 3.10 accepts
        # microseconds, while the original wire value still belongs in the fingerprint.
        raw_time = label(op.get("occurred_at"), 40)
        match = re.fullmatch(
            r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)",
            raw_time,
        )
        require(match, "INVALID_TIMESTAMP")
        fraction = (match[2] or "").ljust(6, "0")[:6]
        offset = "+00:00" if match[3] == "Z" else match[3]
        stamp = datetime.fromisoformat(f"{match[1]}.{fraction}{offset}")
        require(stamp.tzinfo is not None)
        raw = encode(op).encode()
    except (ValueError, OverflowError, RecursionError):
        raise Problem("INVALID_OPERATION") from None
    require(len(raw) <= 49152, "OPERATION_TOO_LARGE")
    fingerprint = hashlib.sha256(raw).digest()
    receipt = one(
        c,
        f"""SELECT request_fingerprint,response_payload FROM {CORE}command_receipts
        WHERE {SCOPE} AND command_uid=%s""",
        (*s, oid),
    )
    if receipt:
        require(receipt["request_fingerprint"] == fingerprint, "OP_ID_PAYLOAD_MISMATCH")
        return dict(json.loads(receipt["response_payload"]), status="duplicate")
    event = uid()
    if name == "partner_request":
        from . import partners
        changes = partners.apply(c, user, op)
        result = {"op_id": oid, "status": "applied", "version": 1, "server_id": key}
        for target, party_id, data, revision in changes:
            if target == s:
                result["version"] = revision
            kind = "partner_link" if action == "accept" else "partner_request"
            # The recipient has an independent party ID, even for reciprocal records.
            persist(c, user, dict(op, entity_type=kind, entity_id=party_id), fingerprint,
                    dict(result, server_id=party_id, version=revision), (target, uid(), data))
        return result
    if name == "community_trade":
        version, changes = trades.apply(c, user, op, event)
    elif (name, action) == ("party", "update"):
        base = number(op["base_version"], 1)
        data = op["payload"].copy()
        ledger.save_party(c, s, user["principal_uid"], event, key, data, base_revision=base)
        version, changes = base + 1, [(s, event, data)]
    else:
        handler = HANDLERS.get((name, action))
        require(handler, "UNSUPPORTED_OPERATION")
        require(op["base_version"] == 1, "STALE_VERSION", 409)
        data = op["payload"].copy()
        if name == "stock_movement" and "service_date" not in data:
            data["service_date"] = (
                stamp.astimezone(timezone(timedelta(hours=5, minutes=30)))
                .date()
                .isoformat()
            )
        revision = handler(c, s, user["principal_uid"], event, key, data)
        version = revision if action == "update" else (2 if action == "reverse" else 1)
        changes = [(s, event, data)]
    result = {"op_id": oid, "status": "applied", "version": version, "server_id": key}
    for change in changes:
        persist(c, user, op, fingerprint, result, change)
    return result


def push(header, body):
    ops = body.get("operations")
    require(isinstance(ops, list) and 1 <= len(ops) <= 50)
    for op in ops:
        require(isinstance(op, dict))
        identifier(op.get("op_id"))
    results = []
    for op in ops:
        try:
            with transaction() as c:
                user = authorize(c, header, write=True)
                require(
                    body.get("device_id") == user["installation_uid"],
                    "DEVICE_MISMATCH",
                    403,
                )
                try:
                    result = execute(c, user, op)
                except Problem as ex:
                    if ex.status == 403:
                        raise Problem(ex.code, 422) from None
                    raise
        except Problem as ex:
            if ex.status in (401, 403, 503):
                raise
            state = {409: "conflict", 424: "retry"}.get(ex.status, "rejected")
            result = {"op_id": op["op_id"], "status": state, "error_code": ex.code}
        except pymysql.IntegrityError:
            result = {
                "op_id": op["op_id"],
                "status": "conflict",
                "error_code": "DUPLICATE_OR_CONSTRAINT",
            }
        except pymysql.OperationalError as ex:
            if ex.args[0] not in (1205, 1213):
                raise
            result = {
                "op_id": op["op_id"],
                "status": "retry",
                "error_code": "BRANCH_BUSY",
            }
        results.append(result)
    return {"results": results}


def client_event(payload, *, include_phone=False):
    event = json.loads(payload)
    if event.get("entity_type") == "partner_request":
        data = event["data"]
        token = data.pop("sealed_sender", None)
        if include_phone and token and data.get("state") == "incoming":
            from .activation import unseal
            purpose = "invite:" + data["request_id"] + ":" + event["entity_id"]
            data["sender_phone"] = unseal(purpose, token).decode()
    return event


def pull(c, user, args):
    cursor = args.get("page_token") or args.get("cursor")
    limit = args.get("limit", "100")
    require(len(limit) <= 3 and limit.isdecimal() and 1 <= int(limit) <= 100)
    s, start = user["scope"], 0
    codec = serializer("cursor")
    if cursor:
        try:
            tenant, branch, generation, start = codec.loads(cursor, max_age=90 * 86400)
        except (BadData, TypeError, ValueError):
            raise Problem("CURSOR_EXPIRED", 410) from None
        require(
            (tenant, branch) == s
            and generation == user["sync_generation"]
            and 0 <= start <= user["last_change_seq"],
            "CURSOR_EXPIRED",
            410,
        )
    c.execute(
        f"""SELECT change_seq,event_payload FROM {CORE}change_events WHERE {SCOPE}
        AND stream_code='dairy' AND change_seq>%s AND change_seq<=%s
        AND (recipient_uid IS NULL OR recipient_uid=%s)
        ORDER BY change_seq LIMIT %s""",
        (*s, start, user["last_change_seq"], user["principal_uid"], int(limit) + 1),
    )
    rows = c.fetchall()
    changes, size = [], 0
    for r in rows[: int(limit)]:
        size += len(r["event_payload"].encode())
        if size > 1024 * 1024:
            break
        changes.append(client_event(r["event_payload"], include_phone=True))
        start = r["change_seq"]
    return {
        "changes": changes,
        "next_cursor": codec.dumps([*s, user["sync_generation"], start]),
        "has_more": len(rows) > len(changes),
        "server_time": now().isoformat() + "Z",
    }
