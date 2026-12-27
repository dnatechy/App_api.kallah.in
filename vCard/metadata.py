"""Bounded metadata for known post hosts only. Never proxy arbitrary article URLs."""
from functools import lru_cache
from html.parser import HTMLParser
import json
import time
import re
import hashlib
import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit
from .model import THEMES, check

HOSTS={'www.instagram.com':('.cdninstagram.com','.fbcdn.net'),
       'www.facebook.com':('.fbcdn.net',),'www.linkedin.com':('.licdn.com',)}


class Meta(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags={}

    def handle_starttag(self, tag, attrs):
        if tag=='meta':
            a=dict(attrs)
            self.tags.setdefault(a.get('property'),a.get('content',''))


def public_reel(post):
    """Use only a playable source supplied by this exact public embed."""
    from requests import get
    m=re.fullmatch(r'/(reel|p|tv)/([a-zA-Z0-9_-]{3,64})/?',urlsplit(post).path)
    if not m:
        return {}
    url='https://www.instagram.com/'+m[1]+'/'+m[2]+'/embed/'
    try:
        with get(url,timeout=(1.5,3),allow_redirects=False,stream=True,
                 headers={'User-Agent':'KallahVCard/1.0 (+https://vcard.kallah.in/)'}) as response:
            if response.status_code!=200 or 'text/html' not in response.headers.get('Content-Type',''):
                return {}
            chunks=[]
            start=time.monotonic()
            for i,part in enumerate(response.iter_content(32768)):
                if i>150 or time.monotonic()-start>4:
                    return {}
                chunks.append(part)
        page=b''.join(chunks).decode('utf8','replace')
        if m[2] not in page:
            return {}
        if 'Watch on Instagram' in page:
            return {'mode':'external'}
        for tag,escaped in [(r'\"video_url\":\"',True),('"video_url":"',False)]:
            if tag not in page:
                continue
            raw=page.split(tag,1)[1][:4400].split(r'\"' if escaped else '"',1)[0]
            if escaped:
                raw=json.loads('"'+raw+'"')
            video=json.loads('"'+raw+'"')
            if len(video)<=4096 and re.fullmatch(r'https://[a-zA-Z0-9.-]+\.cdninstagram\.com/[^?#\s\\]+\.mp4(?:\?[^\\\s"]+)?',video):
                return {'mode':'clip','video':video}
    except Exception:
        return {}
    return {}


@lru_cache(320)
def lookup(url, window):
    from requests import get
    u=urlsplit(url)
    host='www.'+u.hostname.removeprefix('www.').removeprefix('m.')
    check(host in HOSTS and u.path.startswith('/') and not u.username and not u.password,'POST_URL')
    result={'mode':'unknown','post':url}
    if host=='www.instagram.com':
        result.update(public_reel(url))
    try:
        with get('https://'+host+u.path+('?' + u.query if u.query else ''),timeout=(1.4,2),
                 allow_redirects=False,stream=True,headers={'Accept':'text/html'}) as r:
            if r.status_code!=200 or 'text/html' not in r.headers.get('content-type',''):
                return result
            parser=Meta()
            started=time.monotonic()
            for i,chunk in enumerate(r.iter_content(16384)):
                parser.feed(chunk.decode('utf8','replace'))
                if i>=24 or b'</head>' in chunk or time.monotonic()-started>2:
                    break
            for k,tag in [('src','og:image'),('video','og:video:secure_url'),('video','og:video')]:
                if k=='video' and host=='www.instagram.com':
                    continue
                link=parser.tags.get(tag,'')
                parsed=urlsplit(link)
                if (link.startswith('https://') and parsed.hostname and parsed.hostname.endswith(HOSTS[host])
                        and not parsed.username and not parsed.password and not parsed.port
                        and '\r' not in link and '\n' not in link and len(link)<4096 and link.isascii()):
                    result[k]=link
            if 'video' in result:
                result['mode']='clip'
    except Exception:
        pass
    return result


def metadata(site, session_id, route, headers):
    parts=route.split('/')
    check(len(parts)==5,'NOT_FOUND',404)
    _,kind,view,code,item=parts
    if view=='sample' and code in THEMES:
        doc=json.loads((site.assets/(code+'.json')).read_text())
    elif view.startswith('try') and view[3:] in THEMES:
        from .starter import starter, retheme
        from .model import render_record
        with site.db.transaction() as q:
            row=site.db.owned(q,site.db.session(q,session_id),code)
            data=retheme(site.db.current(row),starter(site.assets,view[3:],row['plan']))
            doc=render_record(row['code'],row['plan'],data,site.db.address(row))
    else:
        doc=site.db.record(session_id,code,view=='draft')
    entry=next((p for p in doc['items'] if p['id']==item),None)
    check(entry and kind in ('media','video','check'),'NOT_FOUND',404)
    site.db.throttle('meta:'+session_id,500)
    url=entry['url']
    check(isinstance(url,str) and url.startswith('https://') and urlsplit(url).hostname,'POST_URL')
    # DEV may run a fresh Python interpreter per request. Cache only metadata, never video bytes.
    now=int(time.time())
    cache=site.assets.parent/'post-cache' if site.secure else None
    obj=None
    if cache:
        cache.mkdir(mode=0o700,exist_ok=True)
        path=cache/hashlib.sha256(url.encode()).hexdigest()
        try:
            saved=json.loads(path.read_text())
            ttl=1200 if saved.get('mode')=='clip' else 90
            if saved.get('post')==url and path.stat().st_mtime>now-ttl:
                obj=saved
        except (OSError,ValueError):
            pass
    if obj is None:
        obj=lookup(url,now//90)
        if cache:
            tmp=path.with_suffix('.'+secrets.token_hex(8))
            tmp.write_text(json.dumps(obj))
            os.replace(tmp,path)
    if kind=='media':
        check(obj.get('src'),'NO_PREVIEW',404)
        headers.append(('Location',obj['src']))
        return 'redirect',b''
    return 'json',obj

