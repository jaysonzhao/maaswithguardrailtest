'use strict';
const fs=require('node:fs'),https=require('node:https'),http=require('node:http'),path=require('node:path');
const {createHash}=require('node:crypto');
const {TENANT,MODEL,NS,presets,system,describePolicy,settings,direct,discover,gateway}=require('./core');
const sample=process.argv.includes('--sample');
const env=process.env, SA='/var/run/secrets/kubernetes.io/serviceaccount/';
const plans=[env.PLAN_A||'gpt-oss-20b-free',env.PLAN_B||'gpt-oss-20b-premium'];
const host=env.MAAS_HOST||'';
const read=p=>{try{return fs.readFileSync(p,'utf8').trim()}catch{return ''}};
const assets={'/':['index.html','text/html'],'/ui.js':['ui.js','text/javascript'],'/style.css':['style.css','text/css'],'/shield.svg':['shield.svg','image/svg+xml']};
function send(hostname,url,token,body,ca,timeout=10000) {
  if(!hostname||!token||ca==='')return Promise.resolve({code:0,ms:0});
  return new Promise(resolve=>{
    const start=Date.now(),data=body?Buffer.from(JSON.stringify(body)):null;
    let done=false,timer;
    function finish(code=0,body=null) {if(!done){done=true;clearTimeout(timer);resolve({code,body,ms:Date.now()-start})}}
    const req=https.request({hostname,path:url,port:443,method:body?'POST':'GET',ca,rejectUnauthorized:true,
      agent:false,headers:{Authorization:'Bearer '+token,Accept:'application/json',
        ...(data?{'Content-Type':'application/json','Content-Length':data.length}:{})}},res=>{
      const chunks=[];let total=0;
      res.on('data',b=>{total+=b.length;if(total>1024*1024){finish();res.destroy()}else chunks.push(b)});
      res.on('error',()=>finish());
      res.on('end',()=>{
        let result=Buffer.concat(chunks).toString('utf8');
        try{result=JSON.parse(result)}catch{}
        finish(res.statusCode,result);
      });
    });
    timer=setTimeout(()=>{finish();req.destroy()},timeout);
    req.on('error',()=>finish());req.end(data);
  });
}
function describeBundle(name,data){
  const payload=JSON.stringify(Object.keys(data).sort().map(k=>[k,data[k]]));
  const yaml=String(data['config.yaml']||data['config.yml']||'');
  const tokens=['EMAIL_ADDRESS','PHONE_NUMBER','CREDIT_CARD','US_SSN','PERSON','LOCATION','DATE_TIME',
    'mask sensitive data on input','mask sensitive data on output','detect sensitive data on input',
    'sensitive_data_detection','prompt-injection','prompt_injection','injection_detection','regex check input'];
  return {name,files:Object.keys(data).length,sha256:createHash('sha256').update(payload).digest('hex'),
    mentions:tokens.filter(s=>yaml.includes(s))};
}
function mountedKeys() {
  // Pin the projected Secret directory for this read. A rotation can remove
  // an old file, in which case the pair is incomplete and inference is skipped.
  let keyDir='/var/run/maas';
  try{keyDir=fs.realpathSync(keyDir+'/..data')}catch{}
  return ['a','b'].map((slot,i)=>{
    const value=read(keyDir+'/'+slot);
    return read(keyDir+'/plan-'+slot)===plans[i] && /^sk-oai-[!-~]+$/.test(value)?value:'';
  });
}
async function live(pageKeys) {
  const token=read(SA+'token'),ca=read(SA+'ca.crt');
  // A page pair belongs only to this request. Never read a mounted key to fill a slot.
  const keys=pageKeys===undefined?mountedKeys():pageKeys;
  const versions=JSON.parse(env.API_VERSIONS||'{}');
  const maas='maas.opendatahub.io',nemo='trustyai.opendatahub.io';
  const res={
    tenant:[maas,'aitenants','ai-tenants',TENANT], config:[maas,'maastenantconfigs',TENANT,'default-tenant'],
    ref:[maas,'maasmodelrefs','llm',MODEL],nemo:[nemo,'nemoguardrails',NS,'lab-nemo'],
    external0:[maas,'maasmodelrefs','ng-maas-privacy','guard-privacy'],
    external1:[maas,'maasmodelrefs','ng-maas-ticket','guard-ticket'],
    plan0:[maas,'maassubscriptions',TENANT,plans[0]],plan1:[maas,'maassubscriptions',TENANT,plans[1]],
    provider:[nemo,'nemoguardrails',TENANT,'oss-nemo'],policy:['aigateway.opendatahub.io','aiguardrails',TENANT,'oss-checks']
  };
  const readNamed=async(group,type,ns,name)=>{
    const version=versions[type]||'v1alpha1';
    const r=await send('kubernetes.default.svc',`/apis/${group}/${version}/namespaces/${ns}/${type}/${name}`,token,null,ca,6000);
    return r.code===200&&r.body?.metadata?.name===name?r.body:{issue:({403:'No read access',404:'Not found'})[r.code]||'Unavailable'};
  };
  const reads=await Promise.all(Object.entries(res).map(async([key,parts])=>[key,await readNamed(...parts)]));
  const objects=Object.fromEntries(reads);
  const config=settings(objects,keys,plans,host);
  // Follow only the selected scopes, using exact names and fixed namespaces. No list permissions.
  const refs=new Map();
  for(const b of config.slots.flatMap(s=>s.bindings)){
    const ns=b.namespace||TENANT, name=b.policy;
    if((ns!==TENANT&&ns!=='llm')||(ns===TENANT&&name==='oss-checks'))continue;
    if(typeof name==='string'&&name.length<=253&&/^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$/.test(name))refs.set(ns+'/'+name,[ns,name]);
  }
  const more=await Promise.all([...refs.values()].slice(0,24).map(async([ns,name])=>{
    const data=await readNamed('aigateway.opendatahub.io','aiguardrails',ns,name);
    return describePolicy(ns,name,data,objects.provider);
  }));
  config.policies=[config.policy,...more];
  config.keySource=pageKeys===undefined?'mounted':'page';
  // Publish fingerprints and recognized tokens only, never ConfigMap contents.
  config.nemo.bundles=await Promise.all(['lab-default-pii','lab-default-injection'].map(async name=>{
    const r=await send('kubernetes.default.svc','/api/v1/namespaces/'+NS+'/configmaps/'+name,token,null,ca,6000);
    if(r.code!==200||!r.body?.data)return {name,state:'Unreadable'};
    return describeBundle(name,r.body.data);
  }));
  const request=(key,url,body)=>send(host,url,key,body,read('/var/run/maas-ca/ca.crt')||undefined,body?110000:12000);
  const run=async(mode,prompt)=>{
    if(mode==='direct'){
      if(!config.nemo.ready)return ['a','b'].map(()=>({stage:'Preflight',verdict:'Skipped',detail:'Check lab-nemo configuration and readiness.'}));
      return direct(prompt,b=>send('lab-nemo.'+NS+'.svc','/v1/checks',token,b,read('/var/run/nemo-ca/service-ca.crt'),45000));
    }
    return gateway(prompt,config,keys,request);
  };
  return {config,run,check:()=>discover(config,keys,request)};
}
const readState=sample?require('./sample'):live;
function reply(res,status,data,type='application/json'){
  res.writeHead(status,{'Content-Type':type+'; charset=utf-8','Cache-Control':'no-store',
    'Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY',
    'Cross-Origin-Resource-Policy':'same-origin','Content-Security-Policy':"default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"});
  res.end(type==='application/json'?JSON.stringify(data):data);
}
// The router can reach only the TLS proxy. The proxy forwards authenticated
// requests over loopback, preserving the public host. Never trust X-Forwarded-Host.
function trustedOrigin(req,routeHost) {
  const h=req.headers;
  if(!['127.0.0.1','::1','::ffff:127.0.0.1'].includes(req.socket.remoteAddress))return null;
  const local=/^(127\.0\.0\.1|localhost)(:\d{1,5})?$/.test(h.host||'');
  const viaProxy=!!routeHost && (h.host===routeHost||h.host===routeHost+':443') &&
    !!h['x-forwarded-user']?.trim();
  const origin=local?'http://'+h.host:viaProxy?'https://'+routeHost:null;
  if(!origin || (h.origin && h.origin!==origin))return null;
  if(h['sec-fetch-site']==='cross-site' && (req.method!=='GET'||req.url!=='/'||!viaProxy))return null;
  return origin;
}
let busy=false,last=0;
async function serve(req,res){
  const {url,method,headers:h}=req;
  if(url==='/healthz')return reply(res,200,{ok:true});
  const origin=trustedOrigin(req,sample?'':env.LAB_ROUTE_HOST);
  if(!origin)return reply(res,403,{error:'Open the configured OpenShift Route or use a local port-forward.'});
  if(method==='GET'&&Object.hasOwn(assets,url)){
    const [file,type]=assets[url];return reply(res,200,fs.readFileSync(path.join(__dirname,file)),type);
  }
  if(method==='POST'&&h.origin!==origin)return reply(res,403,{error:'Use the test form on this origin.'});
  return api(req,res,url);
}
async function api(req,res,url){
  const {method,headers:h}=req;
  if(method==='GET'&&url==='/api/config')return reply(res,200,(await readState()).config);
  const checking=url==='/api/keys/check';
  if(method!=='POST'||(!checking&&url!=='/api/run'))return reply(res,404,{error:'Unknown endpoint.'});
  if((h['content-type']||'').split(';')[0].trim().toLowerCase()!=='application/json'||h['x-guardrail-lab']!=='1')
    return reply(res,403,{error:'Use the test form on this origin.'});
  let buf='';
  req.setEncoding('utf8');
  for await(const b of req){buf+=b;if(buf.length>16000)return reply(res,413,{error:'Request too large.'})}
  let args;
  try{args=JSON.parse(buf)}catch{}
  const fields=checking?['keys','plans','gateway']:['prompt','mode','keys','plans','gateway'];
  if(!args||typeof args!=='object'||Array.isArray(args)||Object.keys(args).some(k=>!fields.includes(k)))
    return reply(res,400,{error:'Invalid request fields.'});
  if(!checking&&(!['direct','gateway'].includes(args.mode)||typeof args.prompt!=='string'||
    !args.prompt.trim()||args.prompt.length>2000||/sk-oai-|Bearer\s+\S+|eyJ[\w-]{10,}\.[\w.-]+/i.test(args.prompt)))
    return reply(res,400,{error:'Use a synthetic prompt of 1–2,000 characters without credentials.'});
  if(checking||Object.hasOwn(args,'keys')||Object.hasOwn(args,'plans')||Object.hasOwn(args,'gateway')){
    if(sample||(!checking&&args.mode!=='gateway'))
      return reply(res,400,{error:'Page keys are available only for the live MaaS gateway.'});
    // Only compare the observed gateway with our fixed host. Never route to a client-provided destination.
    if(!host||args.gateway!==host)return reply(res,400,{error:'Refresh the page and verify the configured gateway.'});
    if(!Array.isArray(args.plans)||args.plans.length!==2||plans[0]===plans[1]||plans.some((plan,i)=>args.plans[i]!==plan))
      return reply(res,400,{error:'Refresh the page and verify the configured subscriptions in A and B order.'});
    if(!Array.isArray(args.keys)||args.keys.length!==2||args.keys[0]===args.keys[1]||
      !args.keys.every(k=>typeof k==='string'&&k.length<=512&&/^sk-oai-[!-~]+$/.test(k)))
      return reply(res,400,{error:'Enter two distinct, valid MaaS API keys.'});
  }
  if(busy||(!checking&&!sample&&Date.now()-last<700))return reply(res,429,{error:'Another run is active or just started. Try again shortly.'});
  busy=true;
  if(!checking)last=Date.now();
  try{
    const {config,run,check}=await readState(args.keys);
    if(checking)return reply(res,200,await check());
    const results=await run(args.mode,args.prompt);
    reply(res,200,{config,results,mode:args.mode,at:new Date().toISOString(),
      system:args.mode==='gateway'&&args.prompt===presets.injection?system:undefined});
  }finally{busy=false}
}
if(require.main===module){
  if(!sample&&env.CONSOLE_PLUGIN==='true'){
    require('./plugin-server').startPlugin({send,reply,api,ca:read(SA+'ca.crt')});
  }
  const port=Number(env.PORT||8080);
  const server=http.createServer({requestTimeout:15000,headersTimeout:10000},(req,res)=>{
    serve(req,res).catch(()=>{if(!res.headersSent)reply(res,500,{error:'Internal error. Verify the pod configuration.'});else res.destroy()});
  });
  server.listen(port,sample?'127.0.0.1':'0.0.0.0',()=>console.log('Guardrail Lab • '+(sample?'sample only':'live')+' • port '+port));
}
module.exports={serve,live,describeBundle,trustedOrigin};
