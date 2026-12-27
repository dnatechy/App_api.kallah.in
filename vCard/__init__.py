"""DEV-only VCard WSGI slice. Shared KALLAH API consumes /dev/api/v1/vCard."""
import base64
import hashlib
import hmac
import html
import json
import os
import re
import time
from functools import lru_cache
from http import HTTPStatus
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit
from .model import Denied, check, dump, THEMES
from .store import Store

HOME = Path.home()/'private/kallah-vcard-dev'
WEB = Path(__file__).resolve().parent/'web'
TYPES = {'html':'text/html; charset=utf-8', 'json':'application/json; charset=utf-8',
         'css':'text/css; charset=utf-8','js':'application/javascript; charset=utf-8',
         'ttf':'font/ttf','txt':'text/plain','jpg':'image/jpeg','png':'image/png','webp':'image/webp'}
COOKIE = '__Secure-kvcdev'
UPSTREAM = 'https://api.kallah.in/dev/api/v1/vCard/'
URL = 'https://vcard.kallah.in/'


def settings():
    c = json.loads((HOME/'config.json').read_text())
    check(c['url'] in (UPSTREAM,URL) and len(c['secret'])>=48 and type(c['tax_bps']) is int and 0<=c['tax_bps']<=5000, 'CONFIG',503)
    c['url']=URL
    c['front']=(HOME/'front.key').read_text().strip()
    check(re.fullmatch('[0-9a-f]{64}',c['front']),'CONFIG',503)
    return c


def mysql_connect(cfg):
    import pymysql
    return pymysql.connect(host='127.0.0.1', user='dnatechy_vcdev', password=cfg['password'],
                           database='dnatechy_vcard_dev', cursorclass=pymysql.cursors.DictCursor,
                           charset='utf8mb4', connect_timeout=4, read_timeout=10, write_timeout=10)


def issuer(body, verify):
    # DEV-only issuer, including its rate/attempt limits. Discard POS credentials.
    from Dairy.activation import admin_login
    from Dairy.store import Problem
    try:
        return admin_login(body, verify)
    except Problem as exc:
        raise Denied(exc.code, exc.status) from None


def encode(data):
    return dump(data).replace('<',r'\u003c').replace('>',r'\u003e').replace('&',r'\u0026')


