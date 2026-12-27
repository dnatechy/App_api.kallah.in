"""Loopback-only harness. The hosted module has no test login or fallback code."""
import hashlib,json,re,secrets,sqlite3,tempfile,uuid
from pathlib import Path
from wsgiref.simple_server import make_server
from .. import Site
from ..model import Denied
from ..store import Store

def fixture(schema,assets):
    temp=tempfile.TemporaryDirectory()
    file=Path(temp.name)/'db'
    def connect():
        db=sqlite3.connect(file)
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db
    c=connect()
    s=re.sub(r' ENGINE=InnoDB[^;]*;',';',Path(schema).read_text().replace('USE dnatechy_vcard_dev;',''))
    c.executescript(s)
    c.close()
    def fake(body,verify):
        if not verify:
            return dict(request_id=str(uuid.uuid4()),proof='TEST')
        if body['code']!='4821':
            raise Denied('DENIED',403)
        return True
    salt=secrets.token_hex(16)
    cfg=dict(secret=secrets.token_hex(32),salt=salt,gate=hashlib.pbkdf2_hmac('sha256',b'123456',bytes.fromhex(salt),260000).hex(),
             url='http://127.0.0.1:8923/',tax_bps=1800)
    store=Store(connect,cfg,fake,mysql=False)
    return temp,Site(store,Path(assets),secure=False)


if __name__=='__main__':
    import sys
    from ..stock import reserve,sell
    import csv
    temp,site=fixture(*sys.argv[1:])
    manifest=Path(temp.name)/'sample.csv'
    reserve(site.db,'sample','business',3,1,manifest,['8K2M7X'])
    sell(site.db,'8K2M7X','test-stand')
    Path(temp.name,'localkey').write_text(list(csv.reader(manifest.open()))[1][-1])
    print(temp.name,flush=True)
    make_server('127.0.0.1',8923,site).serve_forever()
