'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),path=require('node:path');
const {handler,loadAssets}=require('../assets/app/plugin-server');
const assets=loadAssets(path.resolve(__dirname,'../assets/plugin-dist')+'/');
function harness(review){
  const accessed=[],calls=[];
  const serve=handler({assets,ca:'service-ca',send:async(...args)=>{calls.push(args);return review},
    reply:(_,code)=>code,api:(r,_,p)=>{accessed.push([r.headers,p]);return 200}});
  const request=(url,token='test-user',method='GET')=>({url,method,headers:{
    authorization:token?'Bearer '+token:'',cookie:'never-forward','x-forwarded-user':'untrusted'}});
  return {serve,request,calls,accessed};
}
test('The bundled console registration loads the React page and navigation extensions',async()=>{
  const {serve,request,calls}=harness();
  const manifest=JSON.parse(assets.get('/plugin-manifest.json'));
  assert.equal(manifest.name,'guardrail-lab');
  const page=manifest.extensions.find(e=>e.type==='console.page/route');
  const link=manifest.extensions.find(e=>e.type==='console.navigation/href');
  assert.equal(page.properties.path,'/guardrail-lab');
  assert.equal(link.properties.href,page.properties.path);
  assert.equal(link.properties.section,'home');
  assert.equal(page.properties.component.$codeRef,'Page.GuardrailLabPage');
  assert.ok(assets.size>=3);
  for(const [url,asset] of assets){
    let body,mime;
    await serve(request(url+'?hash=1',''),{writeHead(code,h){assert.equal(code,200);mime=h['Content-Type']},end(b){body=b}});
    assert.deepEqual(body,asset);
    if(url.endsWith('.js'))assert.match(mime,/javascript/);
  }
  assert.equal(await serve(request('/../server.js',''),{}),404);assert.equal(calls.length,0);
});
test('Console API denies missing, expired, disallowed or unverifiable identities',async()=>{
  for(const review of [{code:201,body:{status:{allowed:false}}},{code:403},{code:0},{code:200,body:{}}]){
    const {serve,request,accessed,calls}=harness(review);
    assert.equal(await serve(request('/api/config',''),{}),403);assert.equal(calls.length,0);
    assert.equal(await serve(request('/api/run','rejected','POST'),{}),403);
    assert.equal(accessed.length,0);
  }
});
test('Each console request uses only the caller bearer for its own permission check',async()=>{
  const {serve,request,accessed,calls}=harness({code:201,body:{status:{allowed:true}}});
  assert.equal(await serve(request('/api/config','alice'),{}),200);
  assert.equal(await serve(request('/api/run','bob','POST'),{}),200);
  assert.deepEqual(calls.map(c=>c[2]),['alice','bob']);
  for(const [server,url,,body,ca] of calls){
    assert.equal(server,'kubernetes.default.svc');assert.equal(ca,'service-ca');
    assert.equal(url,'/apis/authorization.k8s.io/v1/selfsubjectaccessreviews');
    assert.deepEqual(body.spec.resourceAttributes,{verb:'use',group:'',resource:'services',namespace:'maas-guardrails-ui',name:'guardrail-lab-console'});
  }
  assert.equal(accessed.length,2);
  for(const [headers] of accessed){assert.equal(headers.authorization,undefined);assert.equal(headers.cookie,undefined)}
});

test('The packaged page matches the source version and uses isolated console styling',()=>{
  const source=require('../assets/plugin/package.json');
  const manifest=JSON.parse(assets.get('/plugin-manifest.json'));
  assert.equal(manifest.version,source.version);
  assert.equal(manifest.version,source.consolePlugin.version);
  assert.deepEqual(manifest.extensions,require('../assets/plugin/console-extensions.json'));
  const chunks=[...assets.keys()].filter(k=>/^\/exposed-Page-[0-9a-f]+\.js$/.test(k));
  assert.equal(chunks.length,1);
  const entry=assets.get('/plugin-entry.js').toString();
  assert.ok(entry.includes(chunks[0].split('-').pop().split('.')[0]));
  const chunk=assets.get(chunks[0]).toString();
  for(const part of ['pf-v6-c-page__main-section','--pf-t--global--font--family--body',
    'attachShadow','DocumentTitle','/api/proxy/plugin/guardrail-lab/lab','@container guardrails','role="tablist"'])
    assert.ok(chunk.includes(part),part);
  assert.doesNotMatch(chunk,/<iframe|<footer|class="brand"/);
});
