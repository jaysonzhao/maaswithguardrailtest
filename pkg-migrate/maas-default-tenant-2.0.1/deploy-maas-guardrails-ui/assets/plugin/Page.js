import React from 'react';
import {consoleFetch,DocumentTitle} from '@openshift-console/dynamic-plugin-sdk';
import template from './index.html';
import css from './style.css';
import mountLab from './ui.js';

// The rendered page is part of the console. Only trusted build-time markup is
// imported. All live data and prompt content use the shared UI's escaping rules.
export function GuardrailLabPage(){
  const box=React.useRef(null);
  React.useEffect(()=>{
    const element=box.current;
    const shadow=element.shadowRoot||element.attachShadow({mode:'open'});
    const style=document.createElement('style');
    // Inherit the console's PatternFly theme tokens. Keep selectors in the page.
    style.textContent=css;
    const layout=document.createElement('template');
    layout.innerHTML=template.split('<body>')[1].split('</body>')[0];
    shadow.replaceChildren(style,layout.content.cloneNode(true));
    const base=(window.SERVER_FLAGS?.basePath||'/').replace(/\/+$/,'');
    const endpoint=base+'/api/proxy/plugin/guardrail-lab/lab';
    const request=async(url,options)=>{
      if(!['/api/config','/api/run','/api/keys/check'].includes(url))throw Error('Unknown guardrail operation.');
      try{
        return await consoleFetch(endpoint+url,{...options,redirect:'error'},150000);
      }catch(err){
        const status=err?.response?.status||err?.status;
        if(status===400)throw Error('Check the key format, subscription names and prompt. Refresh if the plans changed.');
        if(status===403)throw Error('Ask the lab administrator for Guardrail Lab tester access.');
        if(status===429)throw Error('A comparison is running. Try again when it finishes.');
        throw Error('The console proxy could not reach Guardrail Lab. Check sign-in, access and service readiness.');
      }
    };
    const view={get innerHeight(){return window.innerHeight},scrollTo:()=>element.scrollIntoView({block:'start'})};
    const cleanup=mountLab(shadow,view,request,true);
    return ()=>{cleanup();shadow.replaceChildren()};
  },[]);
  return React.createElement(React.Fragment,null,
    React.createElement(DocumentTitle,null,'Guardrail Lab'),
    React.createElement('section',{className:'pf-v6-c-page__main-section pf-m-no-padding pf-m-secondary','aria-label':'Guardrail Lab'},
      React.createElement('div',{ref:box,'data-test':'guardrail-lab-page'})));
}
export default GuardrailLabPage;
