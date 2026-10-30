import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import ts from 'typescript';
const source=await fs.readFile(new URL('../lib/mesa/call-priority.ts',import.meta.url),'utf8');
const code=ts.transpileModule(source,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ES2022}}).outputText;
const {callAttention,sortCalls,observeCallAttention}=await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
const start=Date.parse('2026-10-30T10:00:00Z');
const call=(id,seconds=0,extra={})=>({id,status:'pending',created_at:new Date(start+seconds*1000).toISOString(),...extra});
test('warning and alert cross precise boundaries without a new poll',()=>{
 const c=call('one');assert.equal(callAttention(c,start+119999).level,'normal');assert.equal(callAttention(c,start+120000).level,'warning');assert.equal(callAttention(c,start+300000).level,'alert');
});
test('reminders preserve first wait and become urgent until completed',()=>{
 const c=call('one',0,{status:'attending',request_count:2,last_requested_at:new Date(start+200000).toISOString(),updated_at:new Date(start+200000).toISOString()});
 const a=callAttention(c,start+220000);assert.equal(a.level,'urgent');assert.equal(a.ageSeconds,220);assert.equal(a.duration,'3min 40s');assert.equal(callAttention({...c,status:'done'},start+300000).level,'done');
});
test('legacy counts default to one and invalid/future dates do not produce negative or NaN clocks',()=>{
 assert.equal(callAttention(call('legacy'),start).requestCount,1);assert.equal(callAttention(call('bad',0,{request_count:0,created_at:'bad'}),start).duration,'0s');assert.equal(callAttention(call('future',10),start).ageSeconds,0);
});
test('urgent active calls lead, original wait orders ties, completed calls stay last',()=>{
 const done=call('done',0,{status:'done'}),old=call('old'),fresh=call('fresh',10),urgent=call('urgent',20,{request_count:2}),urgentOld=call('urgent-old',15,{request_count:3});
 assert.deepEqual(sortCalls([done,fresh,urgent,old,urgentOld],start+500000).map(c=>c.id),['urgent-old','urgent','old','fresh','done']);
});
test('one sound per escalation, no initial storm or repeated sound after backward clock',()=>{
 const c=call('one');let o=observeCallAttention([c],new Map(),start,false);assert.equal(o.shouldNotify,false);
 o=observeCallAttention([c],o.next,start+120000);assert.equal(o.shouldNotify,true);
 o=observeCallAttention([c],o.next,start+120001);assert.equal(o.shouldNotify,false);
 o=observeCallAttention([c],o.next,start+1000);assert.equal(o.shouldNotify,false);
 o=observeCallAttention([c],o.next,start+120000);assert.equal(o.shouldNotify,false);
 o=observeCallAttention([{...c,request_count:2}],o.next,start+121000);assert.equal(o.shouldNotify,true);
 o=observeCallAttention([{...c,request_count:2}],o.next,start+600000);assert.equal(o.shouldNotify,false);
 o=observeCallAttention([{...c,request_count:3}],o.next,start+601000);assert.equal(o.shouldNotify,true);
 o=observeCallAttention([{...c,status:'done',request_count:3}],o.next,start+602000);assert.equal(o.shouldNotify,false);
});
