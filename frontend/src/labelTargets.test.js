import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {buildSpans} from './flame.js';
import {labelRequest, labelTarget, labelsFor, labelsQuery} from './labels.js';

// Events as the tracer records them: agent.start carries no call ID; tool/llm calls always get one.
const events = [
  {seq: 1, ts: 1, kind: 'agent.start', name: 'example-agent', call_id: null, payload: {task: 'demo'}},
  {seq: 2, ts: 2, kind: 'tool.before', name: 'run_tests', call_id: 'c1', payload: {call_id: 'c1'}},
  {seq: 3, ts: 3, kind: 'tool.after', name: 'run_tests', call_id: 'c1', payload: {call_id: 'c1'}},
  {seq: 4, ts: 4, kind: 'agent.completed', name: 'example-agent', call_id: null, payload: {}},
];

test('a span without a call ID is labelled by its start event seq, not by a call the server cannot find', () => {
  const {spans} = buildSpans(events);
  const agent = spans.find(s => s.family === 'agent'), tool = spans.find(s => s.family === 'tool');
  assert.equal(agent.id, 'event-1');
  assert.deepEqual(labelRequest('correct', 'true', '', agent.id).body, {name: 'correct', value: true, seq: 1});
  assert.deepEqual(labelRequest('correct', 'false', ' wrong plan ', agent.id).body, {name: 'correct', value: false, seq: 1, comment: 'wrong plan'});
  assert.deepEqual(labelRequest('correct', 'true', '', tool.id).body, {name: 'correct', value: true, call_id: 'c1'});
});

test('targets: synthetic flame IDs map to seq; real call IDs stay call IDs', () => {
  assert.deepEqual(labelTarget('event-12'), {seq: 12});
  assert.deepEqual(labelTarget('c1'), {call_id: 'c1'});
  assert.deepEqual(labelTarget('event-0'), {call_id: 'event-0'});
  assert.deepEqual(labelTarget('my-event-3'), {call_id: 'my-event-3'});
  assert.deepEqual(labelTarget('event-3x'), {call_id: 'event-3x'});
});

test('the list for a span shows its own labels only', () => {
  assert.equal(labelsQuery('c/1'), '?call_id=c%2F1');
  assert.equal(labelsQuery('event-1'), '');
  const stored = [
    {id: 'a', target: {type: 'event', seq: 1, call_id: null}},
    {id: 'b', target: {type: 'call', seq: 2, call_id: 'c1'}},
    {id: 'c', target: {type: 'event', seq: 4, call_id: null}},
    {id: 'd', target: {type: 'session', seq: null, call_id: null}},
  ];
  assert.deepEqual(labelsFor(stored, 'event-1').map(l => l.id), ['a']);
  assert.deepEqual(labelsFor(stored, 'c1').map(l => l.id), ['b']);
  assert.deepEqual(labelsFor({detail: 'not a list'}, 'event-1'), []);
});

test('the labels panel loads through labelsQuery and labelsFor', () => {
  const source = readFileSync(new URL('./SpanLabels.jsx', import.meta.url), 'utf8');
  assert.match(source, /labelsQuery\(callId\)/);
  assert.match(source, /labelsFor\(list,callId\)/);
  assert.doesNotMatch(source, /\?call_id=\$\{encodeURIComponent\(callId\)\}/);
});
