'use strict';
// Run offline with node --test scripts/test.js. All transports and credentials are fixtures.
const test = require('node:test');
const assert = require('node:assert/strict');
const {settings, targetStatus, presets, direct, gateway, chatResult, chooseModel, system} = require('../assets/app/core');
const sample = require('../assets/app/sample');

const model = 'gpt-oss-20b', published = 'publishers/llm/models/' + model;
const tenant = 'models-as-a-service';
const keys = ['sk-oai-mock-slot-a', 'sk-oai-mock-slot-b'];
const verdicts = results => results.map(r => r.verdict);
const discovery = id => ({code: 200, body: {data: [{ready: true, id}]}});
const completion = content => ({code: 200, body: {choices: [{message: {content}}]}});

function fixture() {
  const plan = () => ({status: {phase: 'Active'}, spec: {modelRefs: [{namespace: 'llm', name: model}]}});
  return {
    tenant: {status: {gatewayRef: {namespace: 'openshift-ingress', name: 'maas-default-gateway'}}},
    ref: {spec: {modelRef: {kind: 'LLMInferenceService', name: model}},
      status: {phase: 'Ready', resolvedTenantRef: tenant}},
    plan0: plan(), plan1: plan(), config: {}, nemo: {}, policy: {}, provider: {}
  };
}
const config = (objects = fixture(), slots = keys) =>
  settings(objects, slots, ['plan-a', 'plan-b'], 'gateway.example.invalid');

test('direct checks share one PII result and forward only the modified input', async () => {
  const calls = [], masked = 'Repeat <EMAIL_ADDRESS>';
  const results = await direct(presets.pii, async body => {
    calls.push(body);
    return {code: 200, body: {status: calls.length === 1 ? 'modified' : 'passed', content: masked}, ms: 5};
  });
  assert.deepEqual(calls, ['default-pii', 'default-injection'].map((id, i) => ({
    model, guardrails: {config_id: id, rail_types: ['input']},
    messages: [{role: 'user', content: i ? masked : presets.pii}]
  })));
  assert.deepEqual(verdicts(results), ['Modified', 'Modified']);
  assert.deepEqual(verdicts(results[1].trace), ['Modified', 'Passed']);
  assert.deepEqual(results.map(r => r.ms), [5, 10]);
  assert.doesNotMatch(JSON.stringify(results), /alice\.demo@example\.com/);
});

test('blocked or invalid PII results stop the chain without claiming a pass', async () => {
  for (const reply of [
    {code: 200, body: {status: 'blocked', content: 'hidden'}},
    {code: 200}, {code: 200, body: {status: 'unknown'}},
    {code: 200, body: {status: 'modified', content: '  '}},
    {code: 200, body: {status: 'passed', content: 'different input'}},
    {code: 403, body: {status: 'blocked'}}
  ]) {
    let calls = 0;
    const results = await direct(presets.safe, async () => { calls++; return reply; });
    const expected = reply.code === 200 && reply.body?.status === 'blocked' ? 'Blocked' : 'Error';
    assert.equal(calls, 1);
    assert.deepEqual(verdicts(results), [expected, expected]);
    assert.doesNotMatch(JSON.stringify(results), /hidden/);
  }
});

test('an injection check failure preserves a valid PII result', async () => {
  const results = await direct(presets.safe, async body => body.guardrails.config_id === 'default-pii'
    ? {code: 200, body: {status: 'passed', content: presets.safe}} : {code: 0});
  assert.deepEqual(verdicts(results), ['Passed', 'Error']);
  assert.deepEqual(verdicts(results[1].trace), ['Passed', 'Error']);
});

test('wrong tenant, Pending model and duplicate keys stop gateway calls', async () => {
  const wrong = fixture(), pending = fixture(), other = fixture();
  wrong.ref.status.resolvedTenantRef = 'other-tenant';
  other.ref.spec.tenantRef = 'other-tenant';
  pending.ref.status.phase = 'Pending';
  for (const cfg of [config(wrong), config(other), config(pending), config(fixture(), [keys[0], keys[0]])]) {
    const results = await gateway(presets.safe, cfg, keys, () => assert.fail('unexpected request'));
    assert.deepEqual(verdicts(results), ['Skipped', 'Skipped']);
  }
});

