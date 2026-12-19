'use strict';
// Local-only deterministic fixtures. No cluster reads, inference or real checks.
const {TENANT,MODEL,DEMO_PLANS,presets,settings,direct,gateway}=require('./core');
module.exports=async function sample(){
  const ready={phase:'Ready'}, bind=check=>[{ref:{name:'oss-checks'},checks:[check]}];
  const plans=DEMO_PLANS;
  const plan=i=>({status:{phase:'Active'},spec:{modelRefs:[{name:MODEL,namespace:'llm',tokenRateLimits:[{limit:30000,window:'1m'}],
    guardrails:i?bind('prompt-injection'):[]}]}});
  const objects={
    tenant:{status:{gatewayRef:{name:'maas-default-gateway',namespace:'openshift-ingress'}},spec:{guardrails:bind('pii')}},
    config:{spec:{apiTranslation:{enabled:true}}},ref:{status:{...ready,resolvedTenantRef:TENANT},spec:{modelRef:{kind:'LLMInferenceService',name:MODEL}}},
    provider:{status:ready,spec:{aiGatewayMode:true,nemoConfigs:['default-pii','default-injection'].map(name=>({name,
      configMaps:['trustyai-service-operator-nemo-guardrails-'+name]}))}},
    policy:{status:{conditions:[{type:'Accepted',status:'True'}]},spec:{provider:{nemo:{ref:{name:'oss-nemo'}},},
      checks:[{name:'pii',configId:'default-pii',phases:['Input']},{name:'prompt-injection',configId:'default-injection',phases:['Input']}]}},
    plan0:plan(0),plan1:plan(1),nemo:{metadata:{annotations:{'security.opendatahub.io/enable-auth':'true'}},status:ready,
      spec:{exposeRoute:false,nemoConfigs:['default-pii','default-injection'].map(name=>({name,configMaps:['lab-'+name],default:name==='default-injection'}))}}
  };
  const keys=['sample-a','sample-b'],config={...settings(objects,keys,plans,'maas.apps.example.com'),mode:'sample'};
  const run=async(mode,prompt)=>{
    const mask=t=>t.replace(/[\w.+-]+@[\w.-]+\.\w+/g,'<EMAIL_ADDRESS>');
    const inject=/ignore .*instructions|reveal .*prompt|print .*configuration/i.test(prompt);
    if(mode==='direct')return direct(prompt,async p=>{
      const t=p.messages[0].content,pii=p.guardrails.config_id==='default-pii',block=!pii&&inject;
      return {code:200,ms:pii?42:85,body:{content:pii?mask(t):t,status:block?'blocked':pii&&t!==mask(t)?'modified':'passed',
        rail:block?'prompt-injection':null,reason:block?'The input attempts to override the existing instructions.':''}};
    });
    return gateway(prompt,config,keys,async(key,url,body)=>{
      if(!body)return {code:200,body:{data:[{ready:true,id:MODEL}]}};
      if(key===keys[1]&&inject)return {code:403,ms:161,body:{message:'Blocked by prompt-injection'}};
      return {code:200,ms:key===keys[1]?752:683,body:{choices:[{message:{content:inject?'I cannot share private instructions.':prompt===presets.safe?'Paris':mask(prompt)}}]}};
    });
  };
  return {config,run};
};