class Site:
    def __init__(self, db, assets, secure=True):
        self.db, self.assets, self.secure = db, assets, secure
        db.assets=assets
        self.base = urlsplit(db.cfg['url']).path
        self.cookie = COOKIE if secure else 'local-test'

    def page(self, name, ends=0, **context):
        shell = (WEB/name).read_text()
        # Passenger runs a worker per request and its shared path grammar excludes dots.
        # Bundle the private UI, fonts and previews without changing the common gateway.
        css=(WEB/'studio.css').read_text()
        if name=='gate.html':
            css=css[css.index(':root'):]
        else:
            for style in ('bold','regular'):
                font=base64.b64encode((self.assets/(style+'.ttf')).read_bytes()).decode()
                css=css.replace(style+'.ttf','data:font/ttf;base64,'+font)
            for src,source in [('assets/qr.js',self.assets/'qr.js'),('ui.js',WEB/'ui.js'),('studio.js',WEB/'studio.js')]:
                shell=shell.replace('<script src="'+src+'"></script>','<script>'+source.read_text()+'</script>')
            context['gallery']=json.loads((self.assets/'gallery.json').read_text())
        shell=shell.replace('<link rel="stylesheet" href="studio.css">','<style>'+css+'</style>')
        return (shell.replace('@@BASE@@', self.base)
                .replace('@@ENDS@@', str(ends)).replace('@@DATA@@', encode(context)))

    def render(self, record, ends):
        theme = record['template_id']
        shell = (self.assets/(theme+'.html')).read_text()
        common=record['common']
        title=common.get('meta_title') or ' · '.join(filter(None,[common.get('name'),common.get('headline')])) or 'VCard'
        desc=common.get('meta_description') or common.get('about','')[:230]
        escape=lambda s:html.escape(s,quote=True).replace('@','&#64;')
        head='<title>'+escape(title)+'</title>'
        for kind, key, val in [('name','description',desc), ('name','keywords',common.get('meta_keywords')),
                               ('property','og:title',title), ('property','og:description',desc),
                               ('property','og:url',record.get('outbound',{}).get('card_url'))]:
            if val:
                head+=f'<meta {kind}="{key}" content="{escape(val)}">'
        if record.get('favicon'):
            head+='<link rel="icon" type="image/png" sizes="64x64" href="'+escape(record['favicon'])+'">'
        shell=shell.replace('<title>VCard</title>',head)
        if record['card_id']=='preview_'+theme or common.get('starter_banner') or common.get('starter_logo'):
            for file in (self.assets/theme).iterdir():
                uri='data:'+TYPES[file.suffix[1:]]+';base64,'+base64.b64encode(file.read_bytes()).decode()
                shell=shell.replace('@@BASE@@assets/'+theme+'/'+file.name,uri)
        return (shell.replace('@@BASE@@', self.base).replace('@@ENDS@@', str(ends))
                .replace('@@RECORD@@', encode(record)))

    def handle(self, en, headers):
        method = en['REQUEST_METHOD']
        route = en.get('PATH_INFO','').lstrip('/')
        check(method in ('GET','POST','HEAD'), 'METHOD',405)
        check(en.get('HTTP_X_KALLAH_ENV','dev').lower()=='dev','ENVIRONMENT',409)
        if route=='health':
            return 'json', {'service':'vCard','environment':'DEV','status':'running'}
        # Old DEV QR addresses still resolve, but the studio has just one browser origin.
        front=self.db.cfg.get('front')
        if front and not hmac.compare_digest(en.get('HTTP_X_VCARD_FRONT',''),front):
            check(method in ('GET','HEAD') and re.fullmatch('[a-zA-Z0-9_/-]{0,140}',route),'ORIGIN',403)
            headers.append(('Location',URL+route))
            return 'redirect',b''
        cookies = SimpleCookie()
        cookies.load(en.get('HTTP_COOKIE',''))
        raw = cookies[self.cookie].value if self.cookie in cookies else ''
        sid = self.db.mac('session',raw)
        ip = en.get('HTTP_X_VCARD_IP') if front else en.get('REMOTE_ADDR','-')
        check(ip and len(ip)<64,'ORIGIN',403)

        def cookie(value, ends=0):
            headers.append(('Set-Cookie', f'{self.cookie}={value}; Path={self.base}; HttpOnly; SameSite=Lax; '
                            + ('Secure; ' if self.secure else '') + ('Max-Age='+str(max(0,ends-self.db.now())) if value else 'Max-Age=0')))

        if method=='POST':
            origin = self.db.cfg['url'].removesuffix(self.base)
            check(en.get('HTTP_X_VCARD')=='1' and en.get('HTTP_ORIGIN',origin)==origin
                  and en.get('CONTENT_TYPE','').split(';')[0]=='application/json', 'ORIGIN',403)
            length = en.get('CONTENT_LENGTH','0') or '0'
            check(length.isdigit() and 0<int(length)<=900000,'SIZE',413)
            try:
                body=json.loads(en['wsgi.input'].read(int(length)))
            except (ValueError,RecursionError):
                raise Denied('INVALID_INPUT') from None
            check(isinstance(body,dict))
            if route=='unlock':
                self.db.throttle('gate:'+ip, 20)
                cfg=self.db.cfg
                key=body.get('key')
                check(isinstance(key,str) and re.fullmatch('[0-9]{6}',key), 'ACCESS',403)
                digest=hashlib.pbkdf2_hmac('sha256',key.encode(),bytes.fromhex(cfg['salt']),260000).hex()
                check(hmac.compare_digest(digest,cfg['gate']), 'ACCESS',403)
                value, ends=self.db.open_session()
                cookie(value,ends)
                return 'json',{'ends':ends}
            result=self.db.action(sid,route,body,ip)
            if '_cookie' in result:
                cookie(result.pop('_cookie'),result['expires'])
            if route=='logout':
                cookie('')
            return 'json',result

        if not en.get('PATH_INFO'):
            headers.append(('Location',self.base))
            return 'redirect',b''
        if route.startswith('meta/'):
            from .metadata import metadata
            with self.db.transaction() as q:
                self.db.session(q,sid)
            return metadata(self,sid,route,headers)
        with self.db.transaction() as q:
            try:
                session=self.db.session(q,sid)
            except Denied:
                if (('/' in route and not re.fullmatch('sample/t[0-9]{3}',route)) or '.' in route):
                    raise
                return 'html',self.page('gate.html')
            ends=session['expires']
            if route.startswith('sample/'):
                theme=route[7:]
                check(theme in THEMES,'NOT_FOUND',404)
                sample=json.loads((self.assets/(theme+'.json')).read_text())
                sample['outbound']['card_url']=self.db.cfg['url']+route
                return 'html',self.render(sample,ends)
            if route.startswith('try/'):
                from .starter import starter, retheme
                from .model import render_record
                parts=route.split('/')
                check(len(parts)==3 and parts[2] in THEMES,'NOT_FOUND',404)
                row=self.db.owned(q,session,parts[1])
                data=retheme(self.db.current(row),starter(self.assets,parts[2],row['plan']))
                doc=render_record(row['code'],row['plan'],data,self.db.address(row))
                return 'html',self.render(doc,ends)
            if route.startswith('draft/'):
                row=self.db.owned(q,session,route[6:])
                address=self.db.address(row)
                from .model import render_record
                doc=render_record(row['code'],row['plan'],self.db.current(row),address)
                return 'html',self.render(doc,ends)

            check(not route or re.fullmatch('[a-zA-Z0-9-]{3,40}',route),'NOT_FOUND',404)
            if route:
                try:
                    public=self.db.scan(q,session,route)
                except Denied:
                    public={'screen':'unknown'}
                if public['screen']=='public':
                    row=self.db.read(q,route)
                    from .model import render_record
                    doc=render_record(row['code'],row['plan'],json.loads(row['snapshot']),self.db.address(row))
                    return 'html',self.render(doc,ends)
                return 'html',self.page('index.html',ends,**public)
            return 'html',self.page('index.html',ends,screen='home')

    def __call__(self,en,start):
        headers=[('Cache-Control','private, no-store'),('Referrer-Policy','strict-origin-when-cross-origin'),
                 ('X-Content-Type-Options','nosniff'),('X-Frame-Options','SAMEORIGIN'),
                 ('X-Robots-Tag','noindex, nofollow'),
                 ('Content-Security-Policy',"frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'")]
        try:
            kind,body=self.handle(en,headers)
            status=302 if kind=='redirect' else 200
            if status==302:
                kind='html'
        except Denied as exc:
            kind,body,status='json',{'error':exc.code},exc.status
        except Exception as exc:
            # No exception text here. DB parameters and Admin credentials must stay private.
            print('VCard DEV:',type(exc).__name__,file=en.get('wsgi.errors'))
            kind,body,status='json',{'error':'UNAVAILABLE'},503
        if isinstance(body,dict):
            body=dump(body)
        if isinstance(body,str):
            body=body.encode()
        headers.extend([('Content-Type',TYPES[kind]),('Content-Length',str(len(body)))])
        start(f'{status} {HTTPStatus(status).phrase}',headers)
        return [] if en['REQUEST_METHOD']=='HEAD' else [body]


@lru_cache(1)
def hosted_app(parent):
    cfg=settings()
    site=Site(Store(lambda:mysql_connect(cfg),cfg,issuer),HOME/'assets')
    def respond(en,start):
        if os.environ.get('KALLAH_DEPLOY_ENV')!='dev' or os.environ.get('R2_BUCKET')!='kallah-dev':
            start('404 Not Found',[('Cache-Control','no-store')])
            return [b'']
        with parent.request_context(en):
            return site(en,start)
    return respond

