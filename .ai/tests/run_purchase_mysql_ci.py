"""Create only a NEW per-run Purchase test schema in the existing CI service.

No configurable host, root secret or production URL. No DROP/reset/restore.
Existing kallah_phase0_ci fixtures and their destructive-target guards stay
unchanged. This script must never be run by application or hosting startup.
"""
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pymysql
from sqlalchemy.engine import URL


def main():
    engine = os.getenv('KALLAH_PURCHASE_CI_ENGINE')
    if os.getenv('GITHUB_ACTIONS') != 'true' or engine not in ('mysql8', 'mariadb1011'):
        print('REFUSED: requires the explicit disposable GitHub database job')
        return 2
    # These credentials exist only in .github/workflows/phase0-api.yml's service.
    with pymysql.connect(host='127.0.0.1', port=3306, user='root',
                         password='ephemeral_ci_only', autocommit=True) as db:
        with db.cursor() as cursor:
            cursor.execute('SELECT VERSION(),@@port')
            version, port = cursor.fetchone()
            expected = (version.startswith('8.') and 'MariaDB' not in version) if engine == 'mysql8' else (
                version.startswith('10.11.') and 'MariaDB' in version)
            if not expected or port != 3306:
                raise RuntimeError('Disposable CI service version/port mismatch')
            suffix, marker, password = secrets.token_hex(4), secrets.token_hex(32), secrets.token_hex(24)
            database, user = 'purchase_read_' + suffix + '_kallah_qa', 'purchase_' + suffix
            # Identifiers contain only fixed text and generated hex, never input.
            cursor.execute('CREATE DATABASE `' + database + '` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
            cursor.execute('CREATE TABLE `' + database + '`.qa_disposable_marker(ownership_token VARCHAR(64) NOT NULL)')
            cursor.execute('INSERT INTO `' + database + '`.qa_disposable_marker VALUES(%s)', (marker,))
            cursor.execute('CREATE USER %s@%s IDENTIFIED BY %s', (user, '%', password))
            cursor.execute('GRANT ALL ON `' + database + '`.* TO %s@%s', (user, '%'))
    environment = os.environ.copy()
    environment['KALLAH_PURCHASE_MYSQL_URL'] = URL.create('mysql+pymysql', username=user,
        password=password, host='127.0.0.1', port=3306, database=database).render_as_string(hide_password=False)
    environment['KALLAH_PURCHASE_MYSQL_MARKER'] = marker
    print('DISPOSABLE PURCHASE ENGINE:', version, flush=True)
    return subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', '.ai/tests',
        '-p', 'test_purchase_mysql.py', '-v'], cwd=Path(__file__).parents[2], env=environment).returncode


if __name__ == '__main__':
    sys.exit(main())
