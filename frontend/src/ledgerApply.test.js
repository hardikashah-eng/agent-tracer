import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {applyFailureMessage, applyRecommendation, recordApplied} from './ledgerApply.js';

const respond = (status, body) => async (url, init) => ({ok: status >= 200 && status < 300, status, url, init, json: async () => body});

test('a refused "Mark applied" resolves false and reports the server reason', async () => {
  const errors = [];
  let refreshed = 0;
  const ok = await applyRecommendation({recommendationId: 'r1', note: 'Lazy-load the schema'}, {
    refresh: async () => { refreshed++; }, onError: m => errors.push(m),
    fetchImpl: respond(404, {detail: 'Recommendation r1 is not in the current report'}),
  });
  assert.equal(ok, false);
  assert.equal(refreshed, 0);
  assert.deepEqual(errors, ['Recommendation r1 is not in the current report']);
});

test('a validation error shows its message, not [object Object]', async () => {
  const body = {detail: [{type: 'string_too_long', loc: ['body', 'note'], msg: 'String should have at most 2000 characters'}]};
  await assert.rejects(recordApplied({recommendationId: 'r1', note: 'x'.repeat(2001)}, respond(422, body)),
    {message: 'note: String should have at most 2000 characters'});
  assert.equal(applyFailureMessage(body, 422), 'note: String should have at most 2000 characters');
  assert.equal(applyFailureMessage({detail: [{}]}, 422), 'Could not record (422)');
  assert.equal(applyFailureMessage(null, 500), 'Could not record (500)');
  assert.equal(applyFailureMessage({detail: ''}, 502), 'Could not record (502)');
});

test('a network failure resolves false through onError', async () => {
  const errors = [];
  const ok = await applyRecommendation({recommendationId: 'r1'}, {refresh: async () => {}, onError: m => errors.push(m),
    fetchImpl: async () => { throw new TypeError('Failed to fetch'); }});
  assert.equal(ok, false);
  assert.deepEqual(errors, ['Failed to fetch']);
});

test('a stored entry refreshes and resolves true; the request body is unchanged', async () => {
  const calls = [];
  let refreshed = 0;
  const ok = await applyRecommendation({api: 'http://h', recommendationId: 'r1', note: 'n', planId: undefined}, {
    refresh: async () => { refreshed++; }, onError: () => assert.fail('no error expected'),
    fetchImpl: async (url, init) => { calls.push([url, init]); return {ok: true, status: 200, json: async () => ({id: 'e1'})}; },
  });
  assert.equal(ok, true);
  assert.equal(refreshed, 1);
  assert.equal(calls[0][0], 'http://h/api/advisor/ledger');
  assert.equal(calls[0][1].method, 'POST');
  assert.deepEqual(JSON.parse(calls[0][1].body), {recommendation_id: 'r1', note: 'n', plan_id: null});
});

test('the panel clears the note only when the entry was stored', () => {
  const source = readFileSync(new URL('./AdvisorPanel.jsx', import.meta.url), 'utf8');
  assert.match(source, /onApply\(rec, note, plan\?\.id\)\.then\(ok => \{ if \(ok\) setNote\(''\); \}\)/);
  assert.doesNotMatch(source, /\.then\(\(\) => setNote\(''\)\)/);
  assert.match(source, /applyRecommendation\(/);
});
