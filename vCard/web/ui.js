'use strict';
const $=q=>document.querySelector(q), stage=$('#stage'), topbar=$('#top'), sheet=$('#sheet');
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const paths={next:'M4 12h16m-6-6 6 6-6 6',arrow:'M5 19 19 5M6 5h13v13',close:'M6 6l12 12M6 18 18 6',user:'M5 21v-2a7 5 0 0 1 14 0v2M12 3a4 4 0 1 0 .01 0Z',plus:'M12 5v14M5 12h14',theme:'M3 3h7v7H3zM14 3h7v7h-7zM14 14h7v7h-7zM3 14h7v7H3z',back:'M20 12H4m6-6-6 6 6 6',edit:'m5 15 11-11 4 4-11 11-6 1zM13 7l4 4',check:'m4 12 5 5 11-11',out:'M10 4H4v16h6m-1-8h12m-5-5 5 5-5 5',preview:'M2 12Q12-3 22 12 12 27 2 12ZM12 9a3 3 0 1 0 .01 0',social:'M8 10 15 6M8 14l7 4M5 9a3 3 0 1 0 .01 0M18 2a3 3 0 1 0 .01 0M18 16a3 3 0 1 0 .01 0',news:'M4 3h16v18H4zM8 7h8M8 11h8M8 15h5',photo:'M3 4h18v16H3zM3 17l6-6 6 6 3-3 3 3M15 7a1 1 0 1 0 .01 0',link:'M9 15l6-6m-4-2 2-2a4.3 4.3 0 1 1 6 6l-2 2m-4 4-2 2a4.3 4.3 0 1 1-6-6l2-2'};
const icon=k=>'<svg aria-hidden="true" viewBox="0 0 24 24"><path d="'+paths[k]+'"/></svg>';
const btn=(label,action,css='',glyph='')=>'<button type="button" class="'+css+'" data-go="'+esc(action)+'">'+(glyph?icon(glyph):'')+esc(label)+'</button>';
const closeBtn='<button type="button" class="circle" data-go="close" aria-label="Close">'+icon('close')+'</button>';
const brand='<a href="./" class="brand" aria-label="KALLAH VCard"><b>K</b>KALLAH <i>VCard</i></a>';
const errors={PHOTO:'Choose a JPG, PNG or WebP image up to 20 MB. Try a smaller image if needed.',ACCESS:'Check your access key.',LOCKED:'Preview expired.',UNAVAILABLE:'Studio unavailable. Please try again.',KEY:'Check the stand ID and key. Only a sold, unused key can be activated.',SLUG:'Use 3–40 letters, digits or hyphens starting with a letter. System paths and visiting ID formats are reserved.',TAKEN:'That address is taken. Please choose another.',MOBILE:'Enter a 10-digit Indian mobile number.',WAIT:'Please wait before trying again. Admin codes have a cooldown.',PENDING:'Waiting for approval in the KALLAH Admin app.',DENIED:'That code was not accepted. Please check the Admin app.',OTP:'Enter your four-digit Admin code.',RESTART:'The request expired. Please start again.',PREPAID:'This stand is prepaid. Complete its setup first.',CONTACT_REQUIRED:'Add a name and one public contact method.',QUOTE_DESTINATION:'Add a WhatsApp number or email for quotes.',POST_NUMBER:'Use a unique three-digit product number from 001 to 999.',POST_URL:'Add a title and a valid public Instagram, YouTube, Facebook or LinkedIn post URL.',ARTICLE_URL:'Enter an article link or remove the empty entry.',PHONE:'Check the public phone and WhatsApp numbers. Use 10 digits or +country code.',EMAIL:'Check the email address.',HTTPS_LINK:'Use complete https:// links.',CONFLICT:'A newer draft exists. Reload to avoid replacing it.',USE_OWNER_PHONE:'Your session needs to be refreshed. Please sign in again.',ADMIN_UNAVAILABLE:'The DEV Admin approval service is unavailable.',EXPIRED:'The term has expired. This page is offline.',CHECK_FIELDS:'Check the length and format of your entries.',SIZE:'This draft is too large. Shorten the descriptions.',TOO_MANY_LINKS:'Keep up to 60 posts and 60 articles.'};
let me,catalogue,active,section='profile',kind='all',job='',themeFor='',currentScreen='',notifyTimer,checkout={},saving=false;
const cardFor=code=>me.cards.find(x=>x.code.replace('-','')===code.replace('-',''));
const theme=id=>catalogue.cards.find(c=>c.id===id);
const money=n=>'₹'+(n/100).toLocaleString('en-IN',{minimumFractionDigits:n%100?2:0,maximumFractionDigits:2});
const cap=x=>x.charAt(0).toUpperCase()+x.slice(1);
const day=x=>new Date(x*1000).toLocaleDateString('en-IN',{day:'numeric',month:'short',year:'numeric',timeZone:'Asia/Kolkata'});
const label=c=>cap(c.plan)+' · '+c.years+' year'+(c.years===1?'':'s');
function expire(){if(Date.now()>=ends*1000){document.documentElement.replaceChildren();location.reload()}}
addEventListener('pageshow',expire);setTimeout(expire,Math.max(0,ends*1000-Date.now()+300));
function tell(msg){
 if(sheet.open){const a=sheet.querySelector('[role=alert]');if(a){a.textContent=msg;a.scrollIntoView({block:'nearest'});return}}
 const box=$('#notice');box.textContent=msg;box.hidden=false;clearTimeout(notifyTimer);notifyTimer=setTimeout(()=>box.hidden=true,4500)
}
function fail(e){tell(errors[e.message]||'Please try again. '+e.message)}
async function api(action,data={}){
 const r=await fetch(new URL(action,base),{method:'POST',headers:{'X-VCard':'1','Content-Type':'application/json'},body:JSON.stringify(data)});
 const b=await r.json().catch(()=>({error:'UNAVAILABLE'}));
 if(b.error==='LOCKED'){location.reload();throw Error('LOCKED')}
 if(!r.ok||b.error)throw Error(b.error||'UNAVAILABLE');return b
}
function header(){
 topbar.className='';
 topbar.innerHTML='<nav class="bar">'+brand+'<div class="row">'+
 (currentScreen==='editor'?btn('Meta information','tab:meta','meta-button','news'): '')+
 (me.logged?(currentScreen==='dashboard'?btn('New card','purchase','primary','plus'):btn('My cards','home','plain','user'))+'<button aria-label="Sign out" title="Sign out" class="circle" data-go="logout">'+icon('out')+'</button>':
 btn('Sign in','login','plain')+btn('Purchase','purchase','primary'))+'</div></nav>';
}
let y=0;window.addEventListener('scroll',()=>{topbar.classList.toggle('away',currentScreen==='gallery'&&scrollY>y&&scrollY>110);y=scrollY},{passive:true});
function screen(name,html){
 stage.classList.remove('immersive');document.body.dataset.screen=name;currentScreen=name;header();stage.innerHTML=html;window.scrollTo(0,0)
}
function modal(title,content,style=''){
 sheet.className=style;sheet.innerHTML='<div class="between"><h2>'+esc(title)+'</h2>'+closeBtn+'</div><div class="stack steps">'+content+'<p role="alert"></p></div>';
 if(!sheet.open)sheet.showModal();sheet.scrollTop=0
}
function closeSheet(){sheet.close();sheet.innerHTML='';sheet.className=''}
sheet.addEventListener('cancel',e=>{e.preventDefault();closeSheet()});
function qrArt(url){
 const rows=qrMatrix(url),d=rows.length+8;
 let path='';rows.forEach((row,y)=>row.forEach((b,x)=>{if(b)path+='M'+(x+4)+' '+(y+4)+'h1v1h-1z'}));
 return '<svg xmlns="http://www.w3.org/2000/svg" class="qr" viewBox="0 0 '+d+' '+d+'" width="600" height="600" aria-label="Visiting QR"><rect width="100%" height="100%" fill="white" stroke="none"/><path fill="#141225" stroke="none" d="'+path+'"/></svg>'
}
function avatar(c){return '<img alt="" src="'+c.preview+'">'}
function gallery(code=''){
 themeFor=code;const change=Boolean(code);
 const list=['all','individual','business'];
 const hero=change?'<div class="between"><h1>Choose a design</h1>'+btn('Back','edit:'+code,'','back')+'</div><p style="margin-top:12px">'+esc(label(cardFor(code)))+' · Your details and printed QR stay the same.</p>':
 '<div class="intro"><div class="eyebrow">Digital visiting cards</div><h1>One scan. <em>All of you.</em></h1><p>Pick a design for your work, your business or your next big idea.</p><div class="fan" aria-hidden="true"><i></i><i></i><i><b>K.</b><svg viewBox="0 0 24 24"><path d="M0 0h10v10H0zM14 0h10v10H14zM0 14h10v10H0zM14 14h4v4h-4zM20 14h4v10h-4zM14 20h4v4h-4z"/><path fill="white" d="M2 2h6v6H2zM16 2h6v6h-6zM2 16h6v6H2z"/></svg></i></div></div>';
 screen('gallery','<div class="wrap">'+hero+'<div class="filter"><div class="pills">'+list.map(k=>btn(cap(k),'kind:'+k,k===kind?'on':'')).join('')+'</div><select aria-label="Show profession first" id="profession"><option value="">All professions</option>'+catalogue.jobs.filter(j=>j.id!=='other'&&(kind==='all'||j.type===kind||j.type==='all')).sort((a,b)=>a.label[0].localeCompare(b.label[0])).map(j=>'<option value="'+esc(j.id)+'" '+(j.id===job?'selected':'')+'>'+esc(j.label[0])+'</option>').join('')+'<option value="other" '+(job==='other'?'selected':'')+'>Other</option></select></div><div class="labels"></div><div class="gallery"></div></div>');
 $('#profession').onchange=e=>{job=e.target.value;tiles()};tiles()
}
function tiles(){
 const j=catalogue.jobs.find(j=>j.id===job);
 const rank=c=>!j||job==='other'?999:j.rank?.includes(c.n)?j.rank.indexOf(c.n):c.roles.includes(job)?10:999;
 const priority=[1,7,21,15,5,14,4,8,11,3,16,10,12,6,18,9,13,17,20,19,2];
 const list=catalogue.cards.filter(c=>kind==='all'||c.type===kind).sort((a,b)=>rank(a)-rank(b)||priority.indexOf(a.n)-priority.indexOf(b.n));
 themeList=list.map(c=>c.id);
 $('.labels').innerHTML=list.length+' designs <small>'+(list.some(c=>rank(c)<999)?'Recommended first':'')+'</small>';
 $('.gallery').innerHTML=list.map((c,i)=>{
 const picked=themeFor&&cardFor(themeFor).data.theme===c.id;
 return '<button class="tile '+(picked?'active':'')+'" data-go="look:'+c.id+'"><img src="'+c.preview+'" '+(i>7?'loading="lazy"':'')+' alt="">'+(picked||rank(c)<999?'<span class="pick tag">'+(picked?'Selected':'Top match')+'</span>':'')+'<span class="between"><span><strong>'+esc(c.title[0])+'</strong><small>'+esc(c.name[0])+'</small></span>'+icon('arrow')+'</span></button>'}).join('')
}
let themeList=[],beforeView=0;
function fullView(id=''){
 const preview=!id, index=themeList.indexOf(id);
 if(currentScreen!=='viewer'){
  beforeView=scrollY;
  history.pushState({view:true},'',location.pathname+'#preview');
 }
 const target=i=>themeList[(index+i+themeList.length)%themeList.length];
 const route=preview?'draft/'+active.code:themeFor?'try/'+themeFor+'/'+id:'sample/'+id;
 const button=(label,cmd,svg)=>'<button type="button" data-go="'+cmd+'" class="circle" aria-label="'+label+'" title="'+label+'">'+icon(svg)+'</button>';
 const controls=preview?btn('Edit','return','plain','back')+btn('Publish','release','primary','next'):
  button('Previous','look:'+target(-1),'back')+btn('Next','look:'+target(1),'','next')+btn('Choose this','choose:'+id,'primary');
 screen('viewer','<div class="viewbar">'+button('Back','return','close')+'<strong>'+esc(preview?'Private preview':theme(id).name[0])+'</strong><div class="row">'+controls+
  btn('Hide header','hide','plain hidebar','preview')+'</div></div>'+btn('Show header','showbar','showbar','preview')+
  '<iframe title="Card preview" allow="autoplay; fullscreen; clipboard-write" src="'+esc(route)+'"></iframe>')
}
function leaveView(){
 if(currentScreen!=='viewer')return;
 const preview=!location.hash&&!!active&&!!$('#stage iframe')&&$('#stage iframe').getAttribute('src').startsWith('draft/');
 if(preview)editor(active.code);
 else gallery(themeFor);
 scrollTo(0,beforeView)
}
addEventListener('popstate',()=>{if(currentScreen==='viewer'){if(sheet.open)closeSheet();leaveView()}});
function access(mode){
 if(mode==='setup'){
  screen('setup','<div class="center"><div class="access"><div class="stamp">K</div><div class="eyebrow">KALLAH VCard · QR stand</div><h1>Set up your card</h1><p>Your visiting ID</p><div class="code">'+esc(launch.code)+'</div>'+btn('Setup','setup','primary wide','next')+'</div></div>');
  topbar.innerHTML='';return
 }
 const msg={unknown:'We couldn’t find this card.',waiting:'This card is being set up.',expired:'This card is currently offline.'};
 screen('message','<div class="center"><div class="access"><div class="stamp">K</div><h2>'+msg[mode]+'</h2>'+btn('Sign in as owner','login','wide')+'</div></div>');topbar.innerHTML=''
}
function keyForm(){
 modal('Activate your stand','<p>Enter the private key packed with stand <b>'+esc(launch.code)+'</b>.</p><form class="stack" data-form="key"><label>Activation key<input name="key" autocomplete="off" maxlength="36" required placeholder="XXXX-XXXX-XXXX-XXXX"></label><button class="primary">Check key '+icon('next')+'</button></form>')
}
function signIn(mode='login',claim=null){
 checkout={purpose:mode};
 modal(mode==='claim'?'Stand verified':'Welcome to KALLAH',(claim?'<span class="tag live">'+esc(label(claim))+' · Prepaid</span><p>Your term starts on first publish. No checkout needed.</p>':'')+
 (me.logged?'<p>Link this stand to your signed-in account. Confirm with KALLAH Admin.</p>':'<p>Register or sign in with your mobile number. Your DEV code comes through KALLAH Admin.</p>')+'<form class="stack" data-form="start">'+mobile()+'<button class="primary">'+(me.logged?'Link to my account ':'Register or sign in ')+icon('next')+'</button></form>')
}
function mobile(){return me.logged?'':'<label>Mobile number · India (+91)<input name="mobile" inputmode="numeric" autocomplete="tel-national" required pattern="[6-9][0-9]{9}" maxlength="10" placeholder="10-digit mobile number"></label>'}
function purchase(id='',alias=''){
 const pre=alias?cardFor(alias):null;
 const plan=pre?.plan||theme(id)?.type||(kind==='business'?'business':'individual');
 checkout={explicitDesign:!!id||!!alias,purpose:alias?'alias':'purchase',plan,years:pre?.years||1,theme:id||pre?.data.theme||(plan==='business'?'t001':'t007'),code:alias};
 modal(alias?'Choose your link':'Choose your plan','<form class="stack" data-form="start"><div id="offers" class="stack"></div>'+
 (!alias?'<label class="check"><input id="custom" type="checkbox">Add a custom link · ₹100 once</label>':'')+
 '<div id="slugBox" '+(!alias?'hidden':'')+'><label>vcard.kallah.in/<input placeholder="mani-baskar" name="slug" maxlength="40"></label><div class="between"><small id="status">Your printed QR stays valid.</small>'+btn('Check','check','link')+'</div></div>'+
 mobile()+'<div class="summary" id="total"></div><small>DEV only · Admin OTP confirms this order. No money will be collected.</small><button class="primary">Request Admin OTP '+icon('next')+'</button></form>');
 if($('#custom'))$('#custom').onchange=()=>{$('#slugBox').hidden=!$('#custom').checked;totals()};
 $('[name=slug]').oninput=()=>$('#status').textContent='Your printed QR stays valid.';offers()
}
function offers(){
 const o=checkout,t=theme(o.theme),isBiz=o.plan==='business',prices=isBiz?[1199,499,1250]:[599,365,949];
 $('#offers').innerHTML='<div class="feature">'+avatar(t)+'<div><h3>'+esc(t.title[0])+'</h3><small>'+esc(t.name[0])+' · Change anytime</small></div></div>'+
 (o.purpose==='alias'?'<p>One-time add-on for '+esc(o.code)+'</p>':
 '<div class="pills">'+['individual','business'].map(k=>btn(cap(k),'plan:'+k,k===o.plan?'on':'')).join('')+'</div><small>'+(isBiz?'Everything in Individual, plus product search, a cart and quotes by WhatsApp or email.':'Contact, QR, social posts, articles and all 21 designs.')+'</small><div class="two">'+[1,3].map((n,i)=>'<button type="button" class="sale '+(o.years===n?'on':'')+'" data-go="years:'+n+'">'+n+' year'+(i?'s':'')+'<strong class="amount">₹'+prices[i+1]+'</strong><small>'+(i?'Save ₹'+(3*prices[1]-prices[2]):'<s>₹'+prices[0]+'</s> per year')+'</small></button>').join('')+'</div>');totals()
}
function totals(){
 const o=checkout;const term=o.purpose==='alias'?0:100*(o.plan==='business'?(o.years===1?499:1250):(o.years===1?365:949));
 const extra=$('#slugBox').hidden?0:10000,tax=Math.round((term+extra)*me.prices/10000);
 $('#total').innerHTML=(term?line(cap(o.plan)+' · '+o.years+' yr',term):'')+(extra?line('Custom link · once',extra):'')+line('GST · '+me.prices/100+'% (DEV)',tax)+line('Total',term+extra+tax,true);
 $('[name=slug]').required=Boolean(extra)
}
function line(a,n,last=false){return '<div class="between '+(last?'bill':'')+'"><span>'+esc(a)+'</span><b>'+money(n)+'</b></div>'}
function otp(b){
 modal(b.quote?'Confirm your order':'Verify your mobile','<span class="tag">DEV · KALLAH Admin</span><p>Approve <b>'+esc(b.device)+'</b> in the Admin app. Enter the four-digit code within five minutes, before access expires.</p>'+
 (b.quote?'<div class="summary">'+line('DEV total · no charge',b.quote.total)+'</div>':'')+
 '<form class="stack" data-form="otp"><label>Admin OTP<input id="otp" name="otp" inputmode="numeric" required maxlength="4" pattern="[0-9]{4}" autocomplete="one-time-code" placeholder="••••"></label><button class="primary">'+(b.quote?'Confirm DEV payment':'Verify & continue')+icon('next')+'</button></form>')
}
sheet.addEventListener('submit',async e=>{
 e.preventDefault();const f=e.target,v=Object.fromEntries(new FormData(f)),submit=f.querySelector('button:not([type=button])');if(submit.disabled)return;
 submit.disabled=true;
 try{
  if(f.dataset.form==='key'){const result=await api('key',{key:v.key,code:launch.code});signIn('claim',result);return}
  if(f.dataset.form==='start'){
   if($('#slugBox')?.hidden)delete v.slug;
   const result=await api('begin',{...checkout,...v});otp(result);return
  }
  const r=await api('verify',v);
  closeSheet();me=await api('me');history.replaceState(null,'',base);
  if(r.purpose==='claim'){kind='all';job='';gallery(r.code)}
  else if(r.purpose==='purchase'){dashboard();tell('Order confirmed. Your term starts when you publish.')}
  else dashboard()
 }catch(err){fail(err)}finally{submit.disabled=false}
});

