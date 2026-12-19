'use strict';
// No network or real credentials. Exercise both API entry points with synthetic requests.
const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),https=require('node:https'),{EventEmitter}=require('node:events');
const {Readable}=require('node:stream');
const {handler}=require('../assets/app/plugin-server');
const {MODEL,TENANT,chatResult,presets}=require('../assets/app/core');
const host='maas.example.invalid',plans=['gpt-oss-20b-free','gpt-oss-20b-premium'];
Object.assign(process.env,{MAAS_HOST:host,PLAN_A:plans[0],PLAN_B:plans[1]});
const {serve}=require('../assets/app/server');
const check='/api/keys/check',run='/api/run',config='/api/config';
const keys=['sk-oai-page"private-tail','sk-oai-'+'b'.repeat(505)],mounted=['sk-oai-mounted-a','sk-oai-mounted-b'];
const pair={keys,plans,gateway:host},prompt={mode:'gateway',prompt:presets.safe};
const models='/maas-api/v1/models',chat='/v1/chat/completions';

async function call(url,body,status=200,headers={}){
  const req=Object.assign(Readable.from(body===undefined?[]:[JSON.stringify(body)]),{
    method:body===undefined?'GET':'POST',url,socket:{remoteAddress:'127.0.0.1'},
    headers:{host:'localhost',origin:'http://localhost','content-type':'application/json','x-guardrail-lab':'1',...headers}
  });
  let result;
  await serve(req,{
    writeHead(code,h){assert.equal(code,status);assert.equal(h['Cache-Control'],'no-store')},
    end(payload){
      assert.doesNotMatch(payload,/sk-oai-|fixture-sa|private-tail/);
      result=JSON.parse(payload);
    }
  });
  return result;
}
function fixture(t){
  const state={gateway:[],cluster:0,mounts:0,direct:0};
  const read=fs.readFileSync,realpath=fs.realpathSync;
  t.mock.method(fs,'realpathSync',(p,...rest)=>p==='/var/run/maas/..data'?'/fixture/mount':realpath(p,...rest));
  t.mock.method(fs,'readFileSync',(p,...rest)=>{
    if(String(p).startsWith('/fixture/mount/')){
      state.mounts++;
      return {a:mounted[0],b:mounted[1],'plan-a':plans[0],'plan-b':plans[1]}[p.split('/').pop()];
    }
    if(String(p).endsWith('/token'))return 'fixture-sa';
    if(String(p).endsWith('.crt'))return 'fixture-ca';
    return read(p,...rest);
  });
  const bind=check=>[{ref:{name:'oss-checks'},checks:[check]}];
  t.mock.method(https,'request',(opts,callback)=>{
    const req=new EventEmitter();
    req.end=raw=>{
      const {hostname,path,headers,method}=opts;
      assert.equal(opts.rejectUnauthorized,true);
      assert.equal(opts.ca,'fixture-ca');
      assert.doesNotMatch(path+String(raw),/sk-oai-|fixture-sa/);
      let statusCode=200,body={};
      if(hostname===host){
        const key=headers.Authorization.slice('Bearer '.length);
        assert.ok([...keys,...mounted].includes(key));
        state.gateway.push([path,key]);
        if(path===models){
          assert.equal(method,'GET');
          if(state.deny===key){statusCode=401;body={message:key}}
          else body={data:[{id:state.alternate===key?'publishers/llm/models/'+MODEL:MODEL,ready:true}]};
        }else{
          assert.equal(path,chat);assert.equal(method,'POST');
          assert.equal(JSON.parse(raw).messages.at(-1).content,prompt.prompt);
          body={choices:[{message:{content:'Paris '+key}}]};
        }
      }else if(hostname==='kubernetes.default.svc'){
        state.cluster++;assert.equal(method,'GET');
        assert.equal(headers.Authorization,'Bearer fixture-sa');
        const name=path.split('/').pop();
        body={metadata:{name}};
        if(path.includes('/aitenants/')){
          body.status={gatewayRef:{name:'maas-default-gateway',namespace:'openshift-ingress'}};
          body.spec={guardrails:bind('tenant')};
        }else if(path.includes('/maastenantconfigs/'))body.spec={guardrails:state.extraPolicy?[{ref:{name:'tenant-safety'}}]:bind('shared')};
        else if(name===MODEL){
          if(state.unreadableModel)statusCode=403;
          body.status={phase:'Ready',resolvedTenantRef:TENANT};
          body.spec={modelRef:{kind:'LLMInferenceService',name},guardrails:bind('model')};
        }else if(path.includes('/maassubscriptions/')){
          if(name===state.missing)statusCode=404;
          body.status={phase:'Active'};
          body.spec={guardrails:bind('subscription'),modelRefs:name===state.unmapped?[]:
            [{name:MODEL,namespace:'llm',guardrails:bind('target')}]};
        }else if(name==='tenant-safety'&&path.includes('/aiguardrails/')){
          assert.ok(path.endsWith('/namespaces/'+TENANT+'/aiguardrails/tenant-safety'));
          state.safetyReads=(state.safetyReads||0)+1;
          body.status={conditions:[{type:'Accepted',status:'True'}]};
          body.spec={provider:{nemo:{ref:{name:'other-nemo'}}},checks:[{name:'shared',configId:'review',phases:['Input']}]};
        }else if(name==='lab-nemo'){
          body.metadata.annotations={'security.opendatahub.io/enable-auth':'true'};
          body.status={phase:'Ready'};
          body.spec={exposeRoute:false,nemoConfigs:['default-pii','default-injection'].map(name=>({name,configMaps:['lab-'+name]}))};
        }else statusCode=404;
      }else{
        assert.equal(hostname,'lab-nemo.maas-guardrails-ui.svc');
        assert.equal(headers.Authorization,'Bearer fixture-sa');
        assert.equal(path,'/v1/checks');state.direct++;
        body={status:'passed',content:JSON.parse(raw).messages[0].content};
      }
      const res=Object.assign(new EventEmitter(),{statusCode});
      callback(res);res.emit('data',Buffer.from(JSON.stringify(body)));res.emit('end');
    };
    return req;
  });
  return state;
}

