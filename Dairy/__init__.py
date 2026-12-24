"""Opt-in DEV WSGI application. Importing this package does not register a route."""

import json
from functools import lru_cache

import pymysql
from flask import Flask, request
from werkzeug.exceptions import HTTPException

from . import sync
from .store import (
    BOOK,
    CORE,
    MILK,
    SCOPE,
    Problem,
    authorize,
    day,
    demand_dev,
    load_hosted_config,
    one,
    require,
    transaction,
)


def report(c, u):
    start, end = day(request.args.get("from_date")), day(request.args.get("to_date"))
    require(0 <= (end - start).days <= 365, "DATE_RANGE_TOO_LARGE")
    args = (*u["scope"], start, end)
    c.execute(
        f"""SELECT service_date,session_code,direction,
        SUM(expected_ml) recorded_expected_ml, SUM(IF(state='posted',actual_ml,0)) actual_ml,
        SUM(IF(state='posted',amount_minor,0)) total_paise,SUM(state='skipped') skipped
        FROM {MILK}milk_entries WHERE {SCOPE} AND service_date BETWEEN %s AND %s
        GROUP BY service_date,session_code,direction ORDER BY service_date,session_code,direction""",
        args,
    )
    rows = [
        dict(
            r,
            service_date=r["service_date"].isoformat(),
            **{
                k: int(r[k])
                for k in ("recorded_expected_ml", "actual_ml", "total_paise", "skipped")
            },
        )
        for r in c.fetchall()
    ]
    c.execute(
        f"""SELECT a.account_code,SUM(IF(l.side='debit',l.amount_minor,-l.amount_minor)) AS net
        FROM {BOOK}book_journals j JOIN {BOOK}book_journal_lines l USING(tenant_uid,branch_uid,journal_uid)
        JOIN {BOOK}book_accounts a USING(tenant_uid,branch_uid,account_uid) WHERE {SCOPE}
        AND j.business_date BETWEEN %s AND %s AND j.source_stream='dairy' GROUP BY a.account_code""",
        args,
    )
    return {
        "sessions": rows,
        "period_debit_minus_credit_paise": {
            r["account_code"]: int(r["net"]) for r in c.fetchall()
        },
    }


def create_app(prefix="/dev/api/v1/Dairy"):
    app = Flask("Dairy", static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=1048576, DEBUG=False)

    @app.before_request
    def gate():
        demand_dev()
        require(
            request.headers.get("X-Kallah-Env", "dev").lower() == "dev", "DEV_ONLY", 403
        )

    @app.after_request
    def private(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.errorhandler(Problem)
    def problem(exc):
        return {"error_code": exc.code}, exc.status

    @app.errorhandler(HTTPException)
    def http_error(exc):
        return {"error_code": exc.name.upper().replace(" ", "_")}, exc.code

    @app.errorhandler(pymysql.MySQLError)
    def db_error(exc):
        app.logger.warning(
            "Dairy database error number %s", exc.args[0] if exc.args else "unknown"
        )
        return {"error_code": "DATABASE_UNAVAILABLE"}, 503

    @app.get(prefix + "/health")
    def health():
        return {"service": "Dairy", "environment": "dev", "version": "v1"}

    @app.post(prefix + "/sync/push")
    def push():
        body = request.get_json()
        require(isinstance(body, dict))
        return sync.push(request.headers.get("Authorization", ""), body)

    @app.get(prefix + "/sync/pull")
    @app.get(prefix + "/sync/bootstrap")
    @app.get(prefix + "/me")
    @app.get(prefix + "/notifications")
    @app.get(prefix + "/trades/inbox")
    @app.get(prefix + "/report-schedules")
    @app.get(prefix + "/reports")
    def read():
        with transaction() as c:
            u = authorize(c, request.headers.get("Authorization", ""))
            path = request.path[len(prefix) :]
            if path == "/me":
                return {
                    "tenant_id": u["tenant_uid"],
                    "branch_id": u["branch_uid"],
                    "member_id": u["principal_uid"],
                    "installation_id": u["installation_uid"],
                    "business_name": u["display_name"],
                    "timezone": u["timezone_name"],
                }
            if path.startswith("/sync/"):
                return sync.pull(c, u, request.args)
            if path == "/reports":
                return report(c, u)
            if path == "/report-schedules":
                return {"schedules": json.loads(u["report_schedules"] or "[]")}
            if path == "/notifications":
                c.execute(
                    f"""SELECT event_payload FROM {CORE}change_events WHERE {SCOPE}
                    AND stream_code='dairy' AND event_type LIKE 'community_trade.%%'
                    AND dispatch_state<>'none' AND (recipient_uid IS NULL OR recipient_uid=%s)
                    ORDER BY change_seq DESC LIMIT 50""",
                    (*u["scope"], u["principal_uid"]),
                )
                return {
                    "notifications": [
                        json.loads(r["event_payload"]) for r in c.fetchall()
                    ]
                }
            c.execute(
                f"""SELECT trade_uid,version_no,session_code,quantity_value,total_minor,
                seller_tenant_uid,buyer_tenant_uid,service_date FROM {MILK}trade_versions
                WHERE state='pending' AND ((seller_tenant_uid=%s AND seller_branch_uid=%s)
                OR (buyer_tenant_uid=%s AND buyer_branch_uid=%s)) ORDER BY proposed_at DESC LIMIT 100""",
                (*u["scope"], *u["scope"]),
            )
            return {
                "trades": [
                    dict(r, service_date=r["service_date"].isoformat())
                    for r in c.fetchall()
                ]
            }

    @app.get(prefix + "/portal/m/<slug>")
    def storefront(slug):
        with transaction() as c:
            shop = one(
                c,
                f"""SELECT tenant_uid,branch_uid,display_name FROM {CORE}branches
                JOIN {CORE}tenants USING(tenant_uid) WHERE public_slug=%s AND business_type='dairy'
                AND published_at<=UTC_TIMESTAMP(6) AND branches.archived_at IS NULL
                AND tenants.archived_at IS NULL""",
                (slug,),
            )
            require(shop, "STORE_NOT_FOUND", 404)
            c.execute(
                f"""SELECT public_slug,public_snapshot FROM {CORE}branch_catalog_items
                WHERE {SCOPE} AND published_at<=UTC_TIMESTAMP(6) AND archived_at IS NULL
                AND is_available=1 ORDER BY public_slug LIMIT 100""",
                (shop["tenant_uid"], shop["branch_uid"]),
            )
            products = []
            for r in c.fetchall():
                snap = json.loads(r["public_snapshot"])
                if isinstance(snap, dict) and isinstance(snap.get("name"), str):
                    products.append({"slug": r["public_slug"], "name": snap["name"]})
            return {
                "slug": slug,
                "business_name": shop["display_name"],
                "products": products,
            }

    from . import activation, backup
    activation.register(app, prefix)
    backup.register(app, prefix)

    return app


@lru_cache(maxsize=1)
def hosted_app():
    """The DEV worker has already consumed /dev and /api/v1/Dairy."""
    try:
        load_hosted_config()
    except (OSError, ValueError, Problem):
        from werkzeug.wrappers import Response

        return Response(
            '{"error_code":"DEV_NOT_CONFIGURED"}',
            status=503,
            mimetype="application/json",
            headers={"Cache-Control": "no-store"},
        )
    return create_app(prefix="")
