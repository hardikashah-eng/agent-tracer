import test from 'node:test';
import assert from 'node:assert/strict';
import {buildSpans,observedSummary,spanStatusText} from './flame.js';
const e=(seq,ts,kind,name,call_id=null,payload={},parent_call_id=null)=>({seq,ts,kind,name,call_id,payload,parent_call_id});
// Event shapes as backend/importers/claude_code.py and codex.py write them for a session whose last tool never returned.
const imported=source=>[
  e(1,0,'agent.start',source,null,{source}),
  e(2,1,'llm.before','model','m1',{source}),
  e(3,2,'llm.after','model','m1',{source}),
  e(4,2,'tool.before','Bash','t1',{source},'m1'),
  e(5,9,'tool.incomplete','Bash','t1',{source}),
  e(6,9,'agent.interrupted',source,null,{source}),
];
for (const source of ['claude-code','codex']) test(`${source} import: interrupted run and never-returned tool are closed, not awaiting`,()=>{
  const {spans,markers}=buildSpans(imported(source));
  const agent=spans.find(s=>s.family==='agent'), tool=spans.find(s=>s.id==='t1');
  assert.equal(agent.open,false); assert.equal(agent.status,'interrupted'); assert.equal(agent.finish.kind,'agent.interrupted');
  assert.equal(tool.open,false); assert.equal(tool.status,'incomplete'); assert.equal(tool.error,false);
  assert.deepEqual(markers.map(m=>m.kind),[],'closing events are not repeated as markers');
  for (const s of spans) assert.doesNotMatch(spanStatusText(s).long,/Awaiting/);
  assert.match(spanStatusText(agent).long,/^Interrupted/);
  assert.match(spanStatusText(tool).long,/^Did not complete/);
});
test('OTLP span with no end time (llm.incomplete) closes as incomplete and keeps reported usage',()=>{
  const {spans,markers}=buildSpans([e(1,0,'llm.before','chat','s1',{call_id:'s1'}),e(2,0,'llm.incomplete','chat','s1',{call_id:'s1',usage:{input_tokens:4,output_tokens:1}})]);
  assert.equal(spans[0].status,'incomplete'); assert.equal(spans[0].open,false); assert.equal(spans[0].tokens,5); assert.equal(markers.length,0);
});
test('unfinished calls are not reported as the longest observed call',()=>{
  const summary=observedSummary(buildSpans(imported('claude-code')));
  assert.match(summary,/Longest observed call: model/);
});
test('live spans with no closing event still read as awaiting, and finished spans keep their wording',()=>{
  const {spans}=buildSpans([e(1,0,'tool.before','a','a'),e(2,1,'tool.before','b','b'),e(3,2,'tool.after','b','b'),e(4,3,'tool.before','c','c'),e(5,4,'tool.error','c','c')]);
  assert.deepEqual(spans.map(s=>spanStatusText(s).short),['incomplete','completed','failed']);
  assert.match(spanStatusText(spans[0]).long,/^Awaiting completion/);
  assert.deepEqual(spans.map(s=>s.status),['open','completed','failed']);
});
