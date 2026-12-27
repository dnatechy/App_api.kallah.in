"""Public VCard document, identifiers, checkout and the independent print workflow."""
import calendar
import base64
import binascii
import datetime as dt
import json
import re
import secrets
from urllib.parse import urlsplit

ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'
THEMES = {f't{i:03}' for i in range(1, 22)}
PRICES = {'individual': [599, 365, 949], 'business': [1199, 499, 1250]}
SOCIAL = 'instagram facebook youtube linkedin github whatsapp telegram snapchat x threads pinterest sharechat behance spotify whatsapp_channel'.split()
RESERVED = set('admin app api assets static card cards templates themes account home checkout pricing order cart pay paynow plans settings purchase register login logout setup activate otp owner share support help privacy terms preview edit editor publish dashboard auth verify public index www kallah dnatechy studio dev tst prd vcard web webhooks billing media contact robots sitemap health unlock link profile'.split())


class Denied(Exception):
    def __init__(self, code, status=422):
        self.code, self.status = code, status
        super().__init__(code)


def check(ok, code='INVALID_INPUT', status=422):
    if not ok:
        raise Denied(code, status)


def dump(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def token(size):
    return ''.join(secrets.choice(ALPHABET) for _ in range(size))


def display(code):
    return code[:3] + '-' + code[3:]


def code_of(raw):
    s = raw.upper() if isinstance(raw, str) and raw.isascii() else ''
    if re.fullmatch(f'[{ALPHABET}]{{3}}-?[{ALPHABET}]{{3}}', s):
        return s.replace('-', '')
    return ''


def slug_of(raw):
    check(isinstance(raw, str) and raw.isascii(), 'SLUG')
    s = raw.strip().lower()
    check(3 <= len(s) <= 40 and re.fullmatch('[a-z][a-z0-9]*(-[a-z0-9]+)*', s)
          and s not in RESERVED and not code_of(s), 'SLUG')
    return s


def quote(plan, years, alias, tax_bps, only_alias=False):
    check(isinstance(plan, str) and plan in PRICES and type(years) is int and years in (1, 3))
    term = 0 if only_alias else PRICES[plan][1 if years == 1 else 2] * 100
    extra = 10000 if alias else 0
    tax = ((term + extra) * tax_bps + 5000) // 10000
    return dict(currency='INR', term=term, extra=extra, tax=tax, tax_bps=tax_bps,
                total=term + extra + tax, plan=plan, years=years, slug=alias, mode='DEV_ADMIN_OTP')


def anniversary(now, years):
    instant = dt.datetime.fromtimestamp(now, dt.timezone.utc)
    year = instant.year + years
    day = min(instant.day, calendar.monthrange(year, instant.month)[1])
    return int(instant.replace(year=year, day=day).timestamp())


def text(src, key, limit=120):
    raw = src.get(key, '')
    check(isinstance(raw, str) and len(raw) <= limit and not re.search(r'[\x00-\x08\x0b-\x1f]', raw), 'CHECK_FIELDS')
    return raw.strip()


def link(src, key):
    v = text(src, key, 1500)
    if v:
        try:
            u = urlsplit(v)
            check(v.startswith('https://') and u.hostname and '.' in u.hostname and u.port in (None, 443)
                  and not u.username and not u.password and not re.search(r'[\s\\<>"]', v), 'HTTPS_LINK')
        except ValueError:
            raise Denied('HTTPS_LINK') from None
    return v


def photo(src, key):
    value=src.get(key,'')
    if not value or (isinstance(value,str) and value.startswith('https://') and key!='favicon'):
        return link(src,key)
    limit={'banner_url':330000,'profile_url':155000,'logo_url':90000,'favicon':28000}[key]
    prefix='data:image/'+('png' if key=='favicon' else 'webp')+';base64,'
    check(isinstance(value,str) and len(value)<=limit and value.startswith(prefix),'PHOTO')
    try:
        raw=base64.b64decode(value[len(prefix):],validate=True)
    except (ValueError,binascii.Error):
        raise Denied('PHOTO') from None
    if key=='favicon':
        check(raw.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00@\x00\x00\x00@')
              and raw.endswith(b'IEND\xaeB\x60\x82'),'PHOTO')
    else:
        read=lambda n,l:int.from_bytes(raw[n:n+l],'little')
        check(len(raw)>30 and raw[:4]==b'RIFF' and read(4,4)+8==len(raw) and raw[8:12]==b'WEBP','PHOTO')
        if raw[12:16]==b'VP8 ':
            check(raw[23:26]==b'\x9d\x01\x2a','PHOTO')
            w,h=read(26,2)&16383,read(28,2)&16383
        elif raw[12:16]==b'VP8L':
            check(raw[20]==47,'PHOTO')
            w,h=(read(21,4)&16383)+1,((read(21,4)>>14)&16383)+1
        else:
            check(raw[12:16]==b'VP8X' and not raw[20]&2,'PHOTO')
            w,h=read(24,3)+1,read(27,3)+1
        check(0<max(w,h)<={'banner_url':1800,'profile_url':900,'logo_url':600}[key] and min(w,h)>0,'PHOTO')
    return value


def draft(src, plan):
    check(isinstance(src, dict))
    theme = text(src, 'theme')
    check(theme in THEMES, 'THEME')
    out = {'theme': theme}
    for k in 'name headline company location address phone whatsapp email about hours collection'.split():
        out[k] = text(src, k, {'about': 1500, 'address': 350, 'email': 254, 'name': 90}.get(k, 140))
    for k in 'website map_url review_url google_business_url'.split():
        out[k] = link(src, k)
    for k in ('banner_url','profile_url','logo_url','favicon'):
        out[k]=photo(src,k)
    if not out['logo_url']:
        out['favicon']=''
    for k,n in (('meta_title',100),('meta_description',300),('meta_keywords',200)):
        out[k]=text(src,k,n)
    defaults=src.get('defaults',[])
    check(isinstance(defaults,list) and len(defaults)<=600 and
          all(isinstance(x,str) and re.fullmatch('[a-z0-9_.]{1,48}',x) for x in defaults))
    out['defaults']=list(dict.fromkeys(defaults))
    for k in ('phone', 'whatsapp'):
        num = re.sub(r'[- ()]', '', out[k])
        if num:
            if re.fullmatch('[6-9][0-9]{9}', num):
                num = '+91' + num
            check(re.fullmatch(r'\+[1-9][0-9]{7,14}', num), 'PHONE')
            out[k] = num
    check(not out['email'] or re.fullmatch(r'[^@\s?&#]+@[^@\s?&#]+\.[^@\s?&#]+', out['email']), 'EMAIL')
    check(isinstance(src.get('social', {}), dict))
    out['social'] = {k: link(src['social'], k) for k in SOCIAL if src.get('social', {}).get(k)}
    for group in ('posts', 'articles'):
        rows = src.get(group, [])
        check(isinstance(rows, list) and len(rows) <= 60, 'TOO_MANY_LINKS')
        out[group] = []
        seen = set()
        for row in rows:
            check(isinstance(row, dict))
            entry = dict(title=text(row, 'title', 180), url=link(row, 'url'))
            if group == 'posts':
                num = text(row, 'number', 3)
                check(re.fullmatch('[0-9]{3}', num) and num != '000' and num not in seen, 'POST_NUMBER')
                seen.add(num)
                entry.update(category=text(row, 'category', 50), number=num,
                             details=text(row, 'details', 700) if plan == 'business' else '')
            out[group].append(entry)
    return out


def ready(data, plan):
    check(data['name'] and (data['phone'] or data['email'] or data['whatsapp']), 'CONTACT_REQUIRED')
    check(all(r['url'] for r in data['articles']), 'ARTICLE_URL')
    for item in data['posts']:
        url = item['url']
        check(item['title'] and re.match(
            r'^https://(?:(?:(?:www|m)\.)?youtube\.com/(?:watch\?(?:[^#]*&)?v=|shorts/|live/)|youtu\.be/)[\w-]{11}(?:[?&#/]|$)'
            r'|^https://(?:www\.)?instagram\.com/(?:p|reel|tv)/[\w-]+'
            r'|^https://(?:www\.)?linkedin\.com/(?:posts/[^?#]*activity-|feed/update/urn:li:activity:)\d+'
            r'|^https://(?:(?:www|m)\.)?facebook\.com/(?:[^/]+/(?:posts|videos|photos)/|reel/|watch/\?v=|(?:permalink|story)\.php\?).+', url), 'POST_URL')
    if plan == 'business' and data['posts']:
        check(data['whatsapp'] or data['email'], 'QUOTE_DESTINATION')


def render_record(code, plan, data, address):
    """Project allowlisted public fields only. No owner, OTP, price or stock secrets."""
    common = {k: v for k, v in data.items() if k not in ('posts', 'articles', 'theme', 'collection', 'social', 'company','defaults','favicon')}
    common['starter_banner']='banner_url' in data.get('defaults',[]) and not data.get('banner_url')
    common['starter_logo']='logo_url' in data.get('defaults',[]) and not data.get('logo_url')
    common['languages'] = ['English', 'Tamil']
    common['social_links'] = [dict(id=k, platform=k, label=k.capitalize(), url=v) for k, v in data['social'].items()]
    common['hours'] = [{'time':data['hours']}] if data.get('hours') else []
    role = dict(id='main', profile_type='BUSINESS' if plan == 'business' else 'PROFESSIONAL',
                title=data['headline'], company=data['company'], field_ids=[], highlights=[],
                actions='save call whatsapp collection directions email share qr_download website review'.split(),
                collection_label={'en': data['collection'] or ('Products' if plan == 'business' else 'My work')})
    groups, items = {}, []
    for p in data['posts']:
        if not p['url']:
            continue
        key = 'p' + p['number']
        items.append(dict(id=key, title=p['title'], url=p['url'], display='auto', kind='video',
                          description=p['category'], tags=['product:' + p['number']],
                          facts=[dict(label='Details', value=p['details'])] if p['details'] else []))
        if p['category']:
            groups.setdefault(p['category'], []).append(key)
    categories = [dict(id='all', title='All', item_ids=[i['id'] for i in items])]
    categories.extend(dict(id='group'+str(i), title=k, item_ids=v) for i,(k,v) in enumerate(groups.items()))
    return dict(schema_version='2.2.0', card_id=code, template_id=data['theme'], default_locale='en',
                common=common, favicon=data.get('favicon',''), roles=[role], primary_role_id='main', answers={}, field_meta={},
                categories=categories, items=items, articles=data['articles'], translations=[], custom_sections=[],
                outbound=dict(default_plan='business' if plan == 'business' else 'showcase',
                              allow_unaddressed_preview=bool(set(data.get("defaults",[])) & {"whatsapp","email"}), card_url=address, share_platforms=SOCIAL))

