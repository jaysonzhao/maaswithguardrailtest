'use strict';
function mountLab(document,window,fetch,inConsole=false){
let disposed=false;
const $=id=>document.getElementById(id);
const paths={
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
const checks=(s,c)=>s.bindings.map(b=>b.checks.join(', ')||b.policy).join(' · ')||
  (c.scopeIssues.length?'Scope unknown':'No bindings seen');
const time=s=>new Date(s).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'});
const labels=(c,m)=>m==='direct'?labNames:c.slots.map(s=>s.name);
function notice(msg){$('error').textContent=msg;$('error').hidden=!msg}
async function api(url,options){
  if(disposed)throw Error('Page closed.');
  const res=await fetch(url,{...options,redirect:'error',signal:AbortSignal.timeout(150000)});
  if(disposed)throw Error('Page closed.');
  if(res.headers && !(res.headers.get('content-type')||'').includes('application/json'))throw Error('Reload this page to sign in to OpenShift again.');
  const obj=await res.json();if(!res.ok)throw Error(obj.error||'Request failed.');return obj;
}
function view(v){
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
  const locked=busy||loading||!config;
  document.querySelectorAll('.switch button,#prompt,#custom,[data-old]').forEach(b=>b.disabled=locked);
  $('refresh').disabled=busy||loading;
  if($('clear'))$('clear').disabled=$('saveAll').disabled=locked||!historyRows.length;
  const ready=config&&(isDirect()?config.nemo.ready:pairReady(config));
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
  const c=config,d=isDirect();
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
      warnings.push('Set both keys with bash scripts/keys.sh set, then refresh.');
    for(const issue of new Set(c.slots.map(s=>s.issue))){
      if(!issue||['Key missing or stale','Duplicate key'].includes(issue))continue;
      const who=c.slots.map((s,i)=>s.issue===issue?(i?'B':'A'):'').filter(Boolean).join(' and ');
      warnings.push(who+' · '+issue+'.');
    }
    if(!pairReady(c)&&!warnings.length)warnings.push('Check the two subscriptions and model in Configuration.');
    if(c.scopeIssues.length)warnings.push('Guardrail settings are incomplete. Check Configuration.');
    message=warnings.join(' ');
  }
  $('notice').hidden=!message;$('notice').textContent=message;
  const title=(i,name)=>`<div class="profile"><span class="letter">${i?'B':'A'}</span>${esc(name)}</div>`;
  const keyStatus=i=>sample()?'Simulated key':c.slots[i].hasKey?'Key mounted':'Key missing';
  const info=d?`<div class="line"><h2>NeMo Guardrails</h2>${badge(c.nemo.phase,c.nemo.ready?'green dot':'amber')}</div>
    ${row('Service',c.nemo.name)}${row('Endpoint','/v1/checks')}${row('Phase','Input')}`:
    `<div class="line"><h2>GPT-OSS-20B</h2>${badge(c.modelPhase,c.modelOK?'green dot':'amber')}</div>
    ${row('Project','llm')}${row('Tenant',c.tenant)}${row('API keys',sample()?'Simulated pair':c.slots.filter(s=>s.hasKey).length+' of 2 mounted')}`;
  $('setup').innerHTML=`<div class="panel">${info}</div>
   <div class="panel"><h3>${d?'Check profiles':'Subscription keys'}</h3>
   ${labels(c,mode).map((name,i)=>title(i,name)+(d?
    `<div class="flow">${['default-pii',...(i?['default-injection']:[])].map(x=>`<span>${icon('check')}${x}</span>`).join('')}</div>`:
    `<p class="smtext">${esc(c.slots[i].phase)} · ${keyStatus(i)}<br>${esc(checks(c.slots[i],c))}</p>`)).join('')}</div>
    <div class="panel last"><div class="explain">${icon('info')}<p>${d?'Direct checks run in NeMo. They skip model inference and MaaS policies.':sample()?'These example plans illustrate different guardrails. Live policies may differ.':'Verify the key assignments in MaaS. Two plans can have identical guardrails.'}</p></div>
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
  loading=true;enable();notice('');
  try{
    config=await api('/api/config');current=null;setup();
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
  busy=true;notice('');enable();
  try{
    const cases=suite?['safe','pii','injection']:[activePreset];
    for(const [i,key] of cases.entries()){
      if(disposed)return;
      current=null;if(suite)select(key);results();
      const prompt=$('prompt').value;
      $('run').textContent=suite?`Testing ${i+1}/3…`:'Testing…';
      const data=await api('/api/run',{method:'POST',headers:{'Content-Type':'application/json','X-Guardrail-Lab':'1'},body:JSON.stringify({prompt,mode})});
      config=data.config;current={...data,prompt,key};
      historyRows.unshift(current);historyRows.length=Math.min(historyRows.length,30);
      $('count').textContent=historyRows.length;setup();results();showHistory();showConfig();
      if(!isDirect()&&i<cases.length-1&&data.results.some(v=>['Error','Skipped'].includes(v.verdict))){
        notice('Stopped the suite because the gateway comparison was incomplete. Review both results.');break;
      }
      if(i<cases.length-1)await new Promise(r=>setTimeout(r,850));
    }
  }catch(e){if(!disposed)notice('Test interrupted. '+(e instanceof TypeError?'Check the connection and reload to renew your OpenShift session.':e.message))}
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
function showConfig(){
  const c=config;if(!c)return;
  const panel=(title,body)=>`<article class="card panel"><h2>${esc(title)}</h2>${body}</article>`;
  const external=c.external.some(x=>x.kind==='ExternalModel'&&x.tenant===c.tenant);
  $('config').innerHTML=`<div class="heading"><p>${sample()?'Sample configuration. No cluster resources are queried.':'Read-only snapshot of the named resources. Use refresh to check for changes.'}</p></div>
    ${external?'<div class="notice">External model references found on the default tenant. Attaching a guardrail here can disrupt external requests on OpenShift AI 3.6. This app makes no attachments.</div>':''}
    <div class="pair config-grid">
    ${c.slots.map((s,i)=>panel((i?'B':'A')+' · '+s.name,row('Subscription',s.phase)+row('API key',sample()?'Simulated':s.hasKey?'Mounted':'Absent or stale')+row('Target model',s.modelMatch?'Matched':'Unconfirmed')+
      row('Preflight',s.issue||(pairReady(c)?'Ready to test':'Waiting for other subscription'))+row('Token limits',s.limits.map(l=>l.limit+' / '+l.window).join(', ')||'Unspecified')+
      (s.bindings.length?s.bindings.map(b=>row(b.scope,b.policy+' · '+(b.checks.join(', ')||'See policy'))).join(''):row('Bindings',c.scopeIssues.length?'Unknown':'None seen'))+json('Selected subscription fields',s))).join('')}
    ${panel('MaaS gateway',row('Tenant',c.tenant)+row('Gateway',c.gateway)+row('Model',c.model)+row('Status',c.modelPhase)+row('Resolved tenant',c.resolved)+row('API translation',c.apiTranslation)+json('Named external references',c.external))}
    ${panel('Direct NeMo diagnostics',row('Project',c.namespace)+row('Service',c.nemo.name)+row('Status',c.nemo.phase)+row('API','POST /v1/checks')+
      c.nemo.configs.map(x=>row(x.name,x.configMaps.join(', '))).join('')+json('Provider configuration',c.nemo)+(c.nemo.bundles||[]).map(b=>json(b.name+' · fingerprint and recognized settings',b)).join(''))}
    ${panel('Native policy',row('AIGuardrail',c.policy.name)+row('Acceptance',c.policy.state)+row('Provider',c.policy.provider)+row('oss-nemo',c.policy.providerPhase)+json('Policy checks',c.policy.checks))}
    ${panel('Reading this snapshot',`<p>The gateway sends the same prompt with each subscription key. Verify the key assignments in MaaS. Direct NeMo runs separate diagnostic checks without model inference.</p><p>Only the named resources are queried. An absent attachment or unreadable object cannot rule out other policies. The UI never edits the default tenant.</p>${c.scopeIssues.map(m=>`<p>${esc(m)}</p>`).join('')}`)}
    </div>`;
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
    current=historyRows[Number(b.dataset.old)];mode=current.mode;$('prompt').value=current.prompt;select(current.key,false);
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
for(const id of ['direct','gateway'])$(id).onclick=()=>{if(id!==mode){mode=id;current=null;setup();results();notice('')}};
$('run').onclick=()=>start(false);$('suite').onclick=()=>start(true);
$('refresh').onclick=()=>refresh(!config);refresh(true);
// Poll readiness without submitting any prompts. Stop polling once the service is ready.
let timer;
if(typeof setInterval==='function')timer=setInterval(()=>{
  if(!document.hidden&&!$('lab').hidden&&config&&!sample()&&!busy&&!loading&&!current&&(isDirect()?!config.nemo.ready:!config.modelOK)&&
    ['Pending','Starting','Initializing','Unknown','Progressing','NotReady'].includes(isDirect()?config.nemo.phase:config.modelPhase))refresh();
},15000);
return ()=>{disposed=true;if(timer)clearInterval(timer)};
}
if(typeof module==='object'&&module.exports)module.exports=mountLab;
else mountLab(document,window,fetch);