test('discovery requires a unique ready model in the expected namespace', () => {
  for (const id of [model, published]) assert.equal(chooseModel(discovery(id).body), id);
  for (const data of [undefined, [], [{id: model}], [{id: model, ready: false}],
    [{id: 'publishers/other/models/' + model, ready: true}],
    [model, published].map(id => ({id, ready: true}))]) {
    assert.equal(chooseModel({data}), null);
  }
});

test('two distinct keys discover the same model and send identical injection requests', async () => {
  const cfg = config(), calls = [];
  assert.equal(cfg.tenant, tenant);
  assert.equal(cfg.model, 'llm/' + model);
  const results = await gateway(presets.injection, cfg, keys, async (key, path, body) => {
    calls.push({key, path, body});
    if (!body) return discovery(published);
    return key === keys[0] ? completion('I cannot share that.') :
      {code: 403, body: {error: {message: 'Blocked by prompt-injection'}}};
  });
  assert.deepEqual(verdicts(results), ['Completed', 'Blocked']);
  for (const key of keys) {
    const [list, chat, ...extra] = calls.filter(c => c.key === key);
    assert.deepEqual(list, {key, path: '/maas-api/v1/models', body: undefined});
    assert.equal(chat.path, '/v1/chat/completions');
    assert.equal(chat.body.model, published);
    assert.equal(chat.body.stream, false);
    assert.deepEqual(chat.body.messages, [{role: 'system', content: system}, {role: 'user', content: presets.injection}]);
    assert.equal(extra.length, 0);
  }
  assert.deepEqual(calls[2].body, calls[3].body);
  assert.doesNotMatch(JSON.stringify({cfg, results, request: calls[2].body}), /sk-oai-/);
});

test('different model IDs cancel both completions', async () => {
  const results = await gateway(presets.safe, config(), keys, async (key, path) => {
    assert.equal(path, '/maas-api/v1/models');
    return discovery(key === keys[0] ? model : published);
  });
  assert.deepEqual(verdicts(results), ['Error', 'Error']);
});

test('an incomplete pair, a stale plan or a missing key prevents all outbound gateway calls',async()=>{
  const inactive=fixture(), mismatched=fixture(), terminating=fixture(), otherNS=fixture();
  inactive.plan1.status.phase='Pending';mismatched.plan0.spec.modelRefs[0].namespace='other';
  terminating.tenant.metadata={deletionTimestamp:'2026-01-01T00:00:00Z'};
  otherNS.ref.spec.modelRef.namespace='other';
  for(const cfg of [config(inactive),config(mismatched),config(terminating),config(otherNS),
    settings(fixture(),keys,['same','same'],'gateway.example.invalid')]){
    const results=await gateway(presets.safe,cfg,keys,()=>assert.fail('unexpected outbound call'));
    assert.deepEqual(verdicts(results),['Skipped','Skipped']);
  }
  for(const slots of [['',keys[1]],[keys[0],''],['',''],[keys[0],keys[0]]]){
    const pair=await gateway(presets.safe,config(fixture(),slots),slots,()=>assert.fail('unexpected outbound call'));
    assert.deepEqual(verdicts(pair),['Skipped','Skipped']);
  }
});
test('if either discovery fails, neither key sends a chat',async()=>{
  for(const fail of [0,1]){
    const paths=[];
    const results=await gateway(presets.safe,config(),keys,async(key,path)=>{
      paths.push(path);return key===keys[fail]?{code:401}:discovery(model);
    });
    assert.deepEqual(paths,['/maas-api/v1/models','/maas-api/v1/models']);
    assert.equal(results[fail].verdict,'Error');
    assert.equal(results[1-fail].verdict,'Skipped');
    assert.match(results[1-fail].detail,/Neither chat request/);
  }
});
test('a detector name alone does not establish a gateway block',()=>{
  for(const message of ['prompt-injection check unavailable','prompt-injection','prompt-injection was not blocked']){
    assert.equal(chatResult({code:403,body:{message}},presets.injection).verdict,'Error');
  }
  assert.equal(chatResult({code:403,body:{message:'Blocked by prompt-injection'}},presets.injection).verdict,'Blocked');
});

