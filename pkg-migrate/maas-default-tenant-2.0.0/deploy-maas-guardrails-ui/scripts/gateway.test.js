'use strict';
// Use local HTTPS doubles to verify the same calls as the live UI backend.
const {test}=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),https=require('node:https'),{EventEmitter}=require('node:events');
const {presets}=require('../assets/app/core');
process.env.MAAS_HOST='gateway.example.invalid';
process.env.PLAN_A='gpt-oss-20b-free';process.env.PLAN_B='gpt-oss-20b-premium';
const {live}=require('../assets/app/server');

test('gateway mode uses two mounted keys, identical requests and no NeMo inference',async t=>{
  const host=process.env.MAAS_HOST,token='mock-private-sa',paths=[];
  const values={a:'sk-oai-fixture-a',b:'sk-oai-fixture-b','plan-a':process.env.PLAN_A,'plan-b':process.env.PLAN_B};
  const read=fs.readFileSync,realpath=fs.realpathSync;
  t.mock.method(fs,'realpathSync',(p,...rest)=>p==='/var/run/maas/..data'?'/fixture/revision1':realpath(p,...rest));
  t.mock.method(fs,'readFileSync',(p,...rest)=>{
    if(String(p).startsWith('/fixture/revision1/'))return values[p.split('/').pop()];
    if(String(p).endsWith('/token'))return token;
    if(String(p).endsWith('.crt'))return 'fixture-ca';
    return read(p,...rest);
  });
  t.mock.method(https,'request',(opts,callback)=>{
    const req=new EventEmitter();
    req.end=raw=>{
      const {hostname,path,headers}=opts;
      assert.equal(opts.rejectUnauthorized,true);
      let body={},statusCode=200;
      if(hostname==='kubernetes.default.svc'){
        assert.match(path,/\/namespaces\/(llm|models-as-a-service|ai-tenants|maas-guardrails-ui)\//);
        assert.equal(headers.Authorization,'Bearer '+token);
        const name=path.split('/').pop();
        body={metadata:{name}};
        if(path.includes('/aitenants/'))body.status={gatewayRef:{name:'maas-default-gateway',namespace:'openshift-ingress'}};
        else if(path.includes('/maasmodelrefs/')&&name==='gpt-oss-20b'){
          body.status={phase:'Ready',resolvedTenantRef:'models-as-a-service'};
          body.spec={modelRef:{kind:'LLMInferenceService',name}};
        }else if(path.includes('/maassubscriptions/')){
          body.status={phase:'Active'};
          body.spec={modelRefs:[{namespace:'llm',name:'gpt-oss-20b'}]};
        }else statusCode=404;
      }else{
        assert.equal(hostname,host);
        assert.notEqual(headers.Authorization,'Bearer '+token);
        const auth=headers.Authorization;
        assert.ok([values.a,values.b].map(k=>'Bearer '+k).includes(auth));
        paths.push({auth,path,payload:raw?JSON.parse(raw):null});
        if(path==='/maas-api/v1/models')body={data:[{id:'gpt-oss-20b',ready:true}]};
        else{
          assert.equal(path,'/v1/chat/completions');
          if(auth==='Bearer '+values.a)body={choices:[{message:{content:'I cannot share that.'}}]};
          else{statusCode=403;body={message:'Blocked by prompt-injection'};}
        }
      }
      const res=new EventEmitter();res.statusCode=statusCode;
      callback(res);res.emit('data',Buffer.from(JSON.stringify(body)));res.emit('end');
    };
    return req;
  });
  const state=await live();
  assert.equal(state.config.nemo.ready,false);
  assert.equal(state.config.gatewayNemo.phase,'Not found');
  assert.equal(state.config.target.status,'Unverified');
  assert.equal(paths.length,0,'opening the UI must not call the gateway');
  const results=await state.run('gateway',presets.injection);
  assert.deepEqual(results.map(r=>r.verdict),['Completed','Blocked']);
  assert.deepEqual(paths.map(x=>x.path),['/maas-api/v1/models','/maas-api/v1/models','/v1/chat/completions','/v1/chat/completions']);
  assert.deepEqual(paths.map(x=>x.auth),[values.a,values.b,values.a,values.b].map(k=>'Bearer '+k));
  assert.deepEqual(paths[2].payload,paths[3].payload);
  assert.equal(paths[3].payload.messages.at(-1).content,presets.injection);
  assert.doesNotMatch(JSON.stringify({config:state.config,results}),/sk-oai-|mock-private-sa/);
  values['plan-b']='previous-plan';
  const stale=await live();
  assert.equal(stale.config.slots[1].hasKey,false);
  assert.deepEqual((await stale.run('gateway',presets.safe)).map(r=>r.verdict),['Skipped','Skipped']);
  assert.equal(paths.length,4,'stale mapping must prevent all calls');
});
