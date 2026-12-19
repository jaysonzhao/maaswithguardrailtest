'use strict';
// Exercise the generated offline UI with an in-memory DOM adapter. No browser or cluster is required.
const {test}=require('node:test'),assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process'),vm=require('node:vm');
const {presets}=require('../assets/app/core');
const html=execFileSync(process.execPath,[require.resolve('./preview')],{encoding:'utf8'});
function loadUI(handler){
  const nodes={},attributes={};
  function node(k){
    return nodes[k]??={dataset:{},aria:{},classList:{toggle(){}},insertAdjacentHTML(){},setAttribute(k,v){this.aria[k]=String(v)},focus(){},
      value:'',innerHTML:'',textContent:''};
  }
  for(const m of html.split('<script>')[0].matchAll(/<[^>]+>/g)){
    const k=m[0].match(/id="([^"]+)"/)?.[1]||'i'+m.index,v=node(k);
    for(const a of m[0].matchAll(/data-(\w+)="([^"]+)"/g)){
      v.dataset[a[1]]=a[2];(attributes[a[1]]??=[]).push(v);
    }
  }
  const document={getElementById:node,querySelectorAll:s=>attributes[s.match(/data-(\w+)/)?.[1]]||[]};
  const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
  if(handler)nodes.cleanup=require('../assets/app/ui')(document,{scrollTo(){}},handler);
  else vm.runInNewContext(script,{document,window:{scrollTo(){}},setTimeout:fn=>setImmediate(fn),AbortSignal,console});
  return {node,attributes};
}
test('Each displayed card runs once on a single click in both paths',async()=>{
  const {node,attributes}=loadUI();
  await new Promise(r=>setImmediate(r));
  assert.equal(node('source').textContent,'Sample data');
  assert.equal(attributes.preset.length,3);
  assert.equal(node('gateway').aria['aria-pressed'],'true');
  assert.equal(node('direct').aria['aria-pressed'],'false');
  assert.match(node('results').innerHTML,/oss-pii-only[\s\S]*Completed[\s\S]*oss-protected[\s\S]*Blocked/);
  let n=Number(node('count').textContent);
  for(const mode of ['direct','gateway']){
    node(mode).onclick();
    for(const button of attributes.preset){
      const key=button.dataset.preset;
      assert.equal(node('example-'+key).textContent,presets[key]);
      assert.equal(button.disabled,false);
      const inFlight=button.onclick();
      assert.equal(button.disabled,true);
      await button.onclick();await inFlight;
      assert.equal(node('count').textContent,++n);
      assert.equal(node('prompt').value,presets[key]);
      const v=key==='pii'?'&lt;EMAIL_ADDRESS&gt;':key==='injection'?'Blocked':mode==='direct'?'Passed':'Completed';
      assert.ok(node('results').innerHTML.includes(v),key+' '+mode);
    }
  }
  await node('suite').onclick();assert.equal(node('count').textContent,n+3);
  node('custom').onclick();assert.equal(node('prompt').value,'');
  node('prompt').value='<img src="x" onerror="bad()">';node('prompt').oninput();
  await node('run').onclick();
  assert.match(node('results').innerHTML,/&lt;img/);
  assert.doesNotMatch(node('results').innerHTML,/<img/);
  attributes.view[1].onclick();assert.match(node('config').innerHTML,/oss-protected/);
  attributes.view[2].onclick();assert.match(node('history').innerHTML,/Prompt injection/);
  node('clear').onclick();assert.equal(node('count').textContent,'0');
});

test('Tabs support arrows, wrap, Home and End while preserving the current comparison',async()=>{
  const {node,attributes}=loadUI();
  await new Promise(r=>setImmediate(r));
  const tabs=attributes.view;
  assert.deepEqual(tabs.map(t=>t.dataset.view),['lab','config','history']);
  const press=(i,key,target)=>{
    let stopped=false;
    tabs[i].onkeydown({key,preventDefault(){stopped=true}});
    assert.ok(stopped);
    tabs.forEach((b,j)=>{
      assert.equal(b.aria['aria-selected'],String(j===target));
      assert.equal(b.tabIndex,j===target?0:-1);
      assert.equal(node(b.dataset.view).hidden,j!==target);
    });
  };
  press(0,'ArrowLeft',2);press(2,'ArrowRight',0);press(0,'End',2);
  assert.match(node('history').innerHTML,/<table>/);
  assert.match(node('history').innerHTML,/Result A/);
  press(2,'Home',0);press(0,'ArrowRight',1);press(1,'ArrowRight',2);
  assert.equal(Number(node('count').textContent),1);
});
test('The preview has one page heading, linked tabs and the console light palette',()=>{
  const markup=html.split('<script>')[0];
  assert.equal((markup.match(/<h1>/g)||[]).length,1);
  assert.match(markup,/<h1>Guardrail Lab<\/h1>/);
  for(const id of ['lab','config','history']){
    assert.ok(markup.includes('aria-controls="'+id+'"'));
    assert.ok(markup.includes('aria-labelledby="tab-'+id+'"'));
  }
  assert.match(markup,/--pf-t--global--background--color--primary--default,#fff/);
  assert.match(markup,/--pf-t--global--background--color--secondary--default,#f2f2f2/);
  assert.match(markup,/connect-src 'none'/);
  assert.doesNotMatch(markup,/<iframe|<footer|class="brand"|<link rel="stylesheet"/);
});

test('live pages start in gateway mode, with no implicit run and no silent fallback',async()=>{
  const sample=await require('../assets/app/sample')(),calls=[];
  const cfg=structuredClone(sample.config);cfg.mode='live';cfg.nemo.ready=false;
  const {node,attributes}=loadUI(async(url,opts)=>{
    const input=opts?.body?JSON.parse(opts.body):null;
    calls.push([url,input]);
    return {ok:true,json:async()=>input?{config:cfg,...input,
      results:await sample.run(input.mode,input.prompt),at:new Date().toISOString()}:cfg};
  });
  try{
    await new Promise(r=>setImmediate(r));
    assert.deepEqual(calls,[['/api/config',null]]);
    assert.equal(node('gateway').aria['aria-pressed'],'true');
    assert.equal(node('source').textContent,'Live cluster');
    assert.equal(node('run').disabled,false);
    assert.equal(node('prompt').value,presets.safe);
    await attributes.preset[0].onclick();
    assert.deepEqual(calls[1],['/api/run',{prompt:presets.safe,mode:'gateway'}]);
    cfg.nemo.ready=true;cfg.slots[1].hasKey=false;cfg.slots[1].issue='Key missing or stale';
    await node('refresh').onclick();
    assert.equal(node('gateway').aria['aria-pressed'],'true');
    assert.equal(node('suite').disabled,true);
    assert.ok(attributes.preset.every(b=>b.disabled));
    assert.match(node('notice').textContent,/scripts\/keys.sh set/);
    await node('run').onclick();await attributes.preset[0].onclick();
    assert.equal(calls.length,3);
    node('direct').onclick();
    assert.equal(node('suite').disabled,false);
    await attributes.preset[0].onclick();
    assert.deepEqual(calls[3],['/api/run',{prompt:presets.safe,mode:'direct'}]);
    node('gateway').onclick();
    assert.equal(node('run').disabled,true);
  }finally{node('cleanup')()}
});
