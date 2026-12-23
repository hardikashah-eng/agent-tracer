import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {isFailureEvent} from './eventFailure.js';

test('failed tool, model and agent events are failures', () => {
  for (const kind of ['tool.error', 'llm.error', 'agent.error', 'agent.failed', 'tool.failed', 'error.raised'])
    assert.equal(isFailureEvent({kind}), true, kind);
});

test('successful, in-progress and other events are not failures', () => {
  for (const kind of ['tool.before', 'tool.after', 'llm.after', 'agent.completed', 'agent.cancelled',
    'context.snapshot', 'debug.paused', 'agent.connected'])
    assert.equal(isFailureEvent({kind}), false, kind);
});

test('events without a usable kind are not failures and do not throw', () => {
  for (const event of [undefined, null, {}, {kind: null}, {kind: 42}]) assert.equal(isFailureEvent(event), false);
});

test('the sidecar execution graph flags failures with the shared check', () => {
  // The sidecar is a React entry point with no test renderer here, so check its wiring:
  // its old inline check missed tool.error and llm.error (only agent.failed was red).
  const source = readFileSync(new URL('./sidecar.jsx', import.meta.url), 'utf8');
  assert.match(source, /import \{isFailureEvent\} from '\.\/eventFailure(\.js)?';/);
  assert.match(source, /isError=isFailureEvent\(e\)/);
  assert.doesNotMatch(source, /e\.kind\.includes\('failed'\)/);
});
