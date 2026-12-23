import test from 'node:test';import assert from 'node:assert/strict';
import {reportSummary,loadSessions} from './investigationView.js';

// Shapes copied from backend/main.py and backend/trials.py on main.
const TRIALS_WARNING='Caller-supplied observed outcomes. Independence, matching, and attribution are not verified; association is not causal proof.';
const trialsResponse={analysis_session_id:'s-1',report:{trials:2,baseline_success:0,variant_success:1,paired_delta:1,delta_interval_95:[.1,1],method:'Hoeffding bound for independent paired differences',warning:TRIALS_WARNING}};

test('paired-trials response: the summary line shows the nested report warning',()=>{
  // The old expression read only top-level fields, so this line was blank.
  assert.equal(trialsResponse.warning||trialsResponse.conclusion,undefined);
  assert.equal(reportSummary(trialsResponse),TRIALS_WARNING);
});
test('flat reports keep their top-level warning or conclusion',()=>{
  assert.equal(reportSummary({warning:'First observed divergence is not proof of root cause.',differences:[]}),'First observed divergence is not proof of root cause.');
  assert.equal(reportSummary({conclusion:'Contract sensitivity only.',analysis_session_id:'a'}),'Contract sensitivity only.');
  assert.equal(reportSummary({warning:'top',report:{warning:'nested'}}),'top');
});
test('no summary text gives an empty string, never undefined',()=>{
  assert.equal(reportSummary(null),'');assert.equal(reportSummary({}),'');assert.equal(reportSummary({report:null}),'');assert.equal(reportSummary({report:'x'}),'');
});
test('a successful refresh clears an earlier load error',async()=>{
  let sessions=null,error='Failed to fetch';
  await loadSessions(async()=>[{id:'a'}],s=>{sessions=s;},e=>{error=e;});
  assert.deepEqual(sessions,[{id:'a'}]);assert.equal(error,'');
});
test('a failed refresh shows its error and keeps the listed runs',async()=>{
  let sessions=[{id:'a'}],error='';
  await loadSessions(async()=>{throw new Error('503 down');},s=>{sessions=s;},e=>{error=e;});
  assert.deepEqual(sessions,[{id:'a'}]);assert.equal(error,'503 down');
});
