import csv
import json
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from .support import fixture
from ..model import Denied, anniversary, code_of, display, token, slug_of, quote, draft
from ..stock import reserve, sell


class VCardTests(unittest.TestCase):
    def setUp(self):
        import os
        self.tmp,self.site=fixture(os.environ['VCARD_SCHEMA'],'.')
        self.addCleanup(self.tmp.cleanup)
        self.db=self.site.db
        self.now=1771190400
        self.db.clock=lambda:self.now
        self.sid=self.new()
        out=Path(self.tmp.name)/'items.csv'
        reserve(self.db,'batch','business',3,2,out,['8K2-M7X','9KG-2XU'])
        with out.open() as f:
            self.items=list(csv.DictReader(f))
        self.key=self.items[0]['private_activation_key']
        self.code=self.items[0]['visiting_id']

    def new(self):
        return self.db.mac('session',self.db.open_session()[0])

    def call(self,action,sid=None,**data):
        return self.db.action(sid or self.sid,action,data,'test')

    def auth(self,mode='login',mobile='9876543210',**data):
        self.call('begin',purpose=mode,mobile=mobile,**data)
        r=self.call('verify',otp='4821')
        self.sid=self.db.mac('session',r['_cookie'])
        return r['code']

    def buy(self,**args):
        return self.auth('purchase',plan='individual',theme='t001',years=1,**args)

    def test_print_and_web(self):
        out=Path(self.tmp.name)/'more.csv'
        reserve(self.db,'more','individual',1,100,out)
        with out.open() as f:
            items=list(csv.DictReader(f))
        self.assertEqual(len(set(x['visiting_id'] for x in items)),100)
        self.assertTrue(all(x['private_activation_key'] not in x['dev_scan_url'] for x in items))
        self.assertNotIn(display(self.buy()),[i['visiting_id'] for i in items+self.items])

    def test_claim(self):
        self.assertEqual(self.call('scan',code='8k2m7x')['screen'],'setup')
        with self.assertRaises(Denied):
            self.call('key',code=self.code,key=self.key)
        sell(self.db,self.code,'flipkart-1')
        with self.assertRaises(Denied):
            self.call('key',code=self.code,key=self.items[1]['private_activation_key'])
        self.call('key',code=self.code,key=self.key)
        with self.assertRaisesRegex(Denied,'PREPAID'):
            self.buy()
        c=self.auth('claim',plan='individual',years=1)
        self.assertEqual(c,'8K2M7X')
        row=self.call('me')['cards'][0]
        self.assertEqual((row['plan'],row['years'],row['first_publish']),('business',3,None))
        with self.db.transaction() as q:
            self.assertIsNone(q.one('SELECT * FROM vc_orders'))
            self.assertIsNone(q.one('SELECT key_mac FROM vc_cards WHERE code=?',c)['key_mac'])
        with self.assertRaises(Denied):
            self.call('key',code=self.code,key=self.key)

    def test_race(self):
        sell(self.db,self.code,'market-1')
        ids=[self.sid,self.new()]
        for i,s in enumerate(ids):
            self.call('key',s,code=self.code,key=self.key)
            self.call('begin',s,purpose='claim',mobile='912345678'+str(i))
        def attempt(s):
            try:return self.call('verify',s,otp='4821')['code']
            except Denied:return 'rejected'
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(attempt,ids)),['8K2M7X','rejected'])

    def test_otp_binding(self):
        args=dict(purpose='purchase',mobile='9876543210',theme='t007',plan='business',years=3,slug='mani-baskar')
        ticket=self.call('begin',**args)
        self.assertNotIn('proof',ticket)
        with self.assertRaises(Denied):
            self.call('verify',otp='1111')
        with self.assertRaises(Denied):
            self.call('verify',self.new(),otp='4821')
        self.assertFalse(self.call('me')['cards'])
        self.call('verify',otp='4821',plan='individual',amount=0)
        with self.assertRaises(Denied):
            self.call('verify',otp='4821')
        with self.db.transaction() as q:
            r=q.one('SELECT quote_json FROM vc_orders')
        self.assertEqual(json.loads(r['quote_json'])['total'],159300)

    def test_draft_and_term(self):
        code=self.buy(slug='mani-baskar')
        self.assertEqual(self.call('scan',sid=self.new(),code=code)['screen'],'waiting')
        self.now+=86400*7
        self.sid=self.new()
        self.auth()
        profile=dict(name='Arun',theme='t005',phone='9876543210')
        self.call('save',code=code,revision=0,data=profile)
        self.assertIsNone(self.call('me')['cards'][0]['expires'])
        with self.assertRaisesRegex(Denied,'CONFLICT'):
            self.call('save',code=code,revision=0,data=profile)
        r=self.call('publish',code=code,revision=1)
        self.assertEqual(r['first_publish'],self.now)
        self.assertEqual(r['expires'],anniversary(self.now,1))
        self.now+=30
        self.call('save',code=code,revision=1,data=dict(profile,name='Kavin',theme='t014'))
        for addr in [code,display(code).lower(),'Mani-Baskar']:
            self.assertEqual(self.db.record(self.new(),addr,False)['common']['name'],'Arun')
        self.assertEqual(self.db.record(self.sid,code,True)['common']['name'],'Kavin')
        for _ in range(2):
            self.assertEqual(self.call('publish',code=code,revision=2)['expires'],r['expires'])
        self.now=r['expires']
        self.assertEqual(self.call('scan',self.new(),code=code)['screen'],'expired')

    def test_alias(self):
        c=self.buy()
        self.auth('alias',code=c,slug='mani-baskar')
        self.assertEqual(self.call('me')['cards'][0]['permanent'],self.db.cfg['url']+display(c))
        with self.assertRaisesRegex(Denied,'TAKEN'):
            self.buy(slug='MANI-BASKAR')
        with self.assertRaisesRegex(Denied,'HAS_SLUG'):
            self.auth('alias',code=c,slug='another-one')
        for s in ('8K2-M7X','api','admin','Abc-def','my..link','test/foo','%2e','t001?a','a--b'):
            with self.assertRaises(Denied):
                slug_of(s)

    def test_closed_and_private(self):
        c=self.buy()
        with self.assertRaises(Denied):
            self.db.record(self.new(),c,True)
        self.sid=self.new()
        self.auth(mobile='9123456789')
        with self.assertRaises(Denied):
            self.call('save',code=c,revision=0,data={})
        self.now+=300
        with self.assertRaisesRegex(Denied,'LOCKED'):
            self.call('me')

    def test_content(self):
        data=dict(theme='t014',phone='9876543210',name='Test',owner='not-public',
                  posts=[dict(title='One',category='Cakes',url='https://youtu.be/3Ev17QAWWaE',
                              number='007',details='Business only')])
        self.assertEqual(draft(data,'individual')['posts'][0]['details'],'')
        self.assertNotIn('owner',draft(data,'business'))
        with self.assertRaises(Denied):
            draft(dict(data,website='javascript:alert(1)'),'business')
        with self.assertRaises(Denied):
            draft(dict(data,posts=data['posts']*2),'business')

    def test_leap(self):
        import datetime as dt
        self.assertEqual(dt.datetime.fromtimestamp(anniversary(1709164800,1),dt.timezone.utc).date().isoformat(),'2025-02-28')

