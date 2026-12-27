'use strict';
const fields={
 profile:[['name','Display name','Your name or business'],['headline','What you do','Doctor · YouTuber'],['company','Company or organisation'],['location','City or locality'],['about','About you','What should a visitor know?', 'textarea']],
 contact:[['phone','Public call number'],['whatsapp','WhatsApp number'],['email','Email address'],['website','Website','https://'],['address','Address'],['hours','Business or visiting hours'],['map_url','Directions','https://'],['google_business_url','Google Business Profile','https://'],['review_url','Google review link','https://']],
 photo:[['banner_url','Wide banner','https://'],['profile_url','Portrait','https://'],['logo_url','Logo','https://']],
 social:['instagram','facebook','youtube','linkedin','github','telegram','snapchat','x','threads','pinterest','sharechat','behance','spotify'].map(k=>[k,({github:'GitHub',youtube:'YouTube',linkedin:'LinkedIn',sharechat:'ShareChat'})[k]||cap(k),'https://'])
};
const groups={profile:['Profile','user','Start with how you want people to recognise you.'],contact:['Contact','link','Only add details you want to make public. Your sign-in number stays private.'],photo:['Photos','photo','Use publicly accessible HTTPS image links. A wide landscape photo works best for the banner.'],social:['Social links','social','Only the platforms you fill in will appear.'],posts:['Posts','theme','Paste individual YouTube, Instagram, Facebook or LinkedIn post links.'],articles:['Articles','news','Add a headline and a link to your press coverage or writing.']};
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
 return '<label>'+esc(title)+'<'+tag+' data-field="'+esc(path)+'" placeholder="'+esc(hint)+'" maxlength="'+({name:90,about:1500,address:350,email:254,details:700,title:180,category:50,number:3}[key]||(hint==='https://'?1500:140))+'" '+(tag==='input'?'value="'+esc(src[key])+'"'+(key==='number'?' inputmode="numeric"':'')+'>':'>'+esc(src[key])+'</textarea>')+'</label>'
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
 '<div class="editor"><div class="side"></div><div class="panel" id="form"></div><div class="device"><iframe allow="autoplay" title="Current design"></iframe></div></div></div>');
 showFields();refreshCard();
 $('#form').oninput=e=>{
  const k=e.target.dataset.field;if(!k)return;
  const keys=k.split('.'),last=keys.pop();let src=work;for(const n of keys)src=src[n];src[last]=e.target.value;changed()
 }
}
function showFields(){
 $('.side').innerHTML=Object.entries(groups).map(([k,[name,glyph]])=>btn(name,'tab:'+k,k===section?'on':'',glyph)).join('')+btn('Designs','themes:'+active.code,'link','theme');
 $('.side .on').scrollIntoView({block:'nearest',inline:'nearest'});
 $('#form').innerHTML='<div class="section-title"><h2>'+groups[section][0]+'</h2><p>'+groups[section][2]+'</p></div><div class="stack">'+(fields[section]?fields[section].map(a=>section==='social'?input(a,work.social,'social.'+a[0]):input(a)).join(''):entries())+'<p role="alert" id="problem">'+esc(problem)+'</p></div>'
}
function changed(){
 dirty=true;version++;$('#state').textContent='Unsaved';clearTimeout(delay);
 delay=setTimeout(()=>save().catch(()=>{}),1050)
}
function refreshCard(){if(matchMedia('(min-width:721px)').matches&&$('.device iframe'))$('.device iframe').src='draft/'+active.code+'?r='+active.revision}
async function save(){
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
 if(!themeFor){closeSheet();purchase(id);return}
 const c=cardFor(themeFor),data={...c.data,theme:id};
 const result=await api('save',{code:c.code,data,revision:c.revision});
 Object.assign(c,result);closeSheet();editor(c.code)
}
function confirmRelease(){
 const c=active;
 modal('Publish your card?','<div class="feature">'+avatar(theme(c.data.theme))+'<div><h3>'+esc(c.data.name||'Untitled card')+'</h3><small>'+esc(label(c))+'</small></div></div><p>'+esc(c.address)+'</p>'+
 '<div class="summary">'+(c.first_publish?'Your updated card replaces the current version. Your expiry stays '+day(c.expires)+'.':'Your '+c.years+'-year term starts when you publish. Until then, only you can preview this draft.')+'</div><small>Your public details will be visible to DEV preview visitors.</small>'+btn('Publish now','publish','primary','check'))
}
async function handle(action){
 const [a,id]=action.split(':');
 if(currentScreen==='editor'&&['home','themes','preview','release','save'].includes(a))await save();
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
 if(a==='plan'){checkout.plan=id;offers();return}
 if(a==='years'){checkout.years=Number(id);offers();return}
 if(a==='setup')return keyForm();
 if(a==='kind'){
  kind=id;document.querySelectorAll('.filter button').forEach(b=>b.classList.toggle('on',b.dataset.go===action));tiles();return
 }
 if(a==='look'){
  const c=theme(id);
  return viewer(c.name[0],'sample/'+id,btn('Back','close','plain','back')+btn(themeFor?'Use this design':'Choose & continue','choose:'+id,'primary','next'))
 }
 if(a==='narrow'||a==='wide'){
  sheet.classList.toggle('compact',a==='narrow');sheet.querySelectorAll('.switch button').forEach(b=>b.classList.toggle('on',b.dataset.go===a));return
 }
 if(a==='choose')return selectTheme(id);
 if(a==='edit')return editor(id);
 if(a==='themes'){kind='all';job='';return gallery(id)}
 if(a==='share')return shareCard(id);
 if(a==='copy'){await navigator.clipboard.writeText(cardFor(id).address);closeSheet();tell('Link copied');return}
 if(a==='qr'){
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([qrArt(cardFor(id).permanent)],{type:'image/svg+xml'}));
  a.download='KALLAH-DEV-'+id+'.svg';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);return
 }
 if(a==='tab'){section=id;showFields();window.scrollTo(0,0);return}
 if(a==='add'){
  const r={title:'',url:''};
  if(section==='posts'){
   let no=1;while(work.posts.some(x=>Number(x.number)===no))no++;
   Object.assign(r,{category:'',details:'',number:String(no).padStart(3,'0')})
  }
  work[section].push(r);showFields();changed();const els=$('#form').querySelectorAll('.entry');els[els.length-1].querySelector('input').focus();return
 }
 if(a==='remove'){work[section].splice(Number(id),1);showFields();changed();return}
 if(a==='save'){tell('Draft saved');return}
 if(a==='preview')return viewer('Private preview','draft/'+active.code,btn('Edit','close','plain','back')+btn('Publish','release','primary','next'));
 if(a==='release')return confirmRelease();
 if(a==='publish'){
  const result=await api('publish',{code:active.code,revision:active.revision});Object.assign(active,result);closeSheet();dashboard();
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
