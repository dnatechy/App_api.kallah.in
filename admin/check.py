"""Run from the API child root with python -B -m admin.check."""
import secrets
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    env = Path.cwd().name.lower()
    if env not in {"dev", "tst", "prd"}:
        raise SystemExit("Run from an environment checkout")
    sys.path.insert(0, str(Path.home()/".kallah-private"/"admin-sync"/env))
    from sqlcipher3 import dbapi2 as sql
    key = secrets.token_hex(32)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/"proof.db"
        db = sql.connect(str(path))
        db.execute("PRAGMA key = \"x'" + key + "'\"")
        version = db.execute("PRAGMA cipher_version").fetchone()
        if not version:
            raise SystemExit("SQLCipher unavailable")
        db.execute("CREATE TABLE proof (value INTEGER)")
        db.execute("INSERT INTO proof VALUES (17)")
        db.commit()
        db.close()
        if path.read_bytes().startswith(b"SQLite format"):
            raise SystemExit("Encryption unavailable")
        db = sql.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)
        db.execute("PRAGMA key = \"x'" + key + "'\"")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        if db.execute("SELECT value FROM proof").fetchone() != (17,):
            raise SystemExit("Read check failed")
        db.close()
        print("ADMIN_CIPHER_OK", env, version[0])
