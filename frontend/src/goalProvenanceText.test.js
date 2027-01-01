// The "Goal & provenance" tab renders caller-supplied telemetry. A JSON object in the goal, the assessor
// or a prompt message's source fields used to reach React as a child, which throws and (with no error
// boundary) blanks the whole app. cellText/shortHash turn every such value into a string.
import test from 'node:test';import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {goalProvenance} from './goalProvenance.js';
import {cellText,shortHash,MAX_CELL_CHARS} from './goalProvenanceText.js';

// A harness that starts the run with a structured task and reports a structured assessor and sources.
const events=[{seq:1,kind:'agent.start',payload:{task:{prompt:'Fix the login tests',repo:'web'}}}];
const context={call_id:'call',payload:{messages:[{id:'m1',source_id:{uri:'file://tests/test_login.py'},source_type:{kind:'tool',runner:'pytest'},content_hash:123456789012345,estimated_tokens:30}]}};
const span={id:'call',event:{payload:{}},finish:{payload:{goal_alignment:{goal_id:'g1',assessor:{name:'scope-validator',version:2},checks:[{name:'scope',passed:false,detail:{changed:['a.py','b.py']}}]}}}};
// React renders strings, numbers, booleans, null and undefined; a plain object child throws.
const reactCanRender=v=>v===null||v===undefined||['string','number','boolean'].includes(typeof v)||(Array.isArray(v)&&v.every(reactCanRender));

test('structured telemetry reaches the tab as objects that React cannot render',()=>{
  const g=goalProvenance(span,events,context);
  // The expressions GoalProvenance.jsx rendered on main:
  assert.equal(reactCanRender(g.goal.text||'Not captured'),false);
  assert.equal(reactCanRender(g.assessment?.assessor||'Not captured'),false);
  assert.equal(reactCanRender(g.sources[0].id),false);
  assert.equal(reactCanRender(g.sources[0].type),false);
  assert.throws(()=>g.sources[0].hash.slice(0,12),TypeError);
});

test('every structured value becomes readable text',()=>{
  const g=goalProvenance(span,events,context);
  assert.equal(cellText(g.goal.text),'{"prompt":"Fix the login tests","repo":"web"}');
  assert.equal(cellText(g.assessment.assessor),'{"name":"scope-validator","version":2}');
  assert.equal(cellText(g.sources[0].id),'{"uri":"file://tests/test_login.py"}');
  assert.equal(cellText(g.sources[0].type),'{"kind":"tool","runner":"pytest"}');
  assert.equal(shortHash(g.sources[0].hash),'123456789012');
  assert.equal(cellText(g.checks[0].detail,''),'{"changed":["a.py","b.py"]}');
  for(const v of [g.goal.text,g.assessment.assessor,g.sources[0].id,g.sources[0].type,g.checks[0].detail])assert.equal(typeof cellText(v),'string');
});

test('plain values are unchanged and missing values use the fallback',()=>{
  assert.equal(cellText('Fix tests'),'Fix tests');
  assert.equal(cellText(42),'42');
  assert.equal(cellText(0),'0');
  assert.equal(cellText(false),'false');
  for(const v of [null,undefined,''])assert.equal(cellText(v),'Not captured');
  assert.equal(cellText(undefined,''),'');
  assert.equal(shortHash('0123456789abcdef'),'0123456789ab');
  for(const v of [null,undefined,''])assert.equal(shortHash(v),'Not captured');
});

test('long values are cut so one huge task does not flood the panel',()=>{
  const long=cellText({messages:['x'.repeat(5000)]});
  assert.equal(long.length,MAX_CELL_CHARS);
  assert.ok(long.endsWith('… [truncated]'));
  assert.ok(!long.includes('x'.repeat(MAX_CELL_CHARS)));
  assert.equal(cellText(null),'Not captured');
  assert.equal(cellText('y'.repeat(MAX_CELL_CHARS)),'y'.repeat(MAX_CELL_CHARS));
});

test('values JSON cannot encode still render as text',()=>{
  const loop={};loop.self=loop;
  assert.equal(cellText(loop),'[object Object]');
  assert.equal(cellText(10n),'10');
});

test('GoalProvenance.jsx renders telemetry fields through cellText/shortHash',()=>{
  const jsx=readFileSync(new URL('./GoalProvenance.jsx',import.meta.url),'utf8');
  assert.match(jsx,/from '\.\/goalProvenanceText\.js'/);
  for(const raw of ["{g.goal.text||'Not captured'}","{g.assessment?.assessor||'Not captured'}",'<td>{s.type}</td>','s.hash.slice(','{s.id}{','{s.type}:'])
    assert.equal(jsx.includes(raw),false,`raw render still present: ${raw}`);
});
