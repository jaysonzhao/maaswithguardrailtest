'use strict';
// Create a self-contained, simulation-only HTML preview from the same UI and fixtures.
const fs=require('node:fs'), path=require('node:path');
const read=name=>fs.readFileSync(path.join(__dirname,'../assets/app',name),'utf8');
const shield='data:image/svg+xml;base64,'+Buffer.from(read('shield.svg')).toString('base64');
const js=`(function(){
  const core=(function(){ const module={}; ${read('core.js')}
    return module.exports; })();
  const simulatedServer=(function(){ const module={}; const require=()=>core; ${read('sample.js')}
    return module.exports; })();
  async function fetch(url,options){
    const {config,run}=await simulatedServer();
    if(url==='/api/config')return {ok:true,json:async()=>config};
    if(url!=='/api/run')throw Error('This preview is offline.');
    const {mode,prompt}=JSON.parse(options.body);
    const results=await run(mode,prompt);
    return {ok:true,json:async()=>({mode,config,results,at:new Date().toISOString(),
      system:mode==='gateway'&&prompt===core.presets.injection?core.system:undefined})};
  }
  ${read('ui.js')}
})();`;
const html=read('index.html').replaceAll('/shield.svg',shield)
  .replace('<link rel="stylesheet" href="/style.css">',()=>'<style>'+read('style.css')+'</style>')
  .replace('<script defer src="/ui.js"></script>','')
  .replace('<head>',`<head><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'">`)
  .replace('</body>',()=>'<script>'+js+'</script></body>');
process.stdout.write(html);
