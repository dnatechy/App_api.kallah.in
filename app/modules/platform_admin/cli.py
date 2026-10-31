"""Private operator commands. Never called by HTTP or startup."""
import base64
import hashlib
from pathlib import Path
import click
from flask.cli import with_appcontext
from sqlalchemy import select, insert, update, func
from . import tables as t, crypto as c, service as s


@click.group('platform-admin')
def cli():
    """Private trusted-terminal bootstrap/revocation, independent of feature flag."""


@cli.command('enroll-phone')
@click.option('--installation-id', required=True)
@click.option('--public-key-file', required=True, type=click.Path(exists=True, dir_okay=False))
@click.option('--fingerprint', required=True, help='SHA-256 hex displayed on the physically verified phone.')
@click.option('--label', required=True)
@click.option('--physically-verified', is_flag=True, required=True)
@with_appcontext
def enroll(installation_id, public_key_file, fingerprint, label, physically_verified):
    """Enroll at most two phones. Input file contains BASE64 X.509 SPKI DER, no private key."""
    phone = c.uuid(installation_id)
    raw = base64.b64decode(Path(public_key_file).read_text(encoding='utf-8').strip(), validate=True)
    c.public_key(raw)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != fingerprint.lower().replace(':', '') or len(label) > 80 or not label.strip():
        raise click.ClickException('Fingerprint mismatch or invalid label. Nothing changed.')
    click.echo('Installation: ' + phone + '\nSHA-256 SPKI: ' + actual)
    click.confirm('I verified these values on the physically trusted Admin phone', abort=True)
    with s.engine().begin() as db:
        from .management import meta
        for table in list(t.metadata.tables.values()) + list(meta.tables.values()):
            db.execute(select(table).limit(0))  # Read-only prerequisite check; no DDL.
        # Advisory bootstrap lock also serializes concurrent first enrollment (MySQL).
        if db.dialect.name == 'mysql':
            from sqlalchemy import text
            if db.execute(text("SELECT GET_LOCK('kallah-platform-admin-bootstrap',10)")).scalar_one() != 1:
                raise click.ClickException('Another bootstrap is running')
        try:
            account = db.execute(select(t.admins).where(t.admins.c.admin_id == 1).with_for_update()).mappings().first()
            if not account:
                db.execute(insert(t.admins).values(admin_id=1, status='active', schema_version=5, created_at=c.now()))
            elif account['schema_version'] != 5 or account['status'] != 'active':
                raise click.ClickException('Review account/schema status first')
            if db.execute(select(func.count()).select_from(t.devices).where(t.devices.c.status == 'active')).scalar_one() >= 2:
                raise click.ClickException('Two phones already enrolled; revoke the lost phone first')
            if db.execute(select(t.devices.c.installation_id).where(t.devices.c.installation_id == phone)).first():
                raise click.ClickException('Installation already known. Never replace a key in place.')
            db.execute(insert(t.devices).values(installation_id=phone, admin_id=1, public_key=raw,
                fingerprint=actual, label=label.strip(), status='active', created_at=c.now()))
            db.execute(insert(t.audit).values(audit_id=c.uid(), installation_id=phone,
                event='operator.phone.enrolled', target_id=phone, outcome='completed', created_at=c.now()))
        finally:
            if db.dialect.name == 'mysql':
                db.execute(text("SELECT RELEASE_LOCK('kallah-platform-admin-bootstrap')"))
    click.echo('Enrollment committed. Feature flag was NOT changed.')


@cli.command('revoke-phone')
@click.option('--installation-id', required=True)
@click.option('--reason', required=True)
@with_appcontext
def revoke(installation_id, reason):
    """Revoke phone and all browser/mobile sessions it authorized. Private recovery path."""
    phone = c.uuid(installation_id)
    if not reason.strip():
        raise click.ClickException('Operator incident reason required')
    click.confirm('Revoke this phone and all sessions it authorized', abort=True)
    with s.transaction() as db:
        s.device(db, phone)
        db.execute(update(t.devices).where(t.devices.c.installation_id == phone).values(status='revoked', revoked_at=c.now()))
        db.execute(update(t.sessions).where(t.sessions.c.installation_id == phone).values(revoked_at=c.now()))
        db.execute(insert(t.audit).values(audit_id=c.uid(), installation_id=phone,
            event='operator.phone.revoked', target_id=phone, outcome='completed', created_at=c.now()))
    click.echo('Revocation committed. Keep the incident reason in the private operator log.')
