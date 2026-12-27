"""Prepare the existing approved 21 designs for a private, immutable DEV asset directory."""
import json
import re
import shutil
import sys
from pathlib import Path


def pack(src, gallery, images, out):
    out.mkdir(parents=True,exist_ok=True)
    g=json.loads(re.search(r'<script[^>]+id="gallery-data"[^>]*>(.*?)</script>',(gallery/'index.html').read_text(),re.S)[1])
    g['cards'].append(dict(g['cards'][1],id='t021',n=21,name=['Kaveri Crumb Social','காவேரி க்ரம்ப்'],title=['Bakery & social shop','பேக்கரி கடை'],type='business',roles=['bakery']))
    assert len({c['id'] for c in g['cards']})==21
    from base64 import b64encode
    from io import BytesIO
    from PIL import Image
    for c in g['cards']:
        buf=BytesIO()
        with Image.open(gallery/'previews'/(c['id']+'.jpg')) as image:
            image.thumbnail((340,430))
            image.save(buf,'WEBP',quality=74)
        c['preview']='data:image/webp;base64,'+b64encode(buf.getvalue()).decode()
    (out/'gallery.json').write_text(json.dumps(g,ensure_ascii=False))
    for t in sorted(c['id'] for c in g['cards']):
        d=src/t
        s=(d/'index.html').read_text()
        r=json.loads((d/'A.json').read_text())
        assert r['template_id']==t
        shutil.copyfile(gallery/'previews'/(t+'.jpg'),out/(t+'.jpg'))
        (out/(t+'.json')).write_text(json.dumps(r,ensure_ascii=False))
        art=json.loads(re.search('const art=(.+?);',s)[1])
        for k in ['banner','emblem']:
            if art.get(k):
                a=images/t/art[k]
                (out/t).mkdir(exist_ok=True)
                shutil.copyfile(a,out/t/a.name)
        if t=='t001':
            (out/'qr.js').write_text(s[s.index('/* QRCode for JavaScript,'):s.index('// A shared link never')])
        a=s.index('<script type="application/json" id="vcard-data">')
        b=s.index('</script>',a)
        s=s[:a]+'<script type="application/json" id="vcard-data">@@RECORD@@'+s[b:]
        s=s.replace("if(/^https?:$/.test(location.protocol)&&!document.getElementById('social-data')){","if(false){")
        s=s.replace("const requestPlan=new URLSearchParams(location.search).get('plan');","const requestPlan=null;")
        s=s.replace("url.searchParams.set('plan',plan);","")
        s=s.replace('src/images/','@@BASE@@assets/'+t+'/')
        s=s.replace("tr('Browse bakes','மெனு பார்க்க')","tr('Browse','மெனு பார்க்க')")
        s=s.replace("const media=JSON.parse", """const metaPath=(type,item)=>{
  const view=source.card_id==='preview_'+source.template_id?'sample/'+source.template_id:
     (location.pathname.includes('/draft/')?'draft/':'card/')+source.card_id;
  return '@@BASE@@meta/'+type+'/'+view+'/'+encodeURIComponent(item.id);
};
const media=JSON.parse""")
        for key in ('media','video','check'):
            s=s.replace("'/post-"+key+"/'+encodeURIComponent(item.id)+'?card='+source.template_id","metaPath('"+key+"',item)")
        s=s.replace('retry?\'&retry=1\'','retry?\'?retry=1\'')
        s=s.replace('</head>',"""<style>.name,.company,.about,.role,.local,.profile-links,.visit,.reading-link{overflow-wrap:anywhere}
header.plain .wide-cover{min-height:0;padding-block:clamp(76px,10vw,120px) 30px}
header.plain .name{font-size:clamp(32px,6vw,80px)}
header.plain .byline{flex-wrap:wrap}
@media(max-width:520px){header.plain .name{font-size:clamp(30px,9vw,46px)}}</style>
<script>const kEnd=@@ENDS@@*1000;function expire(){if(Date.now()>=kEnd){document.documentElement.innerHTML='';location.reload()}}
setTimeout(expire,Math.max(1,kEnd-Date.now()+250));addEventListener('pageshow',expire)</script></head>""")
        assert 'const requestPlan=null' in s and '@@RECORD@@' in s and 'metaPath(' in s
        (out/(t+'.html')).write_text(s)


if __name__=='__main__':
    pack(*(Path(x) for x in sys.argv[1:]))

