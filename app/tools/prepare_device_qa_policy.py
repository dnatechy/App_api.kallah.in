"""Prepare an inactive v2 policy for the approved installation; no DB/enablement."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from app.core.pilot import DEVICE_QA_MODE, DEVICE_QA_SCOPE, FEATURES, _pairs


def prepare(scope, now, seconds=7200):
    fields = set(DEVICE_QA_SCOPE) | {'role_code', 'plan_code', 'license_expires_at'}
    if (not isinstance(scope, dict) or set(scope) != fields
            or any(type(scope[k]) is not type(v) or scope[k] != v for k, v in DEVICE_QA_SCOPE.items())
            or scope['role_code'] != 'owner' or scope['plan_code'] != 'diamond'
            or type(now) is not int or now <= 0 or type(seconds) is not int
            or not 1 <= seconds <= 7200 or type(scope['license_expires_at']) is not int
            or now + seconds > scope['license_expires_at']):
        raise ValueError('current reviewed Diamond QA metadata required')
    return dict(v=2, mode=DEVICE_QA_MODE, approval_id=str(uuid4()),
        issued_at=now, expires_at=now + seconds,
        entries=[{**DEVICE_QA_SCOPE, 'features':sorted(FEATURES)}])


def write_pending(policy, output):
    path = Path(output)
    root = Path(__file__).resolve().parents[2]
    if (not path.is_absolute() or path != path.resolve() or path.is_symlink()
            or not path.name.endswith('.pending.json') or path.is_relative_to(root)
            or any(p in ('public_html', 'www', 'api.kallah.in') for p in path.parts)
            or not path.parent.is_dir()
            or (os.name != 'nt' and path.parent.stat().st_mode & 0o077)):
        raise ValueError('unused private pending path required')
    raw = (json.dumps(policy, sort_keys=True, separators=(',', ':')) + '\n').encode()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
        getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(descriptor, 'wb') as target:
        target.write(raw)
        target.flush()
        os.fsync(target.fileno())
    return hashlib.sha256(raw).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scope-json', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--seconds', type=int, default=7200)
    args = parser.parse_args()
    try:
        scope = json.loads(Path(args.scope_json).read_text(encoding='utf-8'), object_pairs_hook=_pairs)
        policy = prepare(scope, int(time.time()), args.seconds)
        digest = write_pending(policy, args.output)
    except Exception:
        print('QA_POLICY_PREPARATION_FAILED: review scope/window/private path; no setting changed')
        return 2
    print('PENDING_DEVICE_QA_POLICY_NOT_ENABLED')
    print('approval_id=' + policy['approval_id'])
    print('sha256=' + digest)
    print('issued_at=' + str(policy['issued_at']))
    print('expires_at=' + str(policy['expires_at']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
