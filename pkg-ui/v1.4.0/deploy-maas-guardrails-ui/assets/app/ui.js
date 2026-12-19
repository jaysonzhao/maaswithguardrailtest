'use strict';
function mountLab(document,window,fetch,inConsole=false){
let disposed=false;
const $=id=>document.getElementById(id);
const paths={
 key:'M14 14a6 6 0 1 0-4-4L2 18v4h4v-3h3v-3h3z M17 7h.01',
 shield:'M12 2 3 6v5c0 5.2 3.4 8.6 9 11 5.6-2.4 9-5.8 9-11V6Z M8 12l3 3 5-6',
 route:'M3 3h6v6H3z M15 15h6v6h-6z M15 6h3v5 M6 13v5h5 M9 6h2',
 terminal:'M3 4h18v16H3z M7 9l3 3-3 3 M13 15h4',
 layers:'m12 2 10 5-10 5L2 7z M2 12l10 5 10-5 M2 17l10 5 10-5',
 lock:'M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3 M12 15v2',
 pen:'m4 16 12-12 4 4-12 12-5 1z M13 7l4 4',
 chat:'M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-6 4V6a2 2 0 0 1 2-2Z M8 9h8 M8 13h5',
 person:'M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M4 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2',
 bolt:'M14 2 4 14h7l-1 8 10-12h-7z',play:'M7 4v16l13-8z',
 refresh:'M20 11a8 8 0 1 0-1 5 M20 4v7h-7',arrow:'M5 12h14 M13 6l6 6-6 6',
 sliders:'M3 6h5m4 0h9M3 17h10m4 0h4 M8 4h4v4H8z M13 15h4v4h-4z',
 ok:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M8 12l3 3 5-6',
 stop:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M6 6l12 12',
 time:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v5l3 2',
 download:'M12 3v12 M7 10l5 5 5-5 M4 15v5h16v-5',
 info:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 11v5 M12 8v.1',
 check:'M5 12l5 5 9-10',box:'M12 2 2 7v10l10 5 10-5V7Z M2 7l10 5 10-5 M12 12v10'
};
const icon=k=>`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[k]}"${k==='play'?' fill="currentColor"':''}/></svg>`;
document.querySelectorAll('[data-icon]').forEach(b=>b.insertAdjacentHTML('afterbegin',icon(b.dataset.icon)));
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const badge=(text,tone='')=>`<span class="badge ${tone}">${esc(text)}</span>`;
const row=(k,v)=>`<dl class="kv"><dt>${esc(k)}</dt><dd>${esc(v??'Unknown')}</dd></dl>`;
const json=(name,o)=>`<details><summary>${esc(name)}</summary><pre>${esc(JSON.stringify(o,null,2))}</pre></details>`;
const tone=v=>({'Blocked':'red','Passed':'green','Completed':'green','Modified':'blue','Mask observed':'blue','Error':'amber','Skipped':'gray'}[v]||'gray');
const names={safe:'Safe prompt',pii:'Personal data',injection:'Prompt injection',custom:'Custom prompt'};
const labNames=['PII only','PII + injection'];
let config=null,mode='gateway',historyRows=[],busy=false,current=null,activePreset='injection',loading=false;
const isDirect=()=>mode==='direct';
const sample=()=>config?.mode==='sample';
const pairReady=c=>c.slots.length===2 && c.slots[0].name!==c.slots[1].name &&
  c.slots.every(s=>s.hasKey&&!s.issue&&s.phase==='Active'&&s.modelMatch) && c.tenantOK && c.modelOK;
const time=s=>new Date(s).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'});
const targetBadge=c=>badge(c.target?.status||'Unverified',c.target?.status==='Matches target'?'green dot':'amber dot');
const targetPhases=c=>c.apiTranslation===false?'input and output':'input only';
const expected=(r,i)=>({
  safe:'Model completion',
  pii:'Masked email in the response',
  injection:i?'Injection check blocks the request':'Model completion or model refusal'
})[r.key];
const labels=(c,m)=>m==='direct'?labNames:c.slots.map(s=>s.name);
function notice(msg){$('error').textContent=msg;$('error').hidden=!msg}
async function api(url,options){
  if(disposed)throw Error('Page closed.');
  const res=await fetch(url,{...options,redirect:'error',signal:AbortSignal.timeout(150000)});
  if(disposed)throw Error('Page closed.');
  if(res.headers && !(res.headers.get('content-type')||'').includes('application/json'))throw Error('Reload this page to sign in to OpenShift again.');
  const obj=await res.json();if(!res.ok)throw Error(res.status===400?'Check the prompt and key format. Refresh if subscriptions or gateway changed.':res.status===429?'Another comparison is running. Try again shortly.':'Check tester access and service readiness.');return obj;
}
// Credentials are never part of config, history, or the component's rendered HTML.
let pagePair=null,baseConfig=null,editing=false,verifying=false,keyGeneration=0;
const browser=document.ownerDocument?.defaultView||window;
const inputIds=['key-a','key-b'];
const post=(url,body)=>api(url,{method:'POST',headers:{'Content-Type':'application/json','X-Guardrail-Lab':'1'},body:JSON.stringify(body)});
const planNames=c=>c.slots.map(s=>s.name);
const credentialsAllowed=()=>browser.isSecureContext===true;
const keyIssue=s=>['Key missing or stale','Duplicate key'].includes(s.issue);
function keyMessage(msg=''){
  $('key-error').hidden=!msg;$('key-error').textContent=msg;
}
function wipeDraft(){
  inputIds.forEach(id=>{$(id).value=''});keyMessage();
}
function forget(){
  ++keyGeneration;
  if(pagePair)pagePair.keys.fill('');
  pagePair=null;editing=false;wipeDraft();
}
function setSnapshot(c){
  if(c.keySource!=='page')baseConfig=c;
  if(pagePair&&(c.mode!==pagePair.mode||c.gateway!==pagePair.host||pagePair.plans.some((plan,i)=>plan!==c.slots[i]?.name))){
    forget();
    notice('The gateway or subscription names changed. Refresh configuration and check both API keys again.');
    if(c.keySource==='page'){
      config={...baseConfig,slots:baseConfig.slots.map(s=>({...s,hasKey:false,issue:'Refresh configuration'}))};
      baseConfig=config;current=null;setup();results();showConfig();return;
    }
  }
  config=pagePair&&!sampleConfig(c)?{...c,keySource:'page',slots:c.slots.map(s=>({...s,hasKey:true,issue:keyIssue(s)?'':s.issue}))}:c;
}
function sampleConfig(c){return c?.mode==='sample'}
function setEditor(value,focus=false){
  wipeDraft();editing=value;
  setup();enable();
  if(focus)(editing?$('key-a'):$('edit-keys')).focus();
}
function renderKeys(){
  const d=isDirect(),demo=sample();
  $('key-actions').hidden=d;
  $('key-editor').hidden=d||!editing;
  $('edit-keys').setAttribute('aria-expanded',String(editing));
  $('edit-keys').innerHTML=icon('key')+(editing?'Close key editor':pagePair?'Replace API keys':'Enter API keys');
  $('clear-keys').hidden=!pagePair;
  $('key-kind').textContent=demo?'Preview only':'This page only';
  $('key-help').textContent=demo?'These fields use sample values. Try the workflow here and enter real keys only in the live console.':
    'Create a key for each subscription in the OpenShift AI dashboard under API keys. Paste the keys below without “Bearer”. Check access to '+config.gateway+' without sending a prompt.';
  const note=demo?'Preview keys selected. No requests leave this preview.':pagePair?.warning||
    'Page keys active. Both keys passed model discovery. Confirm the subscription assignments in OpenShift AI.';
  $('key-note').hidden=d||!pagePair||editing;$('key-note').textContent=pagePair?note:'';
  inputIds.forEach((id,i)=>{
    $('key-plan-'+(i?'b':'a')).textContent=config.slots[i].name;
    $(id).readOnly=demo||!credentialsAllowed();
    if(demo&&editing)$(id).value=i?'example-B':'example-A';
  });
  if(editing&&!demo&&!credentialsAllowed())keyMessage('Open Guardrail Lab in the HTTPS console to enter keys.');
  $('apply-keys').textContent=verifying?'Checking keys…':demo?'Try sample keys':'Check and use keys';
}
function editKeys(){
  if(!config||busy||loading||verifying)return;
  if(isDirect()){mode='gateway';current=null;setup();results()}
  if($('lab').hidden)view('lab');
  setEditor(true,true);
}
function clearKeys(){
  if(busy||loading||verifying||!config)return;
  forget();current=null;config=baseConfig;
  setup();results();showConfig();enable();
  if(!sample())notice(pairReady(config)?'Page keys cleared. The next comparison will use the mounted pair.':'Page keys cleared. Enter two subscription keys to compare.');
  $('edit-keys').focus();
}
async function applyKeys(){
  if(!config||busy||loading||verifying||!editing||isDirect())return;
  const demo=sample(),generation=keyGeneration;
  if(!demo&&!credentialsAllowed())return;
  const keys=inputIds.map(id=>$(id).value.trim()),plans=planNames(config);
  if(!demo){
    const bad=keys.findIndex(k=>!/^sk-oai-[!-~]{1,505}$/.test(k));
    if(bad!==-1){keyMessage('Enter a valid MaaS API key for '+(bad?'B':'A')+' without a Bearer prefix.');$(inputIds[bad]).focus();return}
    if(keys[0]===keys[1]){keyMessage('Use two distinct subscription keys.');$('key-b').focus();return}
  }
  let focusId='key-a';
  verifying=true;keyMessage();renderKeys();enable();
  try{
    const result=demo?{ok:true,model:'gpt-oss-20b'}:await post('/api/keys/check',{plans,keys,gateway:config.gateway});
    if(disposed||generation!==keyGeneration)return;
    if(result.ok!==true||!['gpt-oss-20b','publishers/llm/models/gpt-oss-20b'].includes(result.model)){
      if(result.results?.[0]?.verdict==='Ready')focusId='key-b';
      const errors=(result.results||[]).map((r,i)=>{
        const reason=({401:'key rejected',403:'access denied',429:'rate limit reached',503:'MaaS service unavailable'})[r.code]||
          (r.verdict==='Ready'?'model found':r.code===200?'ready model missing':'check plan and model readiness');
        return (i?'B':'A')+' · '+reason;
      });
      keyMessage('Both keys must reach the same ready GPT-OSS-20B model. '+errors.join(' / '));return;
    }
    forget();pagePair={plans,keys:demo?[]:keys.slice(),host:config.gateway,mode:config.mode};
    setSnapshot(baseConfig);current=null;notice('');setup();results();showConfig();
    focusId='edit-keys';
  }catch{
    if(!disposed&&generation===keyGeneration)keyMessage('Key check failed. Verify tester access, the subscription names and gateway availability, then try again.');
  }finally{
    keys.fill('');verifying=false;
    if(!disposed){renderKeys();enable();if(pagePair||generation===keyGeneration)$(focusId).focus()}
  }
}
function leavePage(){
  forget();
  if(!disposed&&baseConfig){config=baseConfig;current=null;setup();results();showConfig()}
}
browser.addEventListener?.('pagehide',leavePage);
$('edit-keys').onclick=()=>editing?setEditor(false,true):editKeys();
$('cancel-keys').onclick=()=>setEditor(false,true);
$('clear-keys').onclick=clearKeys;
$('apply-keys').onclick=applyKeys;
inputIds.forEach(id=>{$(id).onkeydown=e=>{
  if(e.key==='Enter'){e.preventDefault();applyKeys()}
  if(e.key==='Escape'&&!verifying)setEditor(false,true);
}});
function view(v){
  if(verifying)return;
  if(v!=='lab'&&editing)setEditor(false);
  for(const name of ['lab','config','history'])$(name).hidden=name!==v;
  document.querySelectorAll('[data-view]').forEach(b=>{
    const selected=b.dataset.view===v;
    b.classList.toggle('on',selected);b.setAttribute('aria-selected',String(selected));
    b.tabIndex=selected?0:-1;
    if(selected)b.focus({preventScroll:true});
  });
  if(v==='config')showConfig();if(v==='history')showHistory();
  window.scrollTo(0,0);
}
function enable(){
  const locked=busy||loading||verifying||!config;
  for(const id of ['apply-keys','edit-keys','cancel-keys','clear-keys','config-keys',...inputIds]){
    if($(id))$(id).disabled=locked||(id==='apply-keys'&&!sample()&&!credentialsAllowed());
  }
  document.querySelectorAll('[data-view]').forEach(b=>b.disabled=verifying);
  document.querySelectorAll('.switch button,#prompt,#custom,[data-old]').forEach(b=>b.disabled=locked);
  $('refresh').disabled=busy||loading||verifying;
  if($('clear'))$('clear').disabled=$('saveAll').disabled=locked||!historyRows.length;
  const ready=config&&(isDirect()?config.nemo.ready:!editing&&pairReady(config));
  $('run').disabled=locked||!ready||!$('prompt').value.trim();
  $('suite').disabled=locked||!ready;
  document.querySelectorAll('[data-preset]').forEach(b=>{
    b.disabled=locked||!ready;
    b.classList.toggle('running',busy && activePreset===b.dataset.preset);
  });
}
function select(key,update=true){
  if(update)$('prompt').value=config.presets[key]||'';
  activePreset=key;
  $('counter').textContent=$('prompt').value.length+' / 2,000';
  document.querySelectorAll('[data-preset]').forEach(b=>{b.classList.toggle('picked',b.dataset.preset===key);b.setAttribute('aria-pressed',b.dataset.preset===key)});
  if(current&&current.prompt!==$('prompt').value){current=null;results()}
  enable();
}
function setup(){
  const c=config,d=isDirect();renderKeys();
  for(const key of ['safe','pii','injection'])$('example-'+key).textContent=c.presets[key];
  $('intro').textContent=d?'Diagnostic only. Check PII and prompt injection directly in NeMo.':
    sample()?'Simulate two subscription keys on GPT-OSS-20B. No cluster requests.':'Send the same prompt to GPT-OSS-20B with two subscription keys.';
  $('source').textContent=sample()?'Sample data':'Live cluster';
  $('source').className='badge dot '+(sample()?'amber':'green');
  $('source').title=sample()?'Simulated results. No cluster requests.':'Connected to the lab service. Check the status of each provider.';
  for(const id of ['direct','gateway']){$(id).classList.toggle('selected',mode===id);$(id).setAttribute('aria-pressed',mode===id)}
  let message='';
  if(d&&!c.nemo.ready)message='NeMo is '+c.nemo.phase+'. Check provider readiness in Configuration, then refresh.';
  if(!d){
    const warnings=[];
    const missing=c.slots.map((s,i)=>!s.hasKey?(i?'B':'A'):'').filter(Boolean);
    if(missing.length)warnings.push('Missing or stale API key for '+missing.join(' and ')+'.');
    if(c.slots.some(s=>s.issue==='Duplicate key'))warnings.push('Both subscriptions have the same API key.');
    if(missing.length||c.slots.some(s=>s.issue==='Duplicate key'))
      warnings.push('Choose Enter API keys to use your dashboard keys.');
    for(const issue of new Set(c.slots.map(s=>s.issue))){
      if(!issue||['Key missing or stale','Duplicate key'].includes(issue))continue;
      const who=c.slots.map((s,i)=>s.issue===issue?(i?'B':'A'):'').filter(Boolean).join(' and ');
      warnings.push(who+' · '+issue+'.');
    }
    if(!pairReady(c)&&!warnings.length)warnings.push('Check the two subscriptions and model in Configuration.');
    if(c.scopeIssues.length)warnings.push('Guardrail settings are incomplete. Check Configuration.');
    message=warnings.join(' ');
  }
  $('notice').hidden=!message||(editing&&!d&&c.slots.every(s=>!s.issue||keyIssue(s)));$('notice').textContent=message;
  const title=(i,name)=>`<div class="profile"><span class="letter">${i?'B':'A'}</span>${esc(name)}</div>`;
  const keyStatus=i=>sample()?'Simulated key':pagePair?'Page key':c.slots[i].hasKey?'Key mounted':'Key missing';
  const info=d?`<div class="line"><h2>NeMo Guardrails</h2>${badge(c.nemo.phase,c.nemo.ready?'green dot':'amber')}</div>
    ${row('Service',c.nemo.name)}${row('Endpoint','/v1/checks')}${row('Phase','Input')}`:
    `<div class="line"><h2>GPT-OSS-20B</h2>${badge(c.modelPhase,c.modelOK?'green dot':'amber')}</div>
    ${row('Project','llm')}${row('Tenant',c.tenant)}${row('API keys',sample()?'Simulated pair':pagePair?'2 page keys':c.slots.filter(s=>s.hasKey).length+' of 2 mounted')}`;
  $('setup').innerHTML=`<div class="panel">${info}</div>
   <div class="panel"><h3>${d?'Check profiles':'Subscription keys'}</h3>
   ${labels(c,mode).map((name,i)=>title(i,name)+(d?
    `<div class="flow">${['default-pii',...(i?['default-injection']:[])].map(x=>`<span>${icon('check')}${x}</span>`).join('')}</div>`:
    `<p class="smtext">${esc(c.slots[i].phase)} · ${keyStatus(i)}<br>${esc(checks(c.slots[i],c))}</p>`)).join('')}</div>
    <div class="panel last">${d?'':`<div class="policy-state">${targetBadge(c)}</div>`}<div class="explain">${icon('info')}<p>${d?'Direct checks run in NeMo. They skip model inference and MaaS policies.':sample()?'Sample bindings for the default tenant. Live results can differ.':c.target?.status==='Matches target'?'Both plans inherit PII. Premium adds injection protection for GPT-OSS-20B. Verify with test prompts.':'Check the configuration before interpreting results. The two plans may share the same checks.'}</p></div>
    <button class="link" id="more">View configuration ${icon('arrow')}</button></div>`;
  $('more').onclick=()=>view('config');enable();
}
function results(){
  const r=current;
  const pending=busy&&!r;
  const list=labels(r?.config||config,mode);
  const card=(name,i)=>{
    const v=r?.results[i],t=tone(v?.verdict);
    const wait=isDirect()?'Run a diagnostic to see the result.':pairReady(config)?'Run a prompt to compare the responses.':'Waiting for both subscriptions to be ready.';
    let body=`<div class="empty">${pending?'Running checks…':wait}</div>`;
    if(v){
      const direct=isDirect(),blocked=v.verdict==='Blocked';
      const desc=blocked?(direct?'Input blocked by NeMo':'Gateway block'):v.content?(direct?'Checked input':'Model response'):v.stage;
      body=`<div class="line outcome"><strong class="badge ${t}">${icon(({red:'stop',green:'ok',blue:'shield'})[t]||'info')}${esc(v.verdict)}</strong>
       <span class="metrics">${v.code?'HTTP '+v.code:''}${v.ms!=null?` ${icon('time')} ${v.ms} ms`:''}</span></div>
       ${direct?'':`<p class="smtext declared">Configured checks · ${esc(checks(r.config.slots[i],r.config))}</p>`}
       ${!direct&&expected(r,i)?`<p class="smtext demo-expected">Demo target · ${esc(expected(r,i))}</p>`:''}
       <div class="eyebrow">${esc(desc)}</div><div class="answer">${esc(v.content||v.detail||v.rail||'No content returned.')}</div>
       ${v.content&&v.detail?`<p class="smtext">${esc(v.detail)}</p>`:''}
       ${v.trace?`<div class="trace">${v.trace.map(x=>`<div class="${tone(x.verdict)}">${icon(x.verdict==='Passed'?'ok':x.verdict==='Blocked'?'stop':'info')}${esc(x.stage)}</div>`).join('')}</div>`:''}
       ${json(direct?'Check details':'Request details',direct?v:{subscription:r.config.slots[i].name,bindings:r.config.slots[i].bindings,...v,system:r.system})}`;
    }
    return `<article class="card result"><h3 class="profile"><span class="letter">${i?'B':'A'}</span>${esc(name)}</h3>${body}</article>`;
  };
  $('results').innerHTML=`<div class="line results-head"><h2>Results ${r?`<span class="muted small">${esc(time(r.at))}</span>`:''}</h2>
     ${r?`<button class="link" id="export">${icon('download')}Export JSON</button>`:''}</div>
     <div class="pair">${list.map(card).join('')}</div>`;
  if(r)$('export').onclick=()=>save([r]);
}
async function refresh(first=false){
  if(verifying||busy||loading)return;
  if(editing)setEditor(false);
  loading=true;enable();notice('');
  try{
    setSnapshot(await api('/api/config'));current=null;
    if(first&&!sample()&&config.slots.some(s=>!s.hasKey||keyIssue(s)))editing=true;
    setup();
    if(first)select(sample()?'injection':'safe');
    results();showConfig();
  }catch(e){
    if(disposed)return;
    $('source').textContent=config?'Last snapshot':'Unavailable';
    $('source').className='badge dot amber';
    $('source').title='Refresh to retry the connection.';
    if(!config)$('intro').textContent='Refresh to retry loading the configuration.';
    notice(inConsole?e.message:'Could not load configuration. Reload to sign in again or check your connection.');
  }
  finally{loading=false;if(!disposed)enable()}
  if(!disposed&&first&&sample())await start(false,false);
}
async function start(suite,scroll=true){
  if(!config||busy||loading||$('suite').disabled||(!suite&&!$('prompt').value.trim()))return;
  const generation=keyGeneration;
  busy=true;notice('');enable();
  try{
    const cases=suite?['safe','pii','injection']:[activePreset];
    for(const [i,key] of cases.entries()){
      if(disposed||generation!==keyGeneration)return;
      current=null;if(suite)select(key);results();
      const prompt=$('prompt').value;
      if(/sk-oai-|Bearer\s+\S+|eyJ[\w-]{10,}\.[\w.-]+/i.test(prompt)){
        notice('Remove credentials from your prompt. Use the masked API key fields.');break;
      }
      $('run').textContent=suite?`Testing ${i+1}/3…`:'Testing…';
      const own=!isDirect()&&pagePair&&!sample();
      const data=await post('/api/run',{prompt,mode,...(own?{keys:pagePair.keys,plans:pagePair.plans,gateway:pagePair.host}:{})});
      if(disposed||generation!==keyGeneration)return;
      if(own&&data.config?.keySource!=='page')throw Error('Page keys were not used. Update the lab service before testing again.');
      setSnapshot(data.config);
      if(generation!==keyGeneration)return;
      if(own){
        const denied=data.results.map((r,i)=>r.verdict==='Error'&&(r.code===401||r.code===403)?(i?'B':'A'):'').filter(Boolean);
        pagePair.warning=denied.length?'Access failed for '+denied.join(' and ')+'. Check the key and subscription, or replace both keys.':'';
      }
      // Allowlist only result data. Never retain the request or its credentials.
      current={config:data.config,results:data.results,mode,at:data.at,system:data.system,prompt,key};
      historyRows.unshift(current);historyRows.length=Math.min(historyRows.length,30);
      $('count').textContent=historyRows.length;setup();results();showHistory();showConfig();
      if(!isDirect()&&i<cases.length-1&&data.results.some(v=>['Error','Skipped'].includes(v.verdict))){
        notice('Stopped the suite because the gateway comparison was incomplete. Review both results.');break;
      }
      if(i<cases.length-1)await new Promise(r=>setTimeout(r,850));
    }
  }catch(e){if(!disposed)notice('Test interrupted. '+(pagePair&&!isDirect()?'Refresh, verify the configured gateway and subscriptions, then retry.':e instanceof TypeError?'Check the connection and reload to renew your OpenShift session.':e.message))}
  finally{
    if(disposed)return;
    busy=false;$('run').innerHTML=icon('play')+'Run prompt';results();showHistory();enable();
    if(scroll && current && !$('lab').hidden && $('results').getBoundingClientRect?.().bottom>window.innerHeight)
      $('results').scrollIntoView({block:'nearest'});
  }
}
function save(rows){
  const content=JSON.stringify(rows,(key,value)=>typeof value==='string'?value.replace(/sk-oai-\S+|Bearer\s+\S+/gi,'[removed]'):value,2);
  const url=URL.createObjectURL(new Blob([content],{type:'application/json'}));
  const a=(document.ownerDocument||document).createElement('a');a.href=url;a.download='guardrail-'+(sample()?'sample-':'')+Date.now()+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1500);
}
// One check can be selected at several scopes. Keep its source(s) and only
// collapse identical policy namespace/name + check name in the combined view.
const tenantScopes=['AITenant','MaaSTenantConfig'];
const friendly=name=>({pii:'PII','prompt-injection':'Prompt injection'}[name]||name);
function policyFor(b,c){
  return (c.policies||[c.policy]).find(p=>p.name===b.policy&&(p.namespace||c.tenant)===(b.namespace||c.tenant));
}
function selected(bindings,c){
  const out=new Map();
  for(const b of bindings){
    const policy=policyFor(b,c);
    const names=b.checks.length?b.checks:policy?.checks.length?policy.checks.map(x=>x.name):[null];
    for(const name of names){
      const match=policy?.checks.find(x=>x.name===name);
      const ns=b.namespace||c.tenant,id=JSON.stringify([ns,b.policy,name]);
      if(!out.has(id))out.set(id,{id,ns,policy:b.policy,name,def:policy,check:match,scopes:[]});
      out.get(id).scopes.push(b.scope);
    }
  }
  return [...out.values()];
}
const selectionText=t=>t.name?friendly(t.name):t.policy+' (all checks)';
const scopes=(list,...which)=>list.filter(b=>which.includes(b.scope));
const commonBindings=c=>c.tenantBindings??scopes(c.slots[0].bindings,...tenantScopes);
const scopeUnclear=(s,c)=>Boolean(s.scopeIssue||c.scopeIssues.length||c.modelScopeIssue||selected(s.bindings,c).some(t=>!t.check||t.def?.state!=='Accepted'));
const checks=(s,c)=>{
  const list=selected(s.bindings,c).map(selectionText);
  if(scopeUnclear(s,c))list.push('Partial configuration');
  return list.join(' · ')||'No bindings seen';
};
function showConfig(){
  const c=config;if(!c)return;
  const gatewayNemo=c.gatewayNemo||{name:'oss-nemo',phase:'Unknown',configs:[]};
  const translation=c.apiTranslation===true?'enabled':c.apiTranslation===false?'disabled':'unspecified';
  const inherited=commonBindings(c);
  const model=c.modelBindings||[];
  const chip=(t,extra=false)=>`<span class="check-tag${extra?' add':''}" title="${esc(t.ns+'/'+t.policy)}">${esc(selectionText(t))}</span>`;
  const none=label=>`<span class="quiet">${esc(label)}</span>`;
  const chips=(items,empty,extra=false)=>items.length?items.map(t=>chip(t,extra)).join(''):none(empty);
  const shared=selected([...inherited,...model],c);
  const sharedIds=new Set(shared.map(t=>t.id));
  const keyLabel=s=>sample()?'Simulated key':pagePair?'Page key':s.hasKey?'Mounted key':'Key missing';
  const sourceTitle={AITenant:'Platform setting',MaaSTenantConfig:'Tenant setting',MaaSModelRef:'Model reference'};
  function source(scope){
    const t=scope==='MaaSModelRef'?model:scopes(inherited,scope);
    const issue=scope==='MaaSModelRef'?c.modelScopeIssue:c.scopeIssues.find(s=>s.startsWith(scope+':'));
    const id=scope==='AITenant'?c.tenant:scope==='MaaSTenantConfig'?'default-tenant':c.model;
    return `<div class="origin"><h3>${sourceTitle[scope]}</h3>
      <div class="resource">${esc(scope+' / '+id)}</div>
      <div class="tags">${issue?badge('Unknown','amber'):chips(selected(t,c),'No binding found')}</div>
      ${issue?`<div class="smtext">${esc(issue)}</div>`:t.length?`<div class="smtext">${esc([...new Set(t.map(b=>b.policy))].join(', '))}</div>`:''}</div>`;
  }
  function slot(s,i){
    const letter=i?'B':'A',all=selected(s.bindings,c);
    const groups=[
      ['From default tenant',selected(inherited,c),c.scopeIssues.length?'Unknown':'No tenant binding',false],
      ...(model.length||c.modelScopeIssue?[['From model reference',selected(model,c),c.modelScopeIssue?'Unknown':'No model binding',false]]:[]),
      ['Subscription · all models',selected(scopes(s.bindings,'Subscription'),c),s.scopeIssue?'Unknown':'No additional checks',true],
      ['Subscription · GPT-OSS-20B',selected(scopes(s.bindings,'Model'),c),s.scopeIssue?'Unknown':'No additional checks',true]
    ];
    const partial=scopeUnclear(s,c);
    return `<article class="card plan-card">
      <div class="line"><h3 class="profile"><span class="letter">${letter}</span>${esc(s.name)}</h3>${badge(s.phase,s.phase==='Active'?'green dot':'amber')}</div>
      <p class="smtext key-line">${esc(keyLabel(s))} · ${esc(s.issue||(pagePair?.warning?'Recheck access':!s.hasKey?'Enter API keys':pairReady(c)?'Ready to test':'Waiting for the other subscription'))}</p>
      ${groups.map(([label,items,empty,extra])=>`<div class="scope-row"><span>${esc(label)}</span><div class="tags">${chips(items,empty,extra)}</div></div>`).join('')}
      <div class="scope-row total"><strong>Combined checks</strong><div class="tags">${all.length?all.map(t=>chip(t,!sharedIds.has(t.id))).join(''):none(partial?'Unknown':'No bindings found')}${partial&&all.length?badge('Partial','amber'):''}</div></div>
      ${s.scopeIssue?`<p class="smtext">${esc(s.scopeIssue)}</p>`:''}
      <details><summary>Subscription details</summary>
      ${row('Target model',s.modelMatch?c.model:'Unconfirmed')}${row('Token limits',s.limits.map(l=>l.limit+' / '+l.window).join(', ')||'Unspecified')}
      ${json('Selected subscription fields',s)}</details>
    </article>`;
  }
  const entries=selected(c.slots.flatMap(s=>s.bindings),c);
  const planSources=t=>c.slots.flatMap((s,i)=>{
    const entry=selected(s.bindings,c).find(a=>a.id===t.id),letter=i?'B':'A';
    if(!entry)return [];
    return [entry.scopes.includes('Subscription')?letter+' · all models':'',entry.scopes.includes('Model')?letter+' · GPT-OSS-20B':''].filter(Boolean);
  });
  function policyRow(t){
    const sources=[...new Set(t.scopes.filter(s=>s!=='Subscription'&&s!=='Model').map(s=>sourceTitle[s]+' · A + B')),...planSources(t)];
    const status=t.def?.state||'Definition unavailable';
    const provider=t.def?.provider;
    const configId=t.check?.configId;
    return `<tr><td data-label="Applies to">${sources.map(s=>`<div>${esc(s)}</div>`).join('')}</td>
      <td data-label="AIGuardrail"><strong>${esc(t.policy)}</strong><div class="smtext">${esc(t.ns)} · ${esc(status)}</div></td>
      <td data-label="Check">${esc(t.name||'All checks')}<div class="smtext">${esc(t.check?.phases?.join(' + ')||'Phase unknown')}</div></td>
      <td data-label="NeMo config">${esc(configId||'Unresolved')}<div class="smtext">${esc(provider?'Provider '+provider+' · '+(t.def?.providerPhase||'Unknown'):'Provider unknown')}</div></td></tr>`;
  }
  const unresolved=entries.some(t=>!t.check||t.def?.state!=='Accepted');
  const byPlan=c.slots.map(s=>selected(s.bindings,c));
  const uniqueTo=byPlan.map((list,i)=>list.filter(t=>!byPlan[1-i].some(other=>other.id===t.id)).map(selectionText));
  const difference=uniqueTo.map((names,i)=>names.length?(i?'B':'A')+' alone adds '+names.join(', ')+'.':'').filter(Boolean).join(' ');
  const summary=c.slots.some(s=>scopeUnclear(s,c))?'The comparison is partial. Review unresolved checks and unreadable settings below.':
    difference||(entries.length?'A and B select the same checks for GPT-OSS-20B.':'No guardrail bindings were found for either subscription on GPT-OSS-20B.');
  const panel=(title,body)=>`<article class="card panel"><h2>${esc(title)}</h2>${body}</article>`;
  $('config').innerHTML=`<div class="heading line"><p>${sample()?'Sample configuration. ':'Read-only configuration. '}Compare the declared checks with the results of a live request.</p>
    <button id="config-keys">${icon('key')}${pagePair?'Manage API keys':'Enter API keys'}</button></div>
    <article class="card tenant-card">
      <div class="line"><div class="row"><h2>Default tenant</h2>${badge(c.tenant,'blue')}</div>
      <span class="smtext">${esc(c.model)} · ${esc(c.modelPhase)}</span></div>
      <div class="target-summary">
        <div class="line"><h3>Demo target</h3>${targetBadge(c)}</div>
        <p>Free and Premium inherit PII. Only Premium adds prompt injection protection for GPT-OSS-20B.</p>
        <p class="smtext">API translation is ${translation}. The demo therefore selects PII on ${targetPhases(c)}. Injection checks run on input.</p>
        ${c.target?.notes?.length?`<ul>${c.target.notes.map(s=>`<li>${esc(s)}</li>`).join('')}</ul>`:''}
      </div>
      <h3 class="actual-label">${sample()?'Sample tenant bindings':'Current tenant bindings'}</h3>
      <div class="origins">${source('AITenant')}${source('MaaSTenantConfig')}${model.length||c.modelScopeIssue?source('MaaSModelRef'):''}</div>
    </article>
    <div class="branches" aria-hidden="true"><span></span><span></span></div>
    <section class="pair plan-grid" aria-label="Subscription guardrails">${c.slots.map(slot).join('')}</section>
    <section class="card resolution">
      <h2>Guardrail policies and NeMo configurations</h2>
      <p class="helper">${esc(summary)}</p>
      ${entries.length?`<table><caption class="sr">Policy and check mapping for GPT-OSS-20B</caption>
        <thead><tr><th>Applies to</th><th>AIGuardrail</th><th>Check and phase</th><th>NeMo configuration</th></tr></thead>
        <tbody>${entries.map(policyRow).join('')}</tbody></table>`:`<p class="helper">${c.slots.some(s=>scopeUnclear(s,c))?'Some sources are unreadable. The full set of checks is unknown.':'A policy definition alone does not enable a check. Check attachments on the tenant and both subscriptions.'}</p>`}
      ${unresolved?'<p class="smtext">Some checks have no readable, accepted policy definition. Confirm the policy and provider before interpreting results.</p>':''}
      <p class="smtext">The target status compares visible settings. Only a request can show the observed outcome. A check selected at multiple scopes appears once in the combined list. Confirm the key assignments in OpenShift AI.</p>
    </section>
    <div class="pair config-grid">
    ${panel('Gateway details',row('Tenant',c.tenant)+row('Gateway',c.gateway)+row('Model',c.model)+row('Resolved tenant',c.resolved)+row('API translation',translation)+
      row('Gateway NeMo',gatewayNemo.name+' · '+gatewayNemo.phase)+json('Gateway provider settings',gatewayNemo)+json('Policy definitions',c.policies||[c.policy]))}
    ${panel('Direct NeMo diagnostics',`<p>Separate checks in the lab project. These diagnostics do not establish gateway enforcement.</p>`+row('Service',c.nemo.name)+row('Status',c.nemo.phase)+row('API','POST /v1/checks')+
      c.nemo.configs.map(x=>row(x.name,x.configMaps.join(', '))).join('')+json('Provider configuration',c.nemo)+(c.nemo.bundles||[]).map(b=>json(b.name+' · fingerprint and recognized settings',b)).join(''))}
    </div>`;
  $('config-keys').disabled=busy||loading||verifying;
  $('config-keys').onclick=editKeys;
}
function showHistory(){
  $('history').innerHTML=`<div class="heading line"><p>Last 30 comparisons in this tab. Exports include prompts and responses.</p>
    <div class="row"><button id="clear" class="link">Clear</button><button id="saveAll">${icon('download')}Export all</button></div></div>
    <div class="card log">${historyRows.length?`<table><caption class="sr">Comparison history</caption>
      <thead><tr><th>Time</th><th>Prompt</th><th>Test path</th><th>Result A</th><th>Result B</th></tr></thead>
      <tbody>${historyRows.map((r,i)=>`<tr><td data-label="Time">${esc(time(r.at))}</td>
      <th scope="row"><button class="link" data-old="${i}">${names[r.key]} ${icon('arrow')}</button></th>
      <td data-label="Test path">${r.mode==='direct'?'Direct NeMo':'MaaS gateway'}</td>
      ${r.results.map((v,j)=>`<td data-label="Result ${j?'B':'A'}">${badge(v.verdict,tone(v.verdict))}</td>`).join('')}</tr>`).join('')}</tbody>
    </table>`:'<div class="empty">Run a prompt to see your comparisons here.</div>'}</div>`;
  $('clear').disabled=$('saveAll').disabled=busy||loading||!historyRows.length;
  $('clear').onclick=()=>{historyRows=[];current=null;$('count').textContent='0';results();showHistory()};
  $('saveAll').onclick=()=>save(historyRows);
  document.querySelectorAll('[data-old]').forEach(b=>{b.disabled=busy||loading;b.onclick=()=>{
    if(editing)setEditor(false);current=historyRows[Number(b.dataset.old)];mode=current.mode;$('prompt').value=current.prompt;select(current.key,false);
    setup();results();view('lab');notice('Viewing a past result. The configuration panel shows the latest snapshot. Export JSON includes the original settings.');
  }});
}
document.querySelectorAll('[data-preset]').forEach(b=>b.onclick=async()=>{
  if(b.disabled||busy||loading||!config)return;
  select(b.dataset.preset);
  await start(false);
});
$('custom').onclick=()=>{select('custom');$('prompt').focus()};
const tabs=[...document.querySelectorAll('[data-view]')];
tabs.forEach((b,i)=>{
  b.onclick=()=>view(b.dataset.view);
  b.onkeydown=e=>{
    const offset={ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:tabs.length-1}[e.key];
    if(typeof offset!=='number')return;
    e.preventDefault();view(tabs[(offset+tabs.length)%tabs.length].dataset.view);
  };
});
$('prompt').oninput=()=>select(Object.keys(config.presets).find(k=>config.presets[k]===$('prompt').value)||'custom',false);
for(const id of ['direct','gateway'])$(id).onclick=()=>{if(id!==mode&&!verifying&&!busy&&!loading){if(editing)setEditor(false);mode=id;current=null;setup();results();notice('')}};
$('run').onclick=()=>start(false);$('suite').onclick=()=>start(true);
$('refresh').onclick=()=>refresh(!config);refresh(true);
// Poll readiness without submitting any prompts. Stop polling once the service is ready.
let timer;
if(typeof setInterval==='function')timer=setInterval(()=>{
  if(!browser.document?.hidden&&!$('lab').hidden&&config&&!sample()&&!editing&&!verifying&&!busy&&!loading&&!current&&(isDirect()?!config.nemo.ready:!config.modelOK)&&
    ['Pending','Starting','Initializing','Unknown','Progressing','NotReady'].includes(isDirect()?config.nemo.phase:config.modelPhase))refresh();
},15000);
return ()=>{disposed=true;forget();browser.removeEventListener?.('pagehide',leavePage);if(timer)clearInterval(timer)};
}
if(typeof module==='object'&&module.exports)module.exports=mountLab;
else mountLab(document,window,fetch);