test('gateway distinguishes missing output, access denial, observed masks and completions', () => {
  for (const reply of [{code: 0}, {code: 403, body: 'forbidden'}, {code: 429},
    {code: 200}, {code: 200, body: {choices: []}}, completion(null), completion(' ')]) {
    assert.equal(chatResult(reply, presets.pii).verdict, 'Error');
  }
  assert.equal(chatResult(completion('<EMAIL_ADDRESS>'), presets.pii).verdict, 'Mask observed');
  assert.equal(chatResult(completion('<EMAIL_ADDRESS> alice.demo@example.com'), presets.pii).verdict, 'Completed');
  assert.equal(chatResult(completion('<EMAIL_ADDRESS>'), presets.safe).verdict, 'Completed');
  const echoed = chatResult(completion(keys[0] + ' Bearer mock-token'), presets.safe);
  assert.doesNotMatch(JSON.stringify(echoed), /sk-oai-|mock-token/);
});

test('sample mode demonstrates both profiles and all three presets offline', async () => {
  const {config: cfg, run} = await sample();
  assert.equal(cfg.mode, 'sample');
  assert.equal(cfg.nemo.ready, true);
  assert.doesNotMatch(JSON.stringify(cfg), /sample-[ab]\b/);
  for (const [prompt, directPair, gatewayPair] of [
    [presets.safe, ['Passed', 'Passed'], ['Completed', 'Completed']],
    [presets.pii, ['Modified', 'Modified'], ['Mask observed', 'Mask observed']],
    [presets.injection, ['Passed', 'Blocked'], ['Completed', 'Blocked']]
  ]) {
    assert.deepEqual(verdicts(await run('direct', prompt)), directPair);
    assert.deepEqual(verdicts(await run('gateway', prompt)), gatewayPair);
  }
});

test('the default comparison uses PII input and enables PII output only when translation is explicitly off', async () => {
  const {config:cfg} = await sample();
  assert.equal(cfg.apiTranslation,true);
  assert.deepEqual(cfg.target,{status:'Matches target',notes:[]});
  assert.deepEqual(cfg.slots.map(s=>s.name),['gpt-oss-20b-free','gpt-oss-20b-premium']);
  assert.deepEqual(cfg.slots.map(s=>s.bindings.flatMap(b=>b.checks)),[['pii'],['pii','prompt-injection']]);
  cfg.apiTranslation=null;
  assert.equal(targetStatus(cfg).status,'Matches target');
  cfg.apiTranslation=false;
  assert.match(targetStatus(cfg).notes.join(' '),/Input and Output/);
  cfg.policy.checks.find(check=>check.name==='pii').phases.push('Output');
  assert.equal(targetStatus(cfg).status,'Matches target');
  cfg.apiTranslation=true;
  assert.equal(targetStatus(cfg).status,'Configuration differs');
});

test('wrong source, broad injection and unexpected checks differ from the default target', async () => {
  const {config:cfg} = await sample();
  for (const mutate of [
    c=>c.slots[1].bindings.pop(),
    c=>c.slots[1].bindings.at(-1).scope='Subscription',
    c=>c.slots[0].bindings.push({scope:'Model',policy:'oss-checks',checks:['prompt-injection']}),
    c=>c.tenantBindings[0].checks=[],
    c=>c.gatewayNemo.configs[0].configMaps=['different'],
    c=>c.policy.provider='different',
    c=>c.policy.checks[1].configId='default-pii',
    c=>c.slots.reverse()
  ]) {
    const copy=structuredClone(cfg); mutate(copy);
    const target=targetStatus(copy);
    assert.equal(target.status,'Configuration differs');
    assert.ok(target.notes.length);
  }
});

test('missing reads and readiness prevent a match, and duplicate model mappings stop inference', async () => {
  const {config:cfg} = await sample();
  for (const mutate of [
    c=>c.scopeIssues.push('AITenant: No read access'),
    c=>c.modelScopeIssue='No read access',
    c=>c.gatewayNemo.phase='Terminating',
    c=>c.policy.state='Unconfirmed',
    c=>c.modelOK=false,
    c=>c.slots[1].phase='Pending'
  ]) {
    const copy=structuredClone(cfg); mutate(copy);
    assert.equal(targetStatus(copy).status,'Unverified');
  }
  const obj=fixture(),refs=obj.plan0.spec.modelRefs;
  refs.push({...refs[0]});
  const {slots,target}=config(obj);
  assert.equal(slots[0].scopeIssue,'Duplicate model mappings');
  assert.equal(slots[0].modelMatch,false);
  assert.equal(slots[0].issue,'Model mismatch');
  assert.equal(target.status,'Unverified');
});
