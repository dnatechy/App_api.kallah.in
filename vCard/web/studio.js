'use strict';
const fields={
 profile:[['name','Display name','Your name or business'],['headline','What you do','Doctor · YouTuber'],['company','Company or organisation'],['location','City or locality'],['about','About you','What should a visitor know?', 'textarea']],
 contact:[['phone','Public call number'],['whatsapp','WhatsApp number'],['email','Email address'],['website','Website','https://'],['address','Address'],['hours','Business or visiting hours'],['map_url','Directions','https://'],['google_business_url','Google Business Profile','https://'],['review_url','Google review link','https://']],
 meta:[['meta_title','Page title','Browser tab and sharing title'],['meta_description','Description','A short introduction for search and sharing','textarea'],['meta_keywords','Keywords','Separate keywords with commas']],
 social:['instagram','facebook','youtube','linkedin','github','telegram','snapchat','x','threads','pinterest','sharechat','behance','spotify','whatsapp_channel','whatsapp'].map(k=>[k,({whatsapp_channel:'WhatsApp channel',whatsapp:'WhatsApp link',github:'GitHub',youtube:'YouTube',linkedin:'LinkedIn',sharechat:'ShareChat'})[k]||cap(k),'https://'])
};
const groups={meta:['Meta information','news','Optional. Leave blank to use the name, headline and introduction on your card.'],profile:['Profile','user','Start with how you want people to recognise you.'],contact:['Contact','link','Only add details you want to make public. Your sign-in number stays private.'],photo:['Photos','photo','Choose JPG, PNG or WebP files. Images are compressed on this device before saving.'],social:['Social links','social','Only the platforms you fill in will appear.'],posts:['Posts','theme','Paste individual YouTube, Instagram, Facebook or LinkedIn post links.'],articles:['Articles','news','Add a headline and a link to your press coverage or writing.']};
let work,dirty=false,version=0,delay,problem='',inProgress=null;
function dashboard(){
 themeFor='';active=null;dirty=false;
 screen('dashboard','<div class="wrap"><div class="intro"><div class="eyebrow">Your studio</div><h1>My <em>cards</em></h1><p>Save a draft anytime. Your term starts with the first publish.</p></div><div class="dash">'+
 (me.cards.map(c=>{
 const online=c.expires&&c.expires*1000>Date.now(),draft=c.revision!==c.published_revision;
 return '<article class="panel"><div class="feature">'+avatar(theme(c.data.theme))+'<div><h2>'+esc(c.data.name||'Untitled card')+'</h2><p>'+esc(label(c))+' · '+(c.channel==='stand'?'QR stand':'Online')+'</p></div><span class="tag '+(online?'live':'')+'">'+(online?draft?'Live · Draft':'Published':c.expires?'Expired':'Draft')+'</span></div>'+
 '<div><b>'+esc(c.code)+'</b>'+(c.slug?' &nbsp; /'+esc(c.slug):'')+'<p>'+(c.expires?'First published '+day(c.first_publish)+' · Ends '+day(c.expires):'Not published yet · Full term available')+'</p></div>'+
 '<div class="row">'+btn(c.revision?'Edit card':'Set up card','edit:'+c.code,'primary','edit')+btn('Themes','themes:'+c.code,'','theme')+btn('Link & QR','share:'+c.code,'','link')+'</div>'+
 (online?'<a class="btn" href="'+esc(c.address)+'" target="_blank" rel="noopener">Open published card '+icon('arrow')+'</a>':'')+'</article>'
 }).join('')||'<div class="panel"><h2>Your first card starts here.</h2>'+btn('Explore designs','browse','primary','theme')+'<p>Already bought a stand? Scan its printed QR code to get started.</p></div>')+'</div></div>')
}
function shareCard(code){
 const c=cardFor(code);
 modal('Link & QR','<small>'+esc(c.code)+' · '+(c.first_publish?'Printed QR always uses your visiting ID.':'Your card is private until you publish.')+'</small>'+qrArt(c.permanent)+
 '<p>'+esc(c.address)+'</p><div class="two">'+btn('Copy link','copy:'+code)+btn('Save QR','qr:'+code,'primary')+'</div>'+
 (!c.slug?btn('Add a custom link · ₹100 once','alias:'+code,'link'):'<small>Custom link enabled · No recurring link fee</small>')+'<small>For DEV testing only. Use production QR codes for customer stands.</small>')
}
function input([key,title,hint='',type='text'],src=work,path=key){
 const tag=type==='textarea'?'textarea':'input';
 return '<label>'+esc(title)+'<'+tag+' class="'+(isExample(path)?'example':'')+'" data-field="'+esc(path)+'" placeholder="'+esc(hint)+'" maxlength="'+({meta_title:100,meta_description:300,meta_keywords:200,name:90,about:1500,address:350,email:254,details:700,title:180,category:50,number:3}[key]||(hint==='https://'?1500:140))+'" '+(tag==='input'?'value="'+esc(src[key])+'"'+(key==='number'?' inputmode="numeric"':'')+'>':'>'+esc(src[key])+'</textarea>')+'</label>'
}
function entries(){
 const posts=section==='posts',biz=active.plan==='business';
 let html=posts?input(['collection','Section heading',biz?'Products':'My work']):'';
 return html+work[section].map((obj,i)=>{
 const field=(...a)=>input(a,obj,section+'.'+i+'.'+a[0]);
 return '<div class="entry stack"><div class="between"><strong>'+(posts?'Post':'Article')+' '+(i+1)+'</strong>'+btn('Remove','remove:'+i,'plain remove')+'</div>'+
 field('title',posts?(biz?'Product name':'Post title'):'Headline')+field('url',posts?'Post link':'Article link','https://')+
 (posts?'<div class="'+(biz?'two':'')+'">'+field('category','Category','e.g. Cakes')+(biz?field('number','Product no.','007'):'')+'</div>'+(biz?field('details','Product details','Sizes, materials or custom options','textarea'):''):'')+'</div>'
 }).join('')+btn(posts?'Add post':'Add article','add','wide','plus')
}
function editor(code,tab='profile'){
 active=cardFor(code);work=structuredClone(active.data);dirty=false;section=tab;problem='';
 screen('editor','<div class="wrap"><div class="ribbon"><div>'+btn('My cards','home','plain','back')+' <strong>'+esc(active.code)+'</strong> <span class="tag">'+cap(active.plan)+'</span></div><div class="tools"><small id="state">Saved</small>'+btn('Save','save')+btn('Preview','preview','','preview')+btn('Publish','release','primary','next')+'</div></div>'+
 '<div class="editor"><div class="side"></div><div class="panel" id="form"></div><div class="device"><small>'+icon('edit')+' Tap a detail on the card to edit it</small><iframe id="design" allow="autoplay; fullscreen" title="Current design"></iframe><div id="quickEdit" hidden></div></div></div></div>');
 showFields();refreshCard();
 $('#form').onchange=e=>{if(e.target.dataset.image)upload(e.target)};
 $('.editor').oninput=e=>{
  const k=e.target.dataset.field;if(!k)return;
  const keys=k.split('.'),last=keys.pop();let src=work;for(const n of keys)src=src[n];src[last]=e.target.value;markEdited(k);e.target.classList.remove('example');liveText(k,e.target.value);changed()
 }
}
function showFields(){
 const quick=$('#quickEdit');
 if(quick){quick.hidden=true;quick.replaceChildren()}
 $('.side').innerHTML=Object.entries(groups).filter(([k])=>k!=='meta').map(([k,[name,glyph]])=>btn(name,'tab:'+k,k===section?'on':'',glyph)).join('')+btn('Designs','themes:'+active.code,'link','theme');
 $('.side .on')?.scrollIntoView({block:'nearest',inline:'nearest'});
 $('#form').innerHTML='<div class="section-title"><h2>'+groups[section][0]+'</h2><p>'+groups[section][2]+'</p>'+(section!=='meta'&&work.defaults?.some(k=>!k.endsWith('.edited')&&!k.startsWith('social.skip.')&&k!=='social.new')?'<small class="legend">Tinted fields contain sample details</small>':'')+'</div><div class="stack">'+(section==='photo'?photos():fields[section]?fields[section].map(a=>section==='social'?input(a,work.social,'social.'+a[0]):input(a)).join(''):entries())+'<p role="alert" id="problem">'+esc(problem)+'</p></div>'
}
function changed(){
 dirty=true;version++;$('#state').textContent='Unsaved';clearTimeout(delay);
 delay=setTimeout(()=>save().catch(()=>{}),1050)
}
const isExample=path=>work.defaults?.includes(path);
function markEdited(path){
 work.defaults=(work.defaults||[]).filter(k=>k!==path);
 if(path.startsWith('social.')&&!isExample('social.skip.'+path.split('.')[1]))work.defaults.push('social.skip.'+path.split('.')[1]);
 const group=path.split('.')[0];
 if(['articles','posts'].includes(group)&&!isExample(group+'.edited'))work.defaults.push(group+'.edited')
}
function deleteEntry(index){
 work[section].splice(index,1);
 markEdited(section);
 work.defaults=work.defaults.flatMap(path=>{
  const [group,n,key]=path.split('.');
  if(group!==section||!key||Number(n)<index)return [path];
  return Number(n)===index?[]:[group+'.'+(Number(n)-1)+'.'+key]
 });
 showFields();changed()
}
const slots={banner_url:['Wide banner',1800,235000],profile_url:['Portrait',900,110000],logo_url:['Company logo',600,63000]};
function photos(){
 return Object.entries(slots).map(([path,[title]])=>{
  const def=isExample(path),src=work[path]||$('#design')?.contentDocument?.querySelector(path==='banner_url'?'.hero-frame':'.emblem')?.src;
  const image=work[path]||(def&&src?.startsWith('data:image/')?src:'');
  return '<div class="upload '+(def?'example':'')+'"><div class="between"><strong>'+title+'</strong>'+((def||image)?btn('Remove','clear:'+path,'plain remove'):'')+'</div>'+
   (image?'<img alt="'+title+'" src="'+esc(image)+'">':'')+
   '<label class="btn">'+icon('photo')+' '+(def||image?'Replace':'Choose image')+'<input type="file" aria-label="'+title+'" accept="image/jpeg,image/png,image/webp" data-image="'+path+'"></label>'+
   (path==='logo_url'?'<small>Also used for the browser tab.</small>':'')+'</div>'
 }).join('')
}
async function compress(file,path){
 if(!file||!['image/png','image/jpeg','image/webp'].includes(file.type)||file.size>20*1024*1024)throw Error('PHOTO');
 const img=await createImageBitmap(file).catch(()=>{throw Error('PHOTO')});
 try{
  const [,size,budget]=slots[path];
  if(!img.width||!img.height||img.width*img.height>65000000)throw Error('PHOTO');
  const canvas=document.createElement('canvas'),ctx=canvas.getContext('2d');
  function draw(scale,icon=false){
   const w=Math.max(1,Math.round(img.width*scale)),h=Math.max(1,Math.round(img.height*scale));
   canvas.width=icon?64:w;canvas.height=icon?64:h;
   ctx.imageSmoothingQuality='high';
   ctx.drawImage(img,Math.floor((canvas.width-w)/2),Math.floor((canvas.height-h)/2),w,h)
  }
  const max=Math.max(img.width,img.height);
  let scale=Math.min(size/max,1),url;
  for(let attempt=0;attempt<8;attempt++){
   draw(scale);
   url=canvas.toDataURL('image/webp',Math.max(.64,.88-attempt*.055));
   if(!url.startsWith('data:image/webp;'))throw Error('PHOTO');
   if(url.length*0.75<budget)break;
   scale*=.85
  }
  if(url.length*.75>=budget)throw Error('PHOTO');
  const patch={[path]:url};
  if(path==='logo_url'){draw(64/max,true);patch.favicon=canvas.toDataURL('image/png')}
  return patch
 }finally{img.close()}
}
let photoWork=null;
function upload(input){
 if(!input.files[0]||photoWork)return;
 const path=input.dataset.image,c=active;
 $('#state').textContent='Optimising…';
 photoWork=compress(input.files[0],path).then(patch=>{
  if(c!==active)return;
  Object.assign(work,patch);markEdited(path);
  showFields();changed();
  tell(slots[path][0]+' · '+Math.ceil(work[path].length*.75/1024)+' KB')
 }).catch(e=>{$('#state').textContent=dirty?'Unsaved':'Saved';fail(e)}).finally(()=>{photoWork=null})
}
const textNodes={name:'h1,.details h2',headline:'.role',company:'.identity .company',about:'.about',location:'.local',collection:'.menu-title'};
function liveText(key,value){
 const doc=$('#design')?.contentDocument;
 if(!doc||!textNodes[key])return;
 for(const el of doc.querySelectorAll(textNodes[key])){
  const svgs=[...el.children].filter(x=>x.tagName.toLowerCase()==='svg');
  el.replaceChildren(...svgs.slice(0,1),doc.createTextNode(value),...svgs.slice(1))
 }
}
function editAt(tab,path){
 section=tab;showFields();
 const field=$('#form [data-field="'+path+'"]')||$('#form [data-image="'+path+'"]')?.closest('.upload')||$('#form');
 const compact=matchMedia('(max-width:720px)').matches&&field.matches('input,textarea');
 if(compact){
  const quick=$('#quickEdit');
  quick.hidden=false;quick.innerHTML=btn('Done','done','primary');
  quick.prepend(field.closest('label'));
  $('.device').scrollIntoView({block:'start',behavior:'instant'})
 }else field.scrollIntoView({block:'center',behavior:'instant'});
 if(field.matches('input,textarea')){field.focus({preventScroll:true});field.select()}
 field.classList.add('highlighted');
 setTimeout(()=>field.classList.remove('highlighted'),1400)
}
function prepareCanvas(frame,scroll){
 const doc=frame.contentDocument;
 if(!doc?.querySelector('#card')||doc.body.dataset.editable)return;
 doc.body.dataset.editable='1';
 frame.contentWindow.scrollTo(0,scroll);
 const style=doc.createElement('style');
 const mapping={'h1':'name','.identity .role':'headline','.identity .company':'company','.local':'location','.about':'about',
 '.menu-title':'collection','.dial':'phone','.save-contact':'phone','.quick .btn:not(.jump)':'whatsapp',
 '.details h2':'name','.details .line':'address','.details a':'map_url','.portrait':'profile_url',
 '.brand-lockup':'logo_url','.identity .emblem':'logo_url','header':'banner_url'};
 const hot=Object.keys(mapping).concat(['.tile','.networks .social','.reading-link','.profile-link']).join(',');
 style.textContent=':is('+hot+'):hover:not(:has(:is('+hot+'):hover)){cursor:text;outline:2px dashed #795de2;outline-offset:-2px} .tile:hover,.networks a:hover,header:hover{cursor:pointer} .tile iframe{pointer-events:none}';
 doc.head.append(style);
 doc.addEventListener('click',e=>{
  const el=e.target.closest(hot);
  if(!el)return;
  if(el.matches('header')&&e.target.closest('.tools,.jump'))return;
  e.preventDefault();e.stopImmediatePropagation();
  if(el.matches('.social'))return editAt('social','social.'+el.dataset.platform);
  if(el.matches('.tile,.reading-link')){
   const posts=el.matches('.tile'),tab=posts?'posts':'articles';
   const i=work[tab].findIndex(x=>posts?('p'+x.number===el.entry?.id):x.url===el.getAttribute('href')||x.url===el.href);
   return editAt(tab,tab+'.'+Math.max(0,i)+'.'+(posts?'url':'title'))
  }
  if(el.matches('.profile-link'))return editAt('contact',['google_business_url','review_url','website'].find(x=>work[x]===el.href||work[x]===el.getAttribute('href'))||'website');
  let path=mapping[Object.keys(mapping).find(k=>el.matches(k))];
  if(el.matches('.details .line')&&work.hours&&el.textContent.includes(work.hours))path='hours';
  editAt(slots[path]?'photo':path==='collection'?'posts':fields.profile.some(x=>x[0]===path)?'profile':'contact',path)
 },true);
 if(section==='photo'&&!photoWork)showFields()
}
addEventListener('message',event=>{
 const frame=$('#design');
 if(!frame||event.origin!==location.origin||event.source!==frame.contentWindow||event.data!=='vcard:ready')return;
 prepareCanvas(frame,Number(frame.dataset.scroll)||0)
});
function refreshCard(){
 const frame=$('#design');if(!frame)return;
 const scroll=frame.contentWindow?.scrollY||0;
 frame.dataset.scroll=String(scroll);
 frame.onload=()=>prepareCanvas(frame,scroll);
 frame.src='draft/'+active.code+'?r='+active.revision
}


