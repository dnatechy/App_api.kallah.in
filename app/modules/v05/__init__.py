"""Native POS, exclusively in pinned DEV deployments."""
import os
from pathlib import Path
from flask import current_app


def enabled():
    return (os.environ.get("KALLAH_DEPLOY_ENV") == "dev" and
            os.environ.get("DB_NAME") == "dnatechy_kallah" and
            os.environ.get("R2_BUCKET") == "kallah-dev" and
            (os.environ.get("KALLAH_V05") == "1" or
             (Path(__file__).resolve().parents[3] / ".v05-enabled").is_file())) or (
        current_app.testing and current_app.config.get("V05_TEST") is True)