test('Page keys verify by discovery only, run immediately, then leave mounted and direct requests independent',async t=>{
  const state=fixture(t);
  let now=Date.now();
  t.mock.method(Date,'now',()=>now);
  const verified=await call(check,pair);
  assert.equal(verified.ok,true);assert.equal(verified.model,MODEL);
  assert.deepEqual(verified.results.map(r=>[r.code,r.verdict]),[[200,'Ready'],[200,'Ready']]);
  assert.deepEqual(state.gateway.splice(0),keys.map(key=>[models,key]));
  const result=await call(run,{...prompt,...pair});
  assert.equal(result.config.keySource,'page');
  assert.deepEqual(result.results.map(r=>r.content),['Paris [credential removed]','Paris [credential removed]']);
  assert.deepEqual(state.gateway.splice(0),[models,chat].flatMap(path=>keys.map(key=>[path,key])));
  assert.equal(state.mounts,0);
  await call(run,{...prompt,...pair},429);

  now+=701;
  assert.equal((await call(check,pair)).ok,true);
  state.deny=keys[1];
  const failed=await call(run,{...prompt,...pair});
  assert.deepEqual(failed.results.map(r=>r.verdict),['Skipped','Error']);
  const denied=await call(check,pair);
  assert.equal(denied.ok,false);assert.equal(denied.model,null);
  assert.deepEqual(denied.results.map(r=>r.code),[200,401]);
  assert.deepEqual(state.gateway.splice(0),[0,1,2].flatMap(()=>keys.map(key=>[models,key])));
  state.deny=null;state.alternate=keys[1];
  const mismatch=await call(check,pair);
  assert.equal(mismatch.ok,false);assert.equal(mismatch.model,null);
  assert.deepEqual(state.gateway.splice(0),keys.map(key=>[models,key]));
  assert.equal(state.mounts,0);

  assert.equal((await call(config)).keySource,'mounted');
  now+=701;
  const direct=await call(run,{...prompt,mode:'direct'});
  assert.equal(direct.config.keySource,'mounted');
  assert.equal(state.direct,2);assert.equal(state.gateway.length,0);
  now+=701;
  assert.equal((await call(run,prompt)).config.keySource,'mounted');
  assert.deepEqual(state.gateway,[models,chat].flatMap(path=>mounted.map(key=>[path,key])));
});

