import test from 'node:test';
import assert from 'node:assert/strict';
import {usageDetails} from './spanInsights.js';
import {buildSpans} from './flame.js';
// The drawer and the "Reported tokens" flame measure should read the same usage shapes as
// backend/usage.py call_usage (python -m backend.usage and /api/sessions/{id}/usage).
const e=(seq,ts,kind,name,call_id=null,payload={})=>({seq,ts,kind,name,call_id,payload,parent_call_id:null});

test('a bare token count is a total, as in the usage report',()=>{
  assert.equal(usageDetails({tokens:42}).total,42);
  assert.equal(usageDetails({usage:7}).total,7);
  assert.equal(usageDetails({tokens:0}).total,0);
  const u=usageDetails({tokens:42});
  assert.equal(u.input,null); assert.equal(u.output,null); assert.equal(u.cached,null);
});

test('a bare count sizes the bar in the Reported tokens measure',()=>{
  const {spans}=buildSpans([e(1,0,'llm.before','m','a'),e(2,1,'llm.after','m','a',{tokens:1200})]);
  assert.equal(spans[0].tokens,1200);
});

test('short total, cached and reasoning aliases are read',()=>{
  const u=usageDetails({usage:{input:10,output:4,total:20,cached:3,reasoning:2}});
  assert.equal(u.total,20); assert.equal(u.cached,3); assert.equal(u.reasoning,2);
  assert.equal(usageDetails({usage:{input_tokens:10,cached_input:6}}).cached,6);
});

test('Anthropic-style cache_read_input_tokens is shown as cached input',()=>{
  const u=usageDetails({usage:{input_tokens:1000,output_tokens:200,cache_read_input_tokens:400}});
  assert.equal(u.cached,400); assert.equal(u.total,1200);
});

test('existing precedence and invalid values are unchanged',()=>{
  // total_tokens still wins over input + output; cached_tokens wins over the newer aliases.
  assert.equal(usageDetails({usage:{input:1,output:1,total_tokens:9}}).total,9);
  assert.equal(usageDetails({usage:{cached_tokens:5,cache_read_input_tokens:8}}).cached,5);
  for(const bad of [-1,NaN,Infinity,'42',true]) assert.equal(usageDetails({tokens:bad}).total,null);
  assert.equal(usageDetails({usage:{total:-3}}).total,null);
});
