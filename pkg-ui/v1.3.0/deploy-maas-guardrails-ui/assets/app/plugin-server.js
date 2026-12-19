'use strict';
const fs=require('node:fs'),https=require('node:https');
const certPath='/var/run/lab-tls/', assetsPath='/opt/console-plugin/';
const filePattern=/^\/(plugin-manifest\.json|[A-Za-z0-9_-][A-Za-z0-9_.-]*\.js(?:\.LICENSE\.txt)?)$/;
function loadAssets(dir=assetsPath) {
  const assets=new Map();
  for(const file of fs.readdirSync(dir)){
    if(!filePattern.test('/'+file))continue;
    assets.set('/'+file,fs.readFileSync(dir+file));
  }
  const manifest=JSON.parse(assets.get('/plugin-manifest.json').toString('utf8'));
  if((manifest.name??manifest.metadata?.name)!=='guardrail-lab'||!assets.has('/plugin-entry.js'))throw Error('Invalid console bundle.');
  return assets;
}
function handler({assets,send,reply,api,ca}){
  return async function pluginRequest(req,res){
    const path=req.url.split('?')[0],method=req.method;
    if((method==='GET'||method==='HEAD')&&assets.has(path)){
      const data=assets.get(path);
      const type=path.endsWith('.js')?'application/javascript':path.endsWith('.json')?'application/json':'text/plain';
      res.writeHead(200,{'Content-Type':type+'; charset=utf-8','Content-Length':data.length,
        'X-Content-Type-Options':'nosniff','Cache-Control':'no-store'});
      return res.end(method==='HEAD'?undefined:data);
    }
    if(!((method==='GET'&&path==='/api/config')||(method==='POST'&&['/api/run','/api/keys/check'].includes(req.url))))
      return reply(res,404,{error:'Unknown plugin endpoint.'});
    const auth=/^Bearer ([^\s,]+)$/i.exec(req.headers.authorization||'');
    if(!auth)return reply(res,403,{error:'Open this page in the authenticated OpenShift console.'});
    // The console supplies the signed-in user's bearer. Use it exclusively for SSAR.
    const decision=await send('kubernetes.default.svc','/apis/authorization.k8s.io/v1/selfsubjectaccessreviews',auth[1],{
      apiVersion:'authorization.k8s.io/v1',kind:'SelfSubjectAccessReview',
      spec:{resourceAttributes:{namespace:'maas-guardrails-ui',verb:'use',group:'',resource:'services',name:'guardrail-lab-console'}}
    },ca,8000);
    if(![200,201].includes(decision.code)||decision.body?.status?.allowed!==true||decision.body?.status?.denied===true)
      return reply(res,403,{error:'Guardrail Lab tester access required.'});
    delete req.headers.authorization;
    delete req.headers.cookie;
    return api(req,res,path);
  };
}
function startPlugin({send,reply,api,ca}){
  const handle=handler({assets:loadAssets(),send,reply,api,ca});
  const tls=()=>({key:fs.readFileSync(certPath+'tls.key'),cert:fs.readFileSync(certPath+'tls.crt')});
  const server=https.createServer({...tls(),minVersion:'TLSv1.2',requestTimeout:15000,headersTimeout:10000},(req,res)=>{
    handle(req,res).catch(()=>{if(!res.headersSent)reply(res,500,{error:'Plugin service unavailable.'});else res.destroy()});
  });
  server.listen(9443,'0.0.0.0');
  // Kubelet rotates mounted service certificates by replacing the ..data symlink.
  fs.watchFile(certPath+'tls.crt',{interval:30000,persistent:false},()=>{
    try{server.setSecureContext(tls())}catch{console.error('Cannot reload the console service certificate. Check the TLS mount.')}
  });
}
module.exports={startPlugin,handler,loadAssets};
