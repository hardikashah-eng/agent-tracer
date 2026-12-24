// A failed reported goal check is red ("Red signals failed reported checks", README) even when the
// assessment is not fully linked; linkage gates green only.
import test from 'node:test';import assert from 'node:assert/strict';import {goalProvenance} from './goalProvenance.js';
const events=[{seq:1,kind:'agent.start',payload:{goal:{id:'g1',text:'Fix tests'}}}];
const context={call_id:'call',payload:{messages:[{id:'m1',source_id:'tests',source_type:'tool',estimated_tokens:30}]}};
const failed={goal_id:'g1',assessor:'harness',evidence_source_ids:['tests'],checks:[{name:'scope',passed:true},{name:'only login files',passed:false}]};
const span=(a,id='call',extra={})=>({id,event:{payload:{}},finish:{payload:{goal_alignment:a,...extra}}});
const run=(a,ctx=context,id='call',extra)=>goalProvenance(span(a,id,extra),events,ctx);

test('fully linked failed check stays red with the plain reason',()=>{const g=run(failed);assert.equal(g.status,'drift');assert.equal(g.reason,'One or more reported goal checks failed.')});
test('failed check on a span with no linked snapshot (e.g. a tool call) is red, not amber',()=>{const g=run(failed,null,'tool-1');assert.equal(g.status,'drift');assert.match(g.reason,/checks failed.*not fully linked/)});
test('failed check without an assessor is red',()=>assert.equal(run({...failed,assessor:undefined}).status,'drift'));
test('failed check without evidence IDs is red',()=>assert.equal(run({...failed,evidence_source_ids:[]}).status,'drift'));
test('failed check citing unknown evidence is red and still lists the unresolved ID',()=>{const g=run({...failed,evidence_source_ids:['missing']});assert.equal(g.status,'drift');assert.deepEqual(g.unresolved,['missing'])});
test('failed check without a goal ID on either side is red',()=>{assert.equal(run({...failed,goal_id:undefined}).status,'drift');assert.equal(goalProvenance(span(failed),[{seq:1,kind:'agent.start',payload:{task:'Fix tests'}}],context).status,'drift')});
test('failed check plus unresolved decision citation stays red',()=>assert.equal(run({...failed,assessor:undefined},context,'call',{supporting_source_ids:['nope']}).status,'drift'));
test('green still needs full linkage: passing checks without evidence stay amber',()=>{const passed={...failed,checks:[{name:'scope',passed:true}]};assert.equal(run(passed).status,'aligned');assert.equal(run(passed,null,'tool-1').status,'warning');assert.equal(run({...passed,assessor:undefined}).status,'warning');assert.equal(run({...passed,evidence_source_ids:[]}).status,'warning')});
test('a non-boolean "false" is not a failed check',()=>assert.equal(run({...failed,assessor:undefined,checks:[{name:'scope',passed:'false'}]}).status,'warning'));