async function save(){
 if(photoWork)await photoWork;
 clearTimeout(delay);
 if(inProgress)await inProgress;
 if(!dirty)return;
 const v=version;const c=active;$('#state').textContent='Saving…';
 inProgress=api('save',{data:work,code:c.code,revision:c.revision}).then(fresh=>{
  Object.assign(c,fresh);
  if(v===version){dirty=false;$('#state').textContent='Saved';refreshCard()}
  problem='';$('#problem').textContent=''
 }).catch(e=>{
  problem=errors[e.message]||'Could not save this draft.';$('#state').textContent='Unsaved';$('#problem').textContent=problem;
  throw e
 }).finally(()=>inProgress=null);
 await inProgress;
 if(dirty)return save()
}
addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue=''}});
async function selectTheme(id){
 history.replaceState(null,'',location.pathname);
 if(!themeFor){gallery();scrollTo(0,beforeView);purchase(id);return}
 const c=cardFor(themeFor);
 const result=await api('design',{code:c.code,theme:id,revision:c.revision});
 Object.assign(c,result);closeSheet();editor(c.code)
}
function confirmRelease(){
 const c=active;
 modal('Publish your card?','<div class="feature">'+avatar(theme(c.data.theme))+'<div><h3>'+esc(c.data.name||'Untitled card')+'</h3><small>'+esc(label(c))+'</small></div></div><p>'+esc(c.address)+'</p>'+
 '<div class="summary">'+(c.first_publish?'Your updated card replaces the current version. Your expiry stays '+day(c.expires)+'.':'Your '+c.years+'-year term starts when you publish. Until then, only you can preview this draft.')+'</div><small>Your public details will be visible to DEV preview visitors.</small>'+(c.data.defaults?.some(k=>!k.endsWith('.edited')&&!k.startsWith('social.skip.')&&k!=='social.new')?'<small class="legend">Sample details remain. Check the highlighted fields before publishing.':'<small>All changes saved.')+'</small>'+btn('Publish now','publish','primary','check'))
}
async function handle(action){
 const [a,id]=action.split(':');
 if(currentScreen==='editor'&&['home','themes','preview','release','save'].includes(a))await save();
 if(a==='clear'&&slots[id]){
  if(photoWork)await photoWork;
  work[id]='';markEdited(id);if(id==='logo_url')work.favicon='';
  showFields();changed();return
 }
 if(a==='hide'||a==='showbar'){stage.classList.toggle('immersive',a==='hide');return}
 if(a==='done'){await save();showFields();$('.device').scrollIntoView({block:'start'});return}
 if(a==='return'){history.replaceState(null,'',location.pathname);leaveView();return}
 if(a==='close')return closeSheet();
 if(a==='home')return dashboard();
 if(a==='browse')return gallery();
 if(a==='login')return signIn();
 if(a==='logout'){
  if(dirty)await save();await api('logout');location.replace(base);return
 }
 if(a==='purchase'){
  if(me.pending){await api('cancel');me.pending=false}
  return purchase()
 }
 if(a==='alias')return purchase('',id);
 if(a==='check'){
  const value=$('[name=slug]').value;
  const r=await api('available',{slug:value});
  if($('[name=slug]')?.value===value){$('#status').textContent=r.slug+' is available';sheet.querySelector('[role=alert]').textContent=''}
  return
 }
 if(a==='plan'){
  checkout.plan=id;
  if(!checkout.explicitDesign)checkout.theme=id==='business'?'t001':'t007';
  offers();return
 }
 if(a==='years'){checkout.years=Number(id);offers();return}
 if(a==='setup')return keyForm();
 if(a==='kind'){
  const y=scrollY;kind=id;
  if(id!=='all'&&job!=='other'&&!catalogue.jobs.some(j=>j.type===id&&j.id===job))job='';
  gallery(themeFor);scrollTo(0,y);return
 }
 if(a==='look')return fullView(id);
 if(a==='choose')return selectTheme(id);
 if(a==='edit')return editor(id);
 if(a==='themes'){kind='all';job='';return gallery(id)}
 if(a==='share')return shareCard(id);
 if(a==='copy'){await navigator.clipboard.writeText(cardFor(id).address);closeSheet();tell('Link copied');return}
 if(a==='qr'){
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([qrArt(cardFor(id).permanent)],{type:'image/svg+xml'}));
  a.download='KALLAH-DEV-'+id+'.svg';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);return
 }
 if(a==='tab'){section=id;showFields();$('#form').scrollIntoView({block:'start'});return}
 if(a==='add'){
  const r={title:'',url:''};
  if(section==='posts'){
   let no=1;while(work.posts.some(x=>Number(x.number)===no))no++;
   Object.assign(r,{category:'',details:'',number:String(no).padStart(3,'0')})
  }
  markEdited(section);work[section].push(r);showFields();changed();const els=$('#form').querySelectorAll('.entry');els[els.length-1].querySelector('input').focus();return
 }
 if(a==='remove'){deleteEntry(Number(id));return}
 if(a==='save'){tell('Draft saved');return}
 if(a==='preview')return fullView();
 if(a==='release')return confirmRelease();
 if(a==='publish'){
  const result=await api('publish',{code:active.code,revision:active.revision});Object.assign(active,result);history.replaceState(null,'',base);closeSheet();dashboard();
  modal('Your card is live in DEV','<span class="tag live">'+esc(result.code)+'</span><p>'+esc(result.address)+'</p><small>Valid until '+day(result.expires)+'</small><a class="btn primary" target="_blank" rel="noopener" href="'+esc(result.address)+'">View published card '+icon('arrow')+'</a>'+btn('Link & QR','share:'+result.code));return
 }
}
document.addEventListener('click',async e=>{
 const el=e.target.closest('[data-go]');if(!el||el.disabled)return;
 el.disabled=true;try{await handle(el.dataset.go)}catch(err){fail(err)}finally{el.disabled=false}
});
(async()=>{
 catalogue=launch.gallery;me=await api('me');
 if(launch.screen==='mine'){history.replaceState(null,'',base);return editor(launch.code)}
 if(launch.screen!=='home')return access(launch.screen);
 if(me.logged)return dashboard();
 gallery()
})().catch(e=>{stage.innerHTML='<div class="center"><div class="access"><h2>Couldn’t open the studio.</h2><a class="btn wide" href="./">Try again</a></div></div>';fail(e)})
