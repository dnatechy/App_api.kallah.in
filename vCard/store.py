"""One transaction per state transition. SQLite is used only by the test harness."""
from contextlib import contextmanager
from hashlib import sha256
import hmac
import json
import base64
from cryptography.fernet import Fernet
from .starter import starter, retheme
import re
import secrets
import time
import uuid
from .model import (Denied, anniversary, check, code_of, display, draft, dump, quote,
                    ready, render_record, slug_of, text, token, THEMES)


class Query:
    def __init__(self, connection, mysql):
        self.cur = connection.cursor()
        self.mysql = mysql

    def execute(self, sql, *params):
        self.cur.execute(sql.replace('?', '%s') if self.mysql else sql, params)
        return self.cur.rowcount

    def one(self, sql, *params, lock=False):
        self.execute(sql + (' FOR UPDATE' if lock and self.mysql else ''), *params)
        row = self.cur.fetchone()
        return dict(row) if row else None

    def all(self, sql, *params):
        self.execute(sql, *params)
        return [dict(r) for r in self.cur.fetchall()]


class Store:
    def __init__(self, connect, config, issuer, mysql=True, clock=time.time):
        self.connect, self.cfg, self.issuer = connect, config, issuer
        self.mysql, self.clock = mysql, clock

    @contextmanager
    def transaction(self):
        conn = self.connect()
        try:
            if self.mysql:
                conn.begin()
            else:
                conn.execute('BEGIN IMMEDIATE')
            yield Query(conn, self.mysql)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def now(self):
        return int(self.clock())

    def mac(self, scope, value):
        return hmac.new(self.cfg['secret'].encode(), (scope + ':' + value).encode(), sha256).hexdigest()

    def throttle(self, key, maximum, seconds=300):
        bucket = self.mac('limit', key)
        now = self.now()
        with self.transaction() as q:
            if self.mysql:
                q.execute('INSERT IGNORE INTO vc_limits(bucket,ends,hits) VALUES(?,?,0)', bucket, now+seconds)
            else:
                q.execute('INSERT OR IGNORE INTO vc_limits(bucket,ends,hits) VALUES(?,?,0)', bucket, now+seconds)
            row = q.one('SELECT * FROM vc_limits WHERE bucket=?', bucket, lock=True)
            if row['ends'] <= now:
                q.execute('UPDATE vc_limits SET ends=?,hits=1 WHERE bucket=?', now+seconds, bucket)
            else:
                check(row['hits'] < maximum, 'WAIT', 429)
                q.execute('UPDATE vc_limits SET hits=hits+1 WHERE bucket=?', bucket)

    def open_session(self):
        raw = secrets.token_urlsafe(32)
        end = self.now() + 1800
        with self.transaction() as q:
            q.execute('DELETE FROM vc_sessions WHERE expires<=?', self.now())
            q.execute('DELETE FROM vc_limits WHERE ends<=?', self.now())
            q.execute('INSERT INTO vc_sessions(sid,expires) VALUES(?,?)', self.mac('session', raw), end)
        return raw, end

    def session(self, q, sid, lock=False):
        rec = q.one('SELECT * FROM vc_sessions WHERE sid=? AND expires>?', sid, self.now(), lock=lock)
        check(rec, 'LOCKED', 401)
        return rec

    def phone_box(self):
        # Only a short-lived, encrypted session copy. Never include it in a card or a response.
        key=base64.urlsafe_b64encode(bytes.fromhex(self.mac('session-phone','v1')))
        return Fernet(key)

    def idle(self, s):
        op=json.loads(s['operation'] or '{}')
        return dump({'contact':op['contact']}) if s['owner_id'] and op.get('contact') else None

    def current(self, row):
        data=json.loads(row['draft'])
        # Old unpublished drafts had no marker. Keep all nonempty owner values.
        if not row['snapshot'] and 'defaults' not in data:
            new=starter(self.assets,data['theme'],row['plan'])
            for key,value in data.items():
                if not value or key=='theme':
                    continue
                if key=='social':
                    new['social'].update(value)
                    new['defaults']=[k for k in new['defaults'] if k not in {'social.'+x for x in value}]
                else:
                    new[key]=value
                    new['defaults']=[k for k in new['defaults'] if k!=key and not k.startswith(key+'.')]
            return new
        return data

    def address(self, row):
        return self.cfg['url'] + (row['slug'] or display(row['code']))

    def owned(self, q, sess, code, lock=False):
        row = q.one('SELECT * FROM vc_cards WHERE code=? AND owner_id=?', code_of(code), sess['owner_id'], lock=lock)
        check(row, 'NOT_FOUND', 404)
        return row

    def read(self, q, code):
        if code_of(code):
            return q.one('SELECT * FROM vc_cards WHERE code=?', code_of(code))
        if re.fullmatch('[a-zA-Z0-9-]{3,40}', code):
            return q.one('SELECT * FROM vc_cards WHERE slug=?', code.lower())
        return None

    def scan(self, q, s, code):
        row = self.read(q, code)
        check(row and row['state'] != 'void', 'NOT_FOUND', 404)
        if row['state'] in ('stock','sold'):
            return dict(screen='setup', code=display(row['code']))
        if not row['snapshot']:
            return dict(screen='mine' if row['owner_id']==s['owner_id'] else 'waiting', code=row['code'])
        if row['expires'] <= self.now():
            return dict(screen='expired')
        return dict(screen='public', code=row['code'])

    def available(self, q, slug, lock=False):
        if slug:
            check(not q.one('SELECT code FROM vc_cards WHERE slug=?', slug, lock=lock), 'TAKEN', 409)

    def precheck(self, q, s, b):
        code = code_of(b.get('code'))
        raw = text(b, 'key', 36).upper().replace('-', '').replace(' ', '')
        row = q.one('SELECT * FROM vc_cards WHERE code=?', code, lock=True)
        digest = self.mac('stand:' + code, raw)
        check(row and row['channel'] == 'stand' and row['state'] == 'sold' and row['sale_ref']
              and hmac.compare_digest(row['key_mac'] or '', digest), 'KEY', 403)
        q.execute('UPDATE vc_sessions SET claim_code=?,claim_mac=?,operation=? WHERE sid=?',
                  code, digest, self.idle(s), s['sid'])
        return dict(code=display(code), plan=row['plan'], years=row['years'])

    def stand(self, q, s):
        row = q.one("SELECT * FROM vc_cards WHERE code=? AND state='sold' AND channel='stand' AND sale_ref IS NOT NULL",
                    s['claim_code'], lock=True)
        check(row and s['claim_mac'] and hmac.compare_digest(row['key_mac'] or '', s['claim_mac']), 'KEY', 403)
        return row

    def begin(self, q, s, b):
        mode = b.get('purpose')
        check(mode in ('login','purchase','claim','alias'))
        if s['owner_id']:
            check(mode!='login','RESTART',409)
            sealed=json.loads(s['operation'] or '{}').get('contact')
            check(sealed,'LOCKED',401)
            mobile=self.phone_box().decrypt(sealed.encode()).decode()
        else:
            mobile = text(b, 'mobile', 10)
        check(re.fullmatch('[6-9][0-9]{9}', mobile), 'MOBILE')
        op = dict(mode=mode, mobile_mac=self.mac('owner', mobile), device=str(uuid.uuid4()),
                  contact=self.phone_box().encrypt(mobile.encode()).decode(), end=min(self.now()+300,s['expires']))
        if mode in ('purchase', 'alias'):
            check(not s['claim_code'], 'PREPAID', 409)
            if mode == 'alias':
                row = self.owned(q, s, b.get('code'))
                check(not row['slug'], 'HAS_SLUG')
                op['target'] = row['code']
                plan, years = row['plan'], row['years']
            else:
                plan, years = b.get('plan'), b.get('years')
                op['theme'] = text(b, 'theme')
                check(op['theme'] in THEMES, 'THEME')
            slug = slug_of(b.get('slug')) if b.get('slug') or mode=='alias' else None
            self.available(q, slug)
            op['quote'] = quote(plan, years, slug, self.cfg['tax_bps'], mode=='alias')
        if mode == 'claim':
            op['target'] = self.stand(q, s)['code']
        if mode=='alias' or (s['owner_id'] and mode in ('purchase','claim')):
            check(q.one('SELECT owner_id FROM vc_accounts WHERE owner_id=? AND phone_lookup=?',
                        s['owner_id'], op['mobile_mac']), 'USE_OWNER_PHONE', 403)
        proof = self.issuer(dict(mobile=mobile, installation=op['device']), False)
        op.update(rid=proof['request_id'], proof=proof['proof'])
        q.execute('UPDATE vc_sessions SET operation=? WHERE sid=?', dump(op), s['sid'])
        return dict(device=op['device'][:8], ends=op['end'], quote=op.get('quote'), purpose=mode)

    def verify(self, q, s, b):
        op = json.loads(s['operation'] or '{}')
        check(op.get('end',0) > self.now(), 'RESTART', 409)
        pin = text(b, 'otp', 4)
        check(re.fullmatch('[0-9]{4}', pin), 'OTP')
        mode, bill = op['mode'], op.get('quote')
        if mode == 'claim':
            row = self.stand(q, s)
            check(row['code'] == op['target'], 'KEY')
        if bill:
            self.available(q, bill['slug'], lock=True)
        if mode == 'alias':
            check(not self.owned(q, s, op['target'], True)['slug'], 'HAS_SLUG')
        ok = self.issuer(dict(installation=op['device'], request_id=op['rid'], proof=op['proof'], code=pin), True)
        check(ok is True and self.now() < op['end'], 'RESTART', 403)
        owner = q.one('SELECT owner_id FROM vc_accounts WHERE phone_lookup=?', op['mobile_mac'], lock=True)
        oid = owner['owner_id'] if owner else uuid.uuid4().hex
        if not owner:
            q.execute('INSERT INTO vc_accounts VALUES(?,?,?)', oid, op['mobile_mac'], self.now())
        code = op.get('target')
        if mode=='claim':
            data = starter(self.assets,'t001' if row['plan']=='business' else 't007',row['plan'])
            check(q.execute("""UPDATE vc_cards SET owner_id=?,state='claimed',key_mac=NULL,draft=?
                         WHERE code=? AND key_mac=? AND owner_id IS NULL AND state='sold'""",
                         oid, dump(data), code, s['claim_mac']) == 1, 'KEY', 409)
        if mode=='purchase':
            for _ in range(16):
                code = token(6)
                if not q.one('SELECT code FROM vc_cards WHERE code=?', code, lock=True):
                    break
            else:
                raise Denied('RESTART', 409)
            data = starter(self.assets,op['theme'],bill['plan'])
            q.execute("""INSERT INTO vc_cards(code,channel,plan,years,state,owner_id,slug,draft,created)
                         VALUES(?,'web',?,?,'claimed',?,?,?,?)""",
                      code,bill['plan'],bill['years'],oid,bill['slug'],dump(data),self.now())
        if mode=='alias':
            check(q.execute('UPDATE vc_cards SET slug=? WHERE code=? AND owner_id=? AND slug IS NULL',
                            bill['slug'], code, oid)==1, 'HAS_SLUG')
        if bill:
            q.execute('INSERT INTO vc_orders VALUES(?,?,?,?,?,?)',
                      op['rid'].replace('-', ''), oid, code, mode, dump(bill), self.now())
        raw = secrets.token_urlsafe(32)
        q.execute('UPDATE vc_sessions SET sid=?,owner_id=?,operation=?,claim_code=NULL,claim_mac=NULL WHERE sid=?',
                  self.mac('session', raw), oid, dump({'contact':op['contact']}), s['sid'])
        return dict(code=code, purpose=mode, expires=s['expires'], _cookie=raw)

    def summary(self, row):
        return {**{k:row[k] for k in ('channel','plan','years','slug','revision','published_revision','first_publish','expires')},
                'code':display(row['code']), 'address':self.address(row),
                'permanent':self.cfg['url']+display(row['code']), 'data':self.current(row)}

    def edit(self, q, s, b, action):
        row = self.owned(q,s,b.get('code'),True)
        rev = row['revision']
        check(b.get('revision') == rev,'CONFLICT',409)
        now = self.now()
        if action in ('save','design'):
            if action=='design':
                theme=text(b,'theme')
                check(theme in THEMES,'THEME')
                data=retheme(self.current(row),starter(self.assets,theme,row['plan']))
            else:
                data = draft(b.get('data'), row['plan'])
            if dump(data) != row['draft']:
                q.execute('UPDATE vc_cards SET revision=?,draft=? WHERE code=?',rev+1,dump(data),row['code'])
        else:
            check(not row['expires'] or now < row['expires'], 'EXPIRED', 409)
            current=self.current(row)
            ready(current, row['plan'])
            if dump(current)!=row['draft']:
                q.execute('UPDATE vc_cards SET draft=? WHERE code=?',dump(current),row['code'])
            if row['published_revision'] != rev:
                q.execute('INSERT INTO vc_releases VALUES(?,?,?,?)',row['code'],rev,row['draft'],now)
                q.execute("""UPDATE vc_cards SET snapshot=draft,published_revision=revision,
                          first_publish=COALESCE(first_publish,?),expires=COALESCE(expires,?) WHERE code=?""",
                          now,anniversary(now,row['years']),row['code'])
        return self.summary(self.owned(q,s,row['code']))

    def action(self, sid, action, b, ip):
        with self.transaction() as q:
            self.session(q, sid)
        if action in ('key','begin','verify'):
            self.throttle(action+':'+ip, {'key':20,'begin':10,'verify':24}[action])
            if action=='key':
                self.throttle('stand:'+code_of(b.get('code')), 8)
        with self.transaction() as q:
            s = self.session(q, sid, True)
            if action=='me':
                cards = q.all('SELECT * FROM vc_cards WHERE owner_id=? ORDER BY created DESC', s['owner_id'])
                return dict(logged=bool(s['owner_id']), cards=[self.summary(r) for r in cards],
                            ends=s['expires'], prices=self.cfg['tax_bps'], pending=bool(s['claim_code']))
            if action=='logout':
                q.execute('DELETE FROM vc_sessions WHERE sid=?',sid)
                return {}
            if action=='cancel':
                q.execute('UPDATE vc_sessions SET operation=?,claim_code=NULL,claim_mac=NULL WHERE sid=?',self.idle(s),sid)
                return {}
            if action=='key':
                return self.precheck(q,s,b)
            if action=='scan':
                return self.scan(q,s,text(b,'code'))
            if action=='available':
                slug = slug_of(b.get('slug'))
                self.available(q,slug)
                return dict(slug=slug)
            if action=='begin':
                return self.begin(q,s,b)
            if action=='verify':
                return self.verify(q,s,b)
            if action in ('save','design','publish'):
                return self.edit(q,s,b,action)
            raise Denied('NOT_FOUND',404)

    def record(self, sid, code, private):
        with self.transaction() as q:
            s = self.session(q,sid)
            row = self.owned(q,s,code) if private else self.read(q,code)
            check(row and (private or (row['snapshot'] and row['expires'] > self.now())), 'NOT_FOUND',404)
            data = json.loads(row['draft' if private else 'snapshot'])
            return render_record(row['code'],row['plan'],data,self.address(row))

