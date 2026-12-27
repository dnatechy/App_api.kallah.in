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
     (location.pathname.includes('/try/')?'try'+source.template_id+'/':location.pathname.includes('/draft/')?'draft/':'card/')+source.card_id;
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
        s=s.replace('!source?.common?.name||','!source?.common||')
        s=s.replace('document.title=[common.name,role.title]', 'document.title=common.meta_title||[common.name,role.title]')
        s=s.replace('const banner=web(common.banner_url),portrait=web(common.profile_url),brand=web(common.logo_url);',"""
  const picture=v=>v?.startsWith('data:image/webp;base64,')?v:web(v);
  const banner=picture(common.banner_url),portrait=picture(common.profile_url),brand=picture(common.logo_url);""")
        s=s.replace("banner||(sample?art.banner:'')","banner||((sample||common.starter_banner)?art.banner:'')")
        s=s.replace('!banner&&!portrait&&sample?art.emblem','!portrait&&(sample||common.starter_logo)?art.emblem')
        s=s.replace('if(sample&&art.mark','if((sample||common.starter_logo)&&art.mark')
        s=s.replace("lang==='en'&&sample&&art.split","lang==='en'&&(sample||common.starter_banner)&&art.split")
        s=s.replace('link.append(icon(glyph));nav.append(link);','link.dataset.platform=key;link.append(icon(glyph));nav.append(link);')
        s=s.replace("const pendingClips=new Map()", """for(const item of source.items){
  if(['instagram','linkedin','facebook'].includes(platform(item))&&!sourceFor(item))
    media[item.id]={post:item.url,mode:'pending'};
}
const pendingClips=new Map()""")
        s=s.replace("platform(item)!=='instagram'||(retry", "platform(item)==='youtube'||(retry")
        s=s.replace("platform(tile.entry)==='instagram'||readyClip(tile.entry)", "platform(tile.entry)!=='youtube'")
        s=s.replace("retry?3000:4600","retry?6000:11000").replace("src:state?.src","src:x.src||state?.src")
        s=s.replace('function pauseGrid(){',"""function pauseGrid(){
  root.querySelectorAll('.moving-yt,.moving-title').forEach(node=>node.remove());""")
        s=s.replace('return {syncItems,sync,halt,dispose,start,retry()', 'return {eligible,syncItems,sync,halt,dispose,start,retry()')
        s=s.replace('  wall?.sync();',"""
  // Keep a single YouTube player. Transfer playback when the lead leaves the viewport.
  let next=null;
  if(wall&&!wall.eligible()){
    for(const tile of root.querySelectorAll('.tile:not(.featured)')){
      if(!tile.entry||platform(tile.entry)!=='youtube')continue;
      const r=tile.getBoundingClientRect();
      if(r.width>=200&&r.height>=246&&Math.min(innerHeight,r.bottom-46)-Math.max(0,r.top)>(r.height-46)*.5){
        next=tile;break;
      }
    }
  }
  const playingYT=root.querySelector('.moving-yt');
  if(playingYT&&playingYT.parentNode!==next){playingYT.nextElementSibling?.remove();playingYT.remove()}
  wall?.sync();
  if(next&&!next.querySelector('.moving-yt')){
    const iframe=embed(next.entry,true);
    iframe.classList.add('moving-yt');
    const details=button(productName(next.entry),'moving-title',()=>openTile(next.entry));
    next.append(iframe,details);
  }""")
        s=s.replace('function clearGrid(){',"""function clearGrid(){
  root.querySelectorAll('.moving-yt,.moving-title').forEach(node=>node.remove());""")
        s=s.replace('</style>\n<script>const kEnd',"""#card iframe.moving-yt{position:absolute;inset:0;z-index:3;height:calc(100% - 46px);width:100%;border:0}
#card .moving-title{position:absolute;bottom:0;left:0;height:46px;z-index:3;text-align:left;white-space:nowrap;text-overflow:ellipsis;overflow:hidden;width:100%;background:var(--green);color:var(--cream);padding-inline:10px}
#card .tile:has(.moving-yt)>.quick-add{bottom:5px;right:5px;z-index:4;height:36px}
#card .tile:has(.quick-add)>.moving-title{padding-right:54px}
</style>
<script>const kEnd""")
        s=s.replace("source.card_id?.startsWith('preview_')?enabled:ready", "(source.card_id?.startsWith('preview_')||location.pathname.includes('/draft/')||location.pathname.includes('/try/'))?enabled:ready")
        # Keep enough room for YouTube's minimum player and separate post controls on phones.
        s=s.replace("    scheduleLoops();\n  }\n  function syncItems(){","""    if(lead&&w<610&&n>=5){
      const second=list.findIndex((tile,i)=>i>=4&&platform(tile.entry)==='youtube');
      if(second!==-1){
        for(const tile of list)tile.style.removeProperty('grid-column');
        const before=(2*bigH+second-1)%cols;
        if(before)list[second-1].style.gridColumn='span '+(1+cols-before);
        const tile=list[second];
        tile.style.gridColumn='1 / -1';
        tile.style.gridRow='span '+Math.ceil(248/h);
        const tail=(n-second-1)%cols;
        if(tail)list[n-1].style.gridColumn='span '+(1+cols-tail);
      }
    }
    scheduleLoops();
  }
  function syncItems(){""")
        s=s.replace("const moving=!stopLoops&&(state==='playing'||","const moving=!stopLoops&&(state==='playing'||root.querySelector('.moving-yt')||")
        s=s.replace("  root.replaceChildren(header(),main,footer());", """  root.replaceChildren(header(),main,footer());
  if(parent!==window&&location.pathname.includes('/draft/'))parent.postMessage('vcard:ready',location.origin);""")
        assert 'const requestPlan=null' in s and '@@RECORD@@' in s and 'metaPath(' in s
        (out/(t+'.html')).write_text(s)


if __name__=='__main__':
    pack(*(Path(x) for x in sys.argv[1:]))

