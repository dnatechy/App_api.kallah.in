'use strict';
const $ = id => document.getElementById(id);
const env = location.pathname.match(/^\/(dev|tst|prd)\/sync\/?(?:index\.html)?$/)?.[1];
if (!env) throw Error('Invalid environment');
const base = 'https://api.kallah.in/'+env+'/api/v1/admin';
const node = (tag,text='',cls='') => Object.assign(document.createElement(tag),{textContent:text,className:cls});
const money = v => (v/100).toLocaleString('en-IN',{style:'currency',currency:'INR'});
const time = v => v ? new Date(v).toLocaleTimeString() : 'No reply';
let csrf='', login, branches=[], devices=[], host, diff=[], generation=0, count=30, busy=false;
const url = () => '/sync-console/'+$('tenant').value+'/'+$('branch').value;
$('home').href='/'+env+'/';
$('home').textContent=env.toUpperCase()+' Admin';
document.title=env.toUpperCase()+' · Branch sync | KALLAH';
for(const sector of ['dev','tst','prd']){
  const a=node('a',sector.toUpperCase(),sector===env?'current':'');
  a.href='/'+sector+'/sync/'; document.querySelector('nav').append(a);
}
$('environment').textContent=env.toUpperCase();
function signedOut(){
  generation++; csrf=''; busy=false; devices=[]; host=null; branches=[]; diff=[];
  for(const id of ['devices','results','tenant','branch','metrics']) $(id).replaceChildren();
  $('stop').hidden=true;
  $('workspace').hidden=$('logout').hidden=$('comparison').hidden=true;
  $('login').hidden=false; $('code').value=''; $('verify').hidden=$('code').hidden=true;
  $('start').textContent='Request code'; $('confirm').close();
}
async function api(path,data){
  const res=await fetch(base+path,{method:data?'POST':'GET',credentials:'include',cache:'no-store',
    headers:{'X-Kallah-Env':env,'X-Kallah-Admin-UI':'scoped',...(data?{'Content-Type':'application/json','X-CSRF-Token':csrf}:{})},
    body:data?JSON.stringify(data):undefined,signal:AbortSignal.timeout(60000)});
  if(res.status===401 && !path.startsWith('/browser-login')) signedOut();
  const obj=await res.json().catch(()=>null);
  if(!res.ok||!obj?.success) throw Error(obj?.error?.message||'API unavailable ('+res.status+')');
  return obj.data;
}
function show(error){$('notice').textContent=error?.message||''}
async function protect(fn){
  if(busy)return;
  busy=true;show();
  const controls=document.querySelectorAll('button,select');
  controls.forEach(c=>c.disabled=true);
  try{await fn()}catch(e){show(e)}
  finally{$('stop').hidden=true;busy=false;document.querySelectorAll('button,select').forEach(c=>c.disabled=false)}
}
$('start').onclick=()=>protect(async()=>{
  login=await api('/browser-login/start',{});csrf=login.csrf_token;
  $('code').hidden=$('verify').hidden=false;$('start').textContent='Resend';$('code').focus();
});
$('sign').onsubmit=e=>{e.preventDefault();protect(async()=>{
  const user=await api('/browser-login/verify',{login_id:login.login_id,code:$('code').value});
  $('code').value='';await open(user);
})};
$('logout').onclick=()=>protect(async()=>{await api('/logout',{});signedOut()});
async function open(user){
  csrf=user.csrf_token;
  const data=await api('/sync-console/branches');
  if(data.environment!==env)throw Error('Wrong environment');
  branches=data.branches;
  $('login').hidden=true;$('workspace').hidden=$('logout').hidden=false;
  $('tenant').replaceChildren(...Array.from(new Map(branches.map(b=>[b.tenant_id,b.tenant_name])),
    ([id,name])=>new Option(name,id)));
  if(!branches.length){show(Error('No branches available'));return}
  await selectTenant();
}
async function selectTenant(){
  $('branch').replaceChildren(...branches.filter(b=>b.tenant_id===$('tenant').value)
    .map(b=>new Option(b.branch_name+' · '+b.branch_code,b.branch_id)));
  await selectBranch();
}
async function selectBranch(){
  generation++;host=null;diff=[];devices=[];$('comparison').hidden=true;$('results').replaceChildren();
  $('hint').textContent='Check status for a live queue report, or analyse encrypted branch backups.';
  paint();devices=(await api(url())).devices;paint();
}
$('tenant').onchange=()=>protect(selectTenant);
$('branch').onchange=()=>protect(selectBranch);
function paint(){
  let online=0,offline=0,attention=0;
  $('devices').replaceChildren(...devices.map(d=>{
    const tr=node('tr'),s=d.stats;
    const live=d.active && d.last && Date.now()-d.last<120000;
    const connection=!d.active?'Inactive':d.offline?'No response':live?'Online':'Unknown';
    if(connection==='Online') online++;
    if(d.offline) offline++;
    const pending=s?s.pending+s.legacy:null;
    const state=d.error||d.phase||(!d.active?'Unavailable':!live?'Check status':!s?'Not checked':
      s.held?'Needs review':pending?'Pending':d.differences?'Reanalyse ('+d.differences+')':s.cursor_seq==null?'Unconfirmed':
      s.cursor_seq<d.head?'Behind':s.cursor_seq===d.head?'Caught up':'Check again');
    if(d.active&&state!=='Caught up')attention++;
    [d.label,connection,state,s?pending-s.held:'—',s?.held??'—',time(d.last)].forEach((v,i)=>tr.append(node('td',v,
      (i===1||i===2)?(['Online','Caught up'].includes(v)?'good':'warn'):'')));
    return tr;
  }));
  $('metrics').replaceChildren(...[['Devices',devices.length],['Online',online],['Offline / no reply',offline],
    ['Check needed',attention]].map(([k,v])=>{const a=node('div',k);a.append(node('strong',v));return a}));
}
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function run(mode,extra={}){
  const root=url(),g=generation;
  $('stop').hidden=false;$('stop').disabled=false;
  if(mode==='analyse'){
    for(const d of devices)d.report=null;
    diff=[];$('results').replaceChildren();
  }
  const data=await api(root+'/jobs',{mode,...extra});
  if(g!==generation)return;
  const deadline=Date.now()+(mode==='analyse'?300000:90000);
  const pending=new Map(data.jobs.map(j=>[j.id,j.request]));
  for(const d of devices)if(pending.has(d.id)){
    d.error='';d.phase='Requested';d.offline=false;d.stats=null;
    if(mode==='analyse')d.differences=0;
  }
  paint();
  while(pending.size&&Date.now()<deadline&&generation===g){
    await sleep(3500);
    for(const [id,rid] of pending){
      if(generation!==g)return;
      const d=devices.find(d=>d.id===id);
      try{
        const r=await api(root+'/jobs/'+encodeURIComponent(rid));
        if(['PENDING','CLAIMED'].includes(r.status)){d.phase=r.status==='CLAIMED'?'Working':'Waiting';continue}
        if(r.status!=='COMPLETED')throw Error(r.status);
        d.last=r.at;d.head=r.head;d.phase='';d.stats=r.stats;
        if(r.report){
          const a=d.report=r.report;
          d.stats={pending:a.commands.length,legacy:a.legacy,held:a.commands.filter(c=>c.state!=='PENDING').length,
            cursor_seq:a.cursors.find(c=>c.stream_key==='general'&&c.confirmed_ms)?.applied_seq};
        }
        if(r.matched===false)d.error='Record changed. Analyse again.';
      }catch(e){d.error=e.message;d.phase=''}
      if(g!==generation)return;
      pending.delete(id);
    }
    paint();
  }
  if(g!==generation)return;
  for(const d of devices)if(pending.has(d.id)){d.offline=d.phase==='Waiting';d.phase=d.offline?'No reply yet':'Still working'}
  paint();
  if(mode==='analyse'){
    host=await api(root+'/hosting');if(g!==generation)return;
    for(const d of devices)if(d.report)d.head=host.head;
    compare();paint();
  }
  if(['refresh','retry','hosting','device'].includes(mode)){
    $('comparison').hidden=true;
    $('hint').textContent='Request sent. Checking queues again in 12 seconds…';
    await sleep(12000);
    if(g===generation)await run('probe');
    if(g!==generation)return;
  }
  $('hint').textContent='Last check '+time(Date.now())+'. Caught up means no pending work and a confirmed general cursor. Analyse again to verify records.';
}
function normal(b){
  if(!b)return 'missing';
  return JSON.stringify([b.label,b.status,b.amount,b.lines.map(l=>[l.number,l.name,l.qty,l.price,l.amount]),
    b.payments.map(p=>JSON.stringify([p.method,p.status,p.amount])).sort()]);
}
function compare(){
  const rows=new Map();
  const cols=[{id:'host',label:'Hosting',report:host},...devices.filter(d=>d.active)];
  for(const d of cols){
    if(!d.report)continue;
    function get(kind,uid){
      const key=JSON.stringify([kind,uid]);
      if(!rows.has(key))rows.set(key,{kind,uid,cells:new Map()});
      const row=rows.get(key);
      if(!row.cells.has(d.id))row.cells.set(d.id,{});
      return row.cells.get(d.id);
    }
    for(const b of d.report.bills)get('sales_document',b.uid).bill=b;
    for(const r of d.report.revisions)Object.assign(get(r.kind,r.uid),r);
    for(const c of d.report.commands||[]){
      const cell=get(c.kind,c.uid);
      (cell.commands??=[]).push(c);
      cell.command??=c;
    }
  }
  diff=[];
  for(const row of rows.values()){
    const h=row.cells.get('host');
    const mismatches=cols.slice(1).filter(d=>{
      if(!d.report)return false;
      const c=row.cells.get(d.id);
      return c?.command||c?.bill?.sync==='NOT_SYNCED'||normal(c?.bill)!==normal(h?.bill)||
        c?.bill?.revision!==h?.bill?.revision||c?.revision!==h?.revision;
    });
    if(!mismatches.length)continue;
    for(const d of mismatches)d.differences=(d.differences||0)+1;
    const bill=Array.from(row.cells.values()).find(c=>c.bill)?.bill;
    row.name=bill?bill.label:row.kind.replaceAll('_',' ')+' · '+row.uid.slice(-8);
    row.cols=cols;diff.push(row);
  }
  const missing=cols.filter(c=>!c.report).map(c=>c.label);
  $('summary').textContent=(missing.length?'Partial analysis. No snapshot from '+missing.join(', ')+'. ':'')+
    'Sales show lines and payments. Other records compare sync revisions only. Missing data can reflect device permissions.';
  diff.sort((a,b)=>Number(!!Array.from(b.cells.values()).find(c=>c.command))-Number(!!Array.from(a.cells.values()).find(c=>c.command)));
  $('total').textContent=diff.length;$('comparison').hidden=false;$('search').value='';count=30;render();
}
function render(){
  const filtered=diff.filter(row=>row.name.toLowerCase().includes($('search').value.toLowerCase()));
  $('more').hidden=filtered.length<=count;
  $('results').replaceChildren(...filtered.slice(0,count).map(row=>{
    const panel=node('details'), grid=node('div','','grid');
    panel.append(node('summary',row.name),grid);
    for(const d of row.cols){
      const c=row.cells.get(d.id),b=c?.bill;
      const box=node('div','','card');box.append(node('strong',d.label));
      const text=!d.report?'No snapshot':!c?'Missing':b?
        [b.status+' · '+money(b.amount)+' · v'+b.revision,...b.lines.map(l=>l.name+' × '+l.qty/1000+' · '+money(l.amount)),
         ...b.payments.map(p=>p.method+' '+p.status+' '+money(p.amount))].join('\n'):'Revision '+(c.revision??'unknown');
      box.append(node('p',text));
      const fields=c?.command?.fields||c?.fields||{};
      for(const [key,val] of Object.entries(fields))box.append(node('div',key.replaceAll('_',' ')+' · '+val));
      for(const cmd of c?.commands||[]){
        const retry=cmd.next_attempt_ms?' · retry '+new Date(cmd.next_attempt_ms).toLocaleString():'';
        box.append(node('p',cmd.state+' · based on v'+cmd.base_revision+retry,'warn'));
      }
      if(c?.commands?.length>1){
        box.append(node('p','Linked edits. Review the queue on this device before resolving.'));
        grid.append(box);continue;
      }
      if(d.id==='host'&&c){
        const btn=node('button','Request hosting sync');btn.onclick=()=>confirmAction('refresh');box.append(btn);
      }else if(c?.command?.proof&&c.command.state==='CONFLICT'&&
               Number(row.cells.get('host')?.bill?.revision??row.cells.get('host')?.revision)>Number(c.command.base_revision)){
        // Posted sales can replay a verified edit. Only masters support discarding local changes.
        const actions=[['device','Use this device’s edit']];
        if(row.kind!=='sales_document')actions.unshift(['hosting','Use hosting on this device']);
        for(const [action,title] of actions){
          const btn=node('button',title);btn.onclick=()=>confirmAction(action,row,d,c.command.proof);box.append(btn);
        }
      }else if(c?.command?.proof&&c.command.state==='PENDING'){
        const btn=node('button','Retry this version');btn.onclick=()=>confirmAction('retry',row,d,c.command.proof);box.append(btn);
      }else if(c?.command)box.append(node('p','Blocked. Review the original record on this device.'));
      grid.append(box);
    }
    return panel;
  }));
  if(!filtered.length)$('results').append(node('p',devices.some(d=>d.report)?'No differences in the records shown.':'No device data available for comparison.'));
}
$('search').oninput=()=>{count=30;render()};
$('more').onclick=()=>{count+=30;render()};
function confirmAction(mode,row,d,proof){
  if(busy)return;
  const dialog=$('confirm'),scope=url();
  $('title').textContent=mode==='retry'?'Retry '+row.name+'?':'Request branch sync?';
  $('details').textContent=(d?'Retry the saved command on '+d.label+'. ':'Ask all active devices to sync. ')+
    'Normal sync can send other queued work. Conflicting versions will not be overwritten.';
  if(mode==='device'||mode==='hosting'){
    $('title').textContent='Resolve '+row.name+' on '+d.label+'?';
    $('details').textContent=(mode==='hosting'
      ? 'Archive this conflict and request the current hosting version on this device.'
      : 'Archive this conflict and submit the complete saved edit from this device against the current hosting version. Other devices can receive it after acceptance.')+
      ' Only summary fields are shown. A newer edit can require another review.';
  }
  dialog.returnValue='';dialog.showModal();
  dialog.onclose=()=>{if(dialog.returnValue==='yes'&&scope===url())protect(async()=>{
    const head=host?.head??(await api(url())).head;
    await run(mode,{head,confirm:true,proof});
  })};
}
$('probe').onclick=()=>protect(()=>run('probe'));
$('analyse').onclick=()=>protect(()=>{host=null;$('comparison').hidden=true;return run('analyse')});
$('refresh').onclick=()=>confirmAction('refresh');
$('stop').onclick=()=>{generation++;$('stop').hidden=true;for(const d of devices)d.phase='';paint();$('hint').textContent='Monitoring stopped. Requests already sent can still complete.'};
setInterval(()=>{if(csrf&&!busy)paint()},30000);
window.addEventListener('pagehide',signedOut);
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
signedOut();
protect(async()=>{try{await open(await api('/me'))}catch(e){if(csrf||!e.message.includes('Sign in'))throw e}});
