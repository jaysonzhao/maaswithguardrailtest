'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {trustedOrigin,serve}=require('../assets/app/server');
const host='guardrail-lab.apps.demo.example',origin='https://'+host;
function req(headers={},ip='127.0.0.1'){
  return {socket:{remoteAddress:ip},headers:{host,origin,'x-forwarded-user':'demo',...headers},method:'POST',url:'/api/run'};
}
test('Only a same-origin HTTPS Route via the loopback proxy or a local port-forward is accepted',()=>{
  assert.equal(trustedOrigin(req(),host),origin);
  assert.equal(trustedOrigin(req({host:host+':443'}),host),origin);
  assert.equal(trustedOrigin(req({host:'127.0.0.1:8181',origin:'http://127.0.0.1:8181'}),host),'http://127.0.0.1:8181');
  assert.equal(trustedOrigin(req(),''),null);
  assert.equal(trustedOrigin(req({},'10.128.0.4'),host),null);
  for(const headers of [{host:'attacker.example'},{origin:'http://'+host},{origin:'https://other.example'},
     {'sec-fetch-site':'cross-site'},{'x-forwarded-user':''},{'x-forwarded-user':'  '}]){
    assert.equal(trustedOrigin(req(headers),host),null);
  }
});
test('Only the initial browser navigation is permitted after a cross-site login',()=>{
  const r=req({origin:undefined,'sec-fetch-site':'cross-site'});
  r.method='GET';r.url='/';assert.equal(trustedOrigin(r,host),origin);
  r.url='/api/config';assert.equal(trustedOrigin(r,host),null);
});
test('The HTTP handler serves the Route and checks both Origin and the custom form header',async t=>{
  const value=process.env.LAB_ROUTE_HOST;process.env.LAB_ROUTE_HOST=host;
  t.after(()=>{if(value===undefined)delete process.env.LAB_ROUTE_HOST;else process.env.LAB_ROUTE_HOST=value});
  const send=async r=>{
    let status=0;
    const response={writeHead(n){status=n},end(){}};
    r.setEncoding=()=>{};r[Symbol.asyncIterator]=async function*(){yield '{}'};
    await serve(r,response);return status;
  };
  const page=req({origin:undefined});page.method='GET';page.url='/';
  assert.equal(await send(page),200);
  const valid={'x-guardrail-lab':'1','content-type':'application/json'};
  assert.equal(await send(req(valid)),400); // Empty JSON reached schema validation.
  assert.equal(await send(req({...valid,origin:undefined})),403);
  assert.equal(await send(req({...valid,'x-guardrail-lab':undefined})),403);
  assert.equal(await send(req({...valid,origin:'https://other.example'})),403);
});
