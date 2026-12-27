"""Bounded metadata for known post hosts only. Never proxy arbitrary article URLs."""
from functools import lru_cache
from html.parser import HTMLParser
import json
import time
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


@lru_cache(320)
def lookup(url, window):
    from requests import get
    u=urlsplit(url)
    host='www.'+u.hostname.removeprefix('www.').removeprefix('m.')
    check(host in HOSTS and u.path.startswith('/') and not u.username and not u.password,'POST_URL')
    result={'mode':'unknown','post':url}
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
    else:
        doc=site.db.record(session_id,code,view=='draft')
    entry=next((p for p in doc['items'] if p['id']==item),None)
    check(entry and kind in ('media','video','check'),'NOT_FOUND',404)
    site.db.throttle('meta:'+session_id,200)
    obj=lookup(entry['url'],int(time.time())//600)
    if kind=='media':
        check(obj.get('src'),'NO_PREVIEW',404)
        headers.append(('Location',obj['src']))
        return 'redirect',b''
    return 'json',obj

