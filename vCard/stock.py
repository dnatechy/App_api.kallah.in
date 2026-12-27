"""Private operator CLI. Never serve this module, activation exports or print keys via HTTP."""
import argparse
import csv
import os
import re
from pathlib import Path
from . import HOME, settings, mysql_connect
from .model import check, token, display, code_of, PRICES
from .store import Store


def reserve(db, batch, plan, years, count, path, codes=None):
    check(re.fullmatch('[A-Za-z0-9_-]{1,40}',batch) and plan in PRICES and years in (1,3)
          and 1<=count<=1000 and (codes is None or len(codes)==count))
    # An exclusive file and one DB transaction. Re-running cannot overwrite an existing batch.
    f=os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w',newline='')
    try:
        with f, db.transaction() as q:
            check(not q.one('SELECT code FROM vc_cards WHERE batch=?',batch,lock=True),'BATCH_EXISTS')
            out=csv.writer(f)
            out.writerow(['batch','plan','years','visiting_id','dev_scan_url','private_activation_key'])
            for i in range(count):
                code=code_of(codes[i]) if codes else token(6)
                if not codes:
                    while q.one('SELECT code FROM vc_cards WHERE code=?',code):
                        code=token(6)
                check(code,'INVALID_ID')
                key=token(16)
                q.execute("""INSERT INTO vc_cards(code,channel,plan,years,batch,key_mac,state,created)
                             VALUES(?,'stand',?,?,?,?,'stock',?)""",code,plan,years,batch,
                          db.mac('stand:'+code,key),db.now())
                out.writerow([batch,plan,years,display(code),db.cfg['url']+display(code),
                              '-'.join(key[n:n+4] for n in range(0,16,4))])
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        Path(path).unlink(missing_ok=True)
        raise


def sell(db, raw, reference):
    check(re.fullmatch('[a-zA-Z0-9_./:-]{3,90}',reference),'ORDER_REFERENCE')
    with db.transaction() as q:
        check(q.execute("""UPDATE vc_cards SET state='sold',sale_ref=?
                        WHERE code=? AND channel='stand' AND state='stock' AND owner_id IS NULL""",
                        reference, code_of(raw))==1,'NOT_IN_STOCK')


def main():
    p=argparse.ArgumentParser()
    sub=p.add_subparsers(dest='action',required=True)
    batch=sub.add_parser('reserve')
    batch.add_argument('batch')
    batch.add_argument('plan',choices=PRICES)
    batch.add_argument('years',type=int,choices=(1,3))
    batch.add_argument('count',type=int)
    for action in ('sell','void'):
        task=sub.add_parser(action)
        task.add_argument('code')
        if action=='sell':
            task.add_argument('order_line')
    sub.add_parser('report')
    args=p.parse_args()
    cfg=settings()
    db=Store(lambda:mysql_connect(cfg),cfg,None)
    if args.action=='reserve':
        reserve(db,args.batch,args.plan,args.years,args.count,HOME/(args.batch+'.csv'))
    elif args.action=='sell':
        sell(db,args.code,args.order_line)
    elif args.action=='void':
        with db.transaction() as q:
            check(q.execute("UPDATE vc_cards SET state='void' WHERE code=? AND state IN ('stock','sold')",
                            code_of(args.code))==1,'NOT_VOIDABLE')
    else:
        with db.transaction() as q:
            for r in q.all('SELECT batch,channel,plan,years,state,COUNT(*) AS total FROM vc_cards GROUP BY batch,channel,plan,years,state'):
                print(r)


if __name__=='__main__':
    main()

