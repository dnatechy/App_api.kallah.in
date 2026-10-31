"""MilesWeb Passenger WSGI entry point (and local dev_server.py target)."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from app import create_app  # noqa: E402

application = create_app()
