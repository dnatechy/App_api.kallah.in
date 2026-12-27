"""Publish smoke-test: activation + owner-only MySQL/R2 diagnostics."""
from __future__ import annotations
import os
import secrets
from flask import Flask, g, request
from app.core.errors import register_error_handlers


def create_app(test_config: dict | None = None) -> Flask:
    from app.core.config import load_settings
    app = Flask(__name__)
    app.config.update(load_settings())
    if test_config:
        app.config.update(test_config)
    app.config["DEBUG"] = False
    app.config["PROPAGATE_EXCEPTIONS"] = False

    @app.before_request
    def request_id() -> None:
        g.request_id = secrets.token_hex(12)
        sector = os.getenv("KALLAH_DEPLOY_ENV")
        header = request.headers.get("X-Kallah-Env")
        if sector and header is not None and header.strip().lower() != sector:
            from app.core.errors import ApiError
            raise ApiError(409, "ENVIRONMENT_MISMATCH", "Request environment does not match API")

    @app.after_request
    def secure_headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Request-ID"] = g.get("request_id", "")
        return response

    register_error_handlers(app)
    from app.modules.health.routes import blueprint as health
    from app.modules.auth.routes import blueprint as auth
    from app.modules.devices.routes import blueprint as devices
    from app.modules.diagnostics.routes import blueprint as diagnostics, check_dashboard
    from app.modules.sync.routes import blueprint as sync
    from app.modules.inventory.routes import blueprint as inventory
    from app.modules.suppliers.routes import blueprint as suppliers
    from app.modules.phase1.routes import blueprint as phase1
    from app.modules.purchases.routes import blueprint as purchases
    from app.modules.capabilities.routes import blueprint as capabilities
    from app.modules.business_counter.routes import blueprint as business_counter
    from app.modules.app_updates.routes import blueprint as app_updates
    from app.modules.voice_models.routes import blueprint as voice_models
    from app.modules.media_sync.routes import blueprint as media_sync
    from app.modules.feedback.routes import blueprint as feedback
    for blueprint in (health, auth, devices, diagnostics, sync, inventory, suppliers, phase1, purchases, capabilities, business_counter, app_updates, voice_models, media_sync, feedback):
        app.register_blueprint(blueprint, url_prefix="/api/v1")

    from app.modules.platform_admin.routes import blueprint as platform_admin
    from app.modules.platform_admin.cli import cli as platform_admin_cli
    app.register_blueprint(platform_admin, url_prefix="/api/v1/admin")
    app.cli.add_command(platform_admin_cli)
    from app.modules.v05.routes import bp as native
    app.register_blueprint(native, url_prefix='/api/v1/v05')

    app.add_url_rule("/check", view_func=check_dashboard)

    @app.get("/")
    def index():
        from app.core.response import success
        return success({"service":"kallah-api","api_version":"v1",
                        "status":"running","scope":"device-activation-test"})

    # The shared gateway consumes /dev. Keep all Dairy imports off legacy requests.
    if os.getenv("KALLAH_DEPLOY_ENV") == "dev":
        from werkzeug.middleware.dispatcher import DispatcherMiddleware

        def dairy_dev(environ, start_response):
            from Dairy import hosted_app
            return hosted_app()(environ, start_response)

        def vcard_dev(environ, start_response):
            from vCard import hosted_app
            return hosted_app(app)(environ, start_response)

        app.wsgi_app = DispatcherMiddleware(app.wsgi_app, {
            "/api/v1/Dairy": dairy_dev, "/api/v1/vCard": vcard_dev,
        })
    return app
