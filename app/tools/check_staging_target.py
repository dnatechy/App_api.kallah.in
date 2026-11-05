"""Read-only isolated staging target and unauthenticated HTTP preflight.

Does not deploy, restart, connect to SQL, issue credentials or change flags.
Existing activation/Phase0/Phase1 metadata checks must also pass separately.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
from app.core.config import load_settings

FLAGS = ('KALLAH_DEVICE_TEST_ENABLED', 'KALLAH_SYNC_PHASE0_ENABLED',
    'KALLAH_PHASE1_INVENTORY_READ_ENABLED', 'KALLAH_PHASE1_STOCK_ENABLED',
    'KALLAH_PHASE1_SUPPLIER_ENABLED', 'KALLAH_PHASE1_QA_ENABLED')
ENDPOINTS = ('health', 'devices/status', 'sync/capabilities', 'inventory/products',
    'suppliers', 'phase1/state')
PRODUCTION_ROOT = Path('/home/dnatechy/api.kallah.in')
PRODUCTION_VENV = Path('/home/dnatechy/virtualenv/api.kallah.in')


def validate_url(value):
    parsed = urlsplit(value)
    host = (parsed.hostname or '').lower().rstrip('.')
    if (parsed.scheme != 'https' or not host or '.' not in host or
            host == 'api.kallah.in' or host.endswith('.api.kallah.in') or
            host.endswith(('.invalid', '.localhost')) or
            parsed.username is not None or parsed.password is not None or
            parsed.port not in (None, 443) or parsed.path != '/api/v1' or
            parsed.query or parsed.fragment):
        raise ValueError('ISOLATED_HTTPS_TARGET_REQUIRED')
    return value


def validate_local(args):
    root = Path(args.expected_root).resolve()
    venv = Path(args.expected_venv).resolve()
    if (root.is_relative_to(PRODUCTION_ROOT) or venv.is_relative_to(PRODUCTION_VENV) or
            root != Path(__file__).resolve().parents[2] or Path.cwd().resolve() != root):
        raise ValueError('ISOLATED_CHECKOUT_REQUIRED')
    # Do NOT realpath venv/bin/python: it commonly symlinks to system Python.
    # The running interpreter's prefix proves the selected virtual environment.
    if Path(sys.prefix).resolve() != venv or sys.prefix == sys.base_prefix:
        raise ValueError('ISOLATED_VIRTUALENV_REQUIRED')
    if not re.fullmatch(r'[0-9a-f]{40}', args.expected_sha):
        raise ValueError('EXACT_REVIEWED_SHA_REQUIRED')
    for command, expected in [(['branch', '--show-current'], 'phase1-stock-ledger-api'),
                              (['rev-parse', 'HEAD'], args.expected_sha),
                              (['status', '--porcelain'], '')]:
        result = subprocess.run(['git', *command], capture_output=True, text=True, check=True)
        if result.stdout.strip() != expected:
            raise ValueError('CLEAN_REVIEWED_DEVELOPMENT_CHECKOUT_REQUIRED')
    load_settings()
    if (os.getenv('APP_ENV') != 'staging' or os.getenv('DB_TIMEZONE') != '+00:00' or
            os.getenv('KALLAH_PLATFORM_ADMIN_ENABLED', 'false').lower() != 'false' or
            any(os.getenv(flag, '').lower() != 'true' for flag in FLAGS)):
        raise ValueError('ISOLATED_QA_CONFIGURATION_REQUIRED')
    if (not re.fullmatch(r'[A-Za-z0-9_]{1,64}', args.expected_database) or
            not args.expected_database.endswith('_kallah_qa') or
            os.getenv('DB_NAME') != args.expected_database):
        raise ValueError('ISOLATED_DATABASE_REQUIRED')
    if (not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,61}[a-z0-9]', args.expected_r2_bucket) or
            not args.expected_r2_bucket.endswith('-qa') or
            os.getenv('R2_BUCKET') != args.expected_r2_bucket):
        raise ValueError('ISOLATED_R2_BUCKET_REQUIRED')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def read_response(url):
    request = Request(url, headers={'Accept': 'application/json'}, method='GET')
    try:
        response = build_opener(NoRedirect()).open(request, timeout=20)
    except HTTPError as error:
        response = error
    with response:
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError('HTTP_RESPONSE_TOO_LARGE')
        return response.code, json.loads(raw)


def check_http(url):
    validate_url(url)
    for endpoint in ENDPOINTS:
        status, body = read_response(url + '/' + endpoint)
        if endpoint == 'health':
            valid = (status == 200 and isinstance(body, dict) and body.get('success') is True and
                     body.get('data') == {'service': 'kallah-api', 'status': 'ok'})
        else:
            valid = (status == 401 and isinstance(body, dict) and body.get('success') is False and
                     isinstance(body.get('error'), dict) and body['error'].get('code') == 'AUTH_REQUIRED')
        if not valid:
            raise ValueError('HTTP_EXPECTATION_FAILED')
        # Never print provider responses, URLs, headers, credentials or SQL.
        print('CHECK route ' + endpoint + ' OK')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('expected-root', 'expected-venv', 'expected-sha', 'expected-database', 'expected-r2-bucket', 'url'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args(argv)
    stage = 'TARGET'
    safe_categories = {
        'ISOLATED_HTTPS_TARGET_REQUIRED', 'ISOLATED_CHECKOUT_REQUIRED',
        'ISOLATED_VIRTUALENV_REQUIRED', 'EXACT_REVIEWED_SHA_REQUIRED',
        'CLEAN_REVIEWED_DEVELOPMENT_CHECKOUT_REQUIRED', 'ISOLATED_QA_CONFIGURATION_REQUIRED',
        'ISOLATED_DATABASE_REQUIRED', 'ISOLATED_R2_BUCKET_REQUIRED',
        'HTTP_RESPONSE_TOO_LARGE', 'HTTP_EXPECTATION_FAILED',
    }
    try:
        validate_url(args.url)  # Refuse production BEFORE any network access.
        stage = 'LOCAL'
        validate_local(args)
        print('CHECK isolated source, virtualenv and configuration OK (values hidden)')
        stage = 'HTTP'
        check_http(args.url)
    except Exception as error:
        # Only our fixed labels can cross the operator boundary. Never stringify
        # unexpected exceptions: drivers/HTTP libraries may embed credentials.
        category = str(error) if type(error) is ValueError and str(error) in safe_categories else stage + '_CHECK_UNAVAILABLE'
        print('STAGING_PREFLIGHT_FAILED category=' + category + ' stage=' + stage)
        print('Inspect target/source/virtualenv/configuration/TLS/route availability privately; no response or secret printed.')
        return 2
    print('STAGING_ROUTE_PREFLIGHT_READY: no writes. Backup, real activation, authorization and two-device acceptance still required.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
