"""Editable examples. An absent or cleared field on a saved draft stays empty."""
import json
import re
from .model import draft, SOCIAL

ART = ('banner_url','logo_url')


def paths(obj, prefix=''):
    for key, value in (obj.items() if isinstance(obj, dict) else enumerate(obj)):
        name = prefix + str(key)
        if isinstance(value, (list, dict)):
            yield from paths(value, name+'.')
        elif value and name not in ('theme','defaults','favicon'):
            yield name


def starter(assets, theme, plan):
    path = assets / (theme+'.json')
    if not path.is_file():
        return draft(dict(theme=theme), plan)
    source = json.loads(path.read_text())
    common = source['common']
    role = next(r for r in source['roles'] if r['id']==source['primary_role_id'])
    hours = [' · '.join(filter(None,(h.get('days'),h.get('time')))) for h in common.get('hours',[]) if isinstance(h,dict)]
    social = {x['platform']:x['url'] for x in common.get('social_links',[]) if x['platform'] in SOCIAL}
    groups = source['categories']
    posts = []
    items = {x['id']:x for x in source['items']}
    order = list(dict.fromkeys(groups[0]['item_ids']+list(items)))
    used = set()
    for i,key in enumerate(order,1):
        item = items.get(key)
        if not item or not item.get('url'):
            continue
        category = next((g['title'] for g in groups[1:] if key in g['item_ids']), '')
        number = next((v[-3:] for v in item.get('tags',[]) if re.fullmatch('product:[0-9]{3}',v)),f'{i:03}')
        if number in used:
            number = next(f'{j:03}' for j in range(1,1000) if f'{j:03}' not in used)
        used.add(number)
        details = ' · '.join(str(v['value']) for v in item.get('facts',[]) if v.get('value'))
        posts.append(dict(title=item['title'],category=category,number=number,url=item['url'],details=details[:700]))
    data = draft(dict(common,theme=theme, company=role.get('company',''), hours=' / '.join(hours)[:140],
                      collection=role['collection_label']['en'],social=social,posts=posts,
                      articles=source.get('articles',[])),plan)
    data['defaults'] = list(paths(data)) + list(ART) + ['social.new']
    return data


def retheme(old, new):
    # Replace untouched examples only. Edited or shortened lists keep their order and IDs.
    original = set(old.get('defaults',[]))
    fresh = set(new['defaults'])
    for key,value in old.items():
        if key in ('theme','defaults'):
            continue
        if key=='social':
            for platform in SOCIAL:
                if 'social.'+platform not in original and (platform in value or 'social.new' not in original or 'social.skip.'+platform in original):
                    if platform in value:
                        new[key][platform]=value[platform]
                    else:
                        new[key].pop(platform,None)
                    fresh.discard('social.'+platform)
                    if platform not in value:
                        fresh.add('social.skip.'+platform)
        elif key in ('posts','articles'):
            if key+'.edited' in original or not value or any(k not in original for k in paths(value,key+'.')):
                new[key]=value
                fresh={k for k in fresh if not k.startswith(key+'.')}
                fresh.update(k for k in original if k.startswith(key+'.'))
        elif key not in original:
            new[key]=value
            fresh.discard(key)
    new['defaults']=sorted(fresh)
    return new
