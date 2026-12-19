'use strict';
const {test}=require('node:test'), assert=require('node:assert/strict'),http=require('node:http');
const {serve,describeBundle}=require('../assets/app/server');
const {presets}=require('../assets/app/core');
const fs=require('node:fs'),https=require('node:https'),{EventEmitter}=require('node:events');
test('Configuration preview is an allowlist of terms, never raw YAML',()=>{
  const sample=describeBundle('lab-default-pii',{'config.yaml':'- EMAIL_ADDRESS\nkey: do-not-publish'});
  assert.deepEqual(sample.mentions,['EMAIL_ADDRESS']);
  assert.doesNotMatch(JSON.stringify(sample),/do-not-publish/);
});
test('HTTP controls and simulated live services',async t=>{
  // These stand-ins are active only for this test. No OpenShift login or external connections.
  const server=http.createServer(serve);
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  t.after(()=>server.close());
  const root='http://127.0.0.1:'+server.address().port;
  const post=(body,origin=root)=>fetch(root+'/api/run',{method:'POST',headers:{Origin:origin,
    'Content-Type':'application/json','X-Guardrail-Lab':'1'},body:JSON.stringify(body)});
  assert.equal((await fetch(root+'/')).status,200);
  assert.equal((await fetch(root+'/core.js')).status,404);
  assert.equal((await fetch(root+'/api/config',{headers:{Origin:'http://example.com'}})).status,403);
  assert.equal((await post({},'http://example.com')).status,403);
  assert.equal((await post({mode:'direct',prompt:'hello',url:'https://example.org'})).status,400);
  assert.equal((await post({mode:'direct',prompt:'sk-oai-1234567'})).status,400);
  assert.equal((await post({mode:'direct',prompt:'x'.repeat(2001)})).status,400);
  const saved=fs.readFileSync;
  t.mock.method(fs,'readFileSync',function(p,...args){
    if(String(p).endsWith('/token'))return 'test-service-token';
    if(String(p).endsWith('.crt'))return 'TEST-CA';
    if(String(p).includes('/var/run/maas/'))return '';
    return saved.call(this,p,...args);
  });
  const calls=[];
  t.mock.method(https,'request',(options,cb)=>{
    const req=new EventEmitter();
    req.end=data=>{
      calls.push(options.hostname);
      assert.ok(options.rejectUnauthorized);assert.equal(options.ca,'TEST-CA');
      assert.equal(options.headers.Authorization,'Bearer test-service-token');
      let body=null;
      if(options.hostname==='kubernetes.default.svc'){
        if(options.path.endsWith('/lab-nemo'))body={metadata:{name:'lab-nemo',annotations:{'security.opendatahub.io/enable-auth':'true'}},
          status:{phase:'Ready'},spec:{exposeRoute:false,nemoConfigs:['default-pii','default-injection'].map(name=>({name,configMaps:['lab-'+name]}))}};
      }else{
        assert.equal(options.hostname,'lab-nemo.maas-guardrails-ui.svc');
        assert.equal(options.path,'/v1/checks');
        const r=JSON.parse(data);
        body=r.guardrails.config_id==='default-pii'?{status:'passed',content:r.messages[0].content}:{status:'blocked',rail:'prompt-injection'};
      }
      const res=new EventEmitter();res.statusCode=body?200:404;
      cb(res);res.emit('data',Buffer.from(JSON.stringify(body)));res.emit('end');
    };
    return req;
  });
  const result=await (await post({mode:'direct',prompt:presets.injection})).json();
  assert.deepEqual(result.results.map(x=>x.verdict),['Passed','Blocked']);
  assert.equal(result.config.mode,'live');assert.equal(result.config.modelOK,false);
  assert.equal(result.config.gatewayNemo.phase,'Not found');
  assert.equal(result.config.target.status,'Unverified');
  assert.equal(calls.filter(x=>x.startsWith('lab-nemo.')).length,2);
  assert.doesNotMatch(JSON.stringify(result),/test-service-token|TEST-CA/);
});