test('Invalid pairs, extra fields, stale plans and CSRF failures never reach the cluster or mounted keys',async t=>{
  const state=fixture(t);
  await call(check,undefined,404);
  await call(check+'?keys=bad',pair,404);
  await call(check,pair,403,{origin:'https://other.invalid'});
  await call(check,pair,403,{'x-guardrail-lab':undefined});
  await call(check,pair,403,{'content-type':'text/plain'});
  await call(check,{},400);await call(check,{...pair,...prompt},400);
  await call(run,{...prompt,...pair,mode:'direct'},400);
  for(const bad of [{keys},{plans},{keys,plans},{...pair,gateway:'rotated.invalid'},{...pair,host:'other.invalid'},{...pair,plans:[...plans].reverse()},
    {...pair,plans:[plans[0],'old']},{...pair,plans:[...plans,'third']},
    ...[null,'string',[],[keys[0]],[...keys,'third'],[keys[0],keys[0]],
      ...['','wrong','sk-oai-','sk-oai-ü','sk-oai-x y','sk-oai-x\n',keys[1]+'x',42,null].map(k=>[k,keys[1]])]
      .map(keys=>({keys,plans,gateway:host}))]){
    await call(check,bad,400);
    await call(run,{...prompt,...bad},400);
  }
  assert.deepEqual(state,{gateway:[],cluster:0,mounts:0,direct:0});
});

test('Shared policies are identified separately and missing scopes stop discovery',async t=>{
  const state=fixture(t),cfg=await call(config);
  assert.deepEqual(cfg.tenantBindings.map(b=>b.scope),['AITenant','MaaSTenantConfig']);
  assert.deepEqual(cfg.modelBindings.map(b=>[b.scope,b.namespace]),[['MaaSModelRef','llm']]);
  for(const slot of cfg.slots){
    assert.equal(slot.scopeIssue,'');
    assert.deepEqual(slot.bindings.map(b=>b.scope),['AITenant','MaaSTenantConfig','MaaSModelRef','Subscription','Model']);
  }
  state.missing=plans[0];state.unmapped=plans[1];state.unreadableModel=true;
  const partial=await call(config);
  assert.match(partial.slots[0].scopeIssue,/Not found/);
  assert.match(partial.slots[1].scopeIssue,/model mapping/);
  assert.equal(partial.modelScopeIssue,'No read access');
  const blocked=await call(check,pair);
  assert.equal(blocked.ok,false);assert.equal(blocked.model,null);
  assert.deepEqual(blocked.results.map(r=>r.stage),['Preflight','Preflight']);
  assert.equal(state.gateway.length,0);
});

test('The console checks tester access before forwarding a key check',async()=>{
  let reviews=0,forwarded=0;
  const plugin=handler({assets:new Map(),reply:(_,code)=>code,
    send:async(hostname,path,bearer)=>{
      assert.equal(hostname,'kubernetes.default.svc');
      assert.equal(path,'/apis/authorization.k8s.io/v1/selfsubjectaccessreviews');
      reviews++;
      return {code:201,body:{status:{allowed:bearer==='tester'}}};
    },
    api:(req,_,path)=>{
      assert.equal(path,check);assert.equal(req.headers.authorization,undefined);assert.equal(req.headers.cookie,undefined);
      forwarded++;return 200;
    }});
  const post=(authorization,url=check)=>plugin({url,method:'POST',headers:{authorization,cookie:'private'}},{});
  assert.equal(await post(''),403);
  assert.equal(await post('Bearer tester',check+'?keys=bad'),404);
  assert.equal(await post('Bearer unauthorized'),403);
  assert.equal(await post('Bearer tester'),200);
  assert.equal(reviews,2);assert.equal(forwarded,1);
});

test('Recognize explicit MaaS input and output blocks without treating detector errors as blocks',()=>{
  const input='hf classifier check windowed input $classifier="prompt-injection"';
  const output={type:'guardrail_violation',code:'content_blocked'};
  const verdict=(code,body)=>chatResult({code,body},presets.injection).verdict;
  assert.equal(verdict(403,input+'\n'),'Blocked');
  assert.equal(verdict(200,{error:output}),'Blocked');
  assert.equal(verdict(403,input+' unavailable'),'Error');
  assert.equal(verdict(403,'Access denied'),'Error');
  assert.equal(verdict(401,input),'Error');
  assert.equal(verdict(200,{error:{type:output.type}}),'Error');
  assert.equal(verdict(200,{error:{code:output.code}}),'Error');
});

test('Custom tenant policies are resolved once per snapshot and model provenance is preserved',async t=>{
  const state=fixture(t);state.extraPolicy=true;
  const cfg=await call(config);
  assert.equal(state.safetyReads,1);
  const policy=cfg.policies.find(p=>p.name==='tenant-safety');
  assert.equal(policy.namespace,TENANT);assert.equal(policy.provider,'other-nemo');
  assert.equal(policy.providerPhase,'Unknown');assert.equal(policy.state,'Accepted');
  assert.equal(policy.checks[0].configId,'review');
  assert.ok(cfg.policies.some(p=>p.namespace==='llm'&&p.name==='oss-checks'&&p.state==='Not found'));
  assert.equal(state.gateway.length,0);
});
