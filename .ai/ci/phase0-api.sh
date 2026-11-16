#!/usr/bin/env bash
set -eo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
case "${1:-}" in
  1)
    python -m pip install -r requirements.txt
    ;;
  2)
    python -m compileall -q app .ai/tests .ai/scripts/maintenance
    ;;
  3)
    PYTHONPATH=.:.ai/scripts python -m unittest discover -s .ai/tests -v
    ;;
  4)
    python -m pip install -r requirements.txt
    ;;
  5)
    PYTHONPATH=.:.ai/scripts python -m unittest discover -s .ai/tests -p test_phase0_mysql.py -v
    ;;
  6)
    PYTHONPATH=.:.ai/scripts python -m unittest discover -s .ai/tests -p test_stock_mysql.py -v
    ;;
  7)
    PYTHONPATH=.:.ai/scripts python -m unittest discover -s .ai/tests -p test_supplier_mysql.py -v
    ;;
  8)
    PYTHONPATH=.:.ai/scripts python -m unittest discover -s .ai/tests -p test_phase1_mysql.py -v
    ;;
  9)
    PYTHONPATH=.:.ai/scripts python -m unittest discover -s .ai/tests -p test_phase1_schema_mysql.py -v
    ;;
  10)
    PYTHONPATH=.:.ai/scripts python -m unittest discover -s .ai/tests -p test_device_qa_mysql.py -v
    ;;
  11)
    PYTHONPATH=.:.ai/scripts python .ai/tests/run_purchase_mysql_ci.py
    ;;
  12)
    set -euo pipefail
    umask 077
    test "$GITHUB_ACTIONS" = true
    test -n "$CI_CONTAINER"
    docker exec "$CI_CONTAINER" "$CI_CLIENT" -uroot -pephemeral_ci_only -N -B -e 'SELECT VERSION()'
    docker exec "$CI_CONTAINER" "$CI_DUMP" -uroot -pephemeral_ci_only --single-transaction --quick --hex-blob --routines --events --triggers --skip-add-drop-table --no-create-db kallah_phase0_ci > "$RUNNER_TEMP/phase01-backup.sql"
    test -s "$RUNNER_TEMP/phase01-backup.sql"
    sha256sum "$RUNNER_TEMP/phase01-backup.sql" > "$RUNNER_TEMP/phase01-backup.sha256"
    sha256sum -c "$RUNNER_TEMP/phase01-backup.sha256"
    docker exec "$CI_CONTAINER" "$CI_CLIENT" -uroot -pephemeral_ci_only -e 'CREATE DATABASE kallah_restore_ci'
    docker exec -i "$CI_CONTAINER" "$CI_CLIENT" -uroot -pephemeral_ci_only kallah_restore_ci < "$RUNNER_TEMP/phase01-backup.sql"
    printf '[client]\nhost=127.0.0.1\nport=3306\nuser=root\npassword=ephemeral_ci_only\n' > "$RUNNER_TEMP/verify-client.cnf"
    python .ai/scripts/maintenance/run_tool.py verify_database_backup --source-cnf "$RUNNER_TEMP/verify-client.cnf" --source-database kallah_phase0_ci --restore-cnf "$RUNNER_TEMP/verify-client.cnf" --restore-database kallah_restore_ci
    echo 'DISPOSABLE_BACKUP_RESTORE_OK - not a live hosting backup'
    ;;
  *) echo "Unknown CI step" >&2; exit 2 ;;
esac
