import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {errorText, saveLabel, removeLabel} from './labelRequests.js';

const reply = (status, body) => async () => ({ok: status >= 200 && status < 300, status, json: async () => body});
const calls = [];
const recording = impl => async (url, init) => { calls.push({url, init}); return impl(url, init); };

test('a confirmed delete is ok and hits the encoded label URL', async () => {
  calls.length = 0;
  const res = await removeLabel('/api/sessions/s1/labels', 'a/b', recording(reply(200, {deleted: 'a/b'})));
  assert.deepEqual(res, {ok: true});
  assert.equal(calls[0].url, '/api/sessions/s1/labels/a%2Fb');
  assert.equal(calls[0].init.method, 'DELETE');
});

test('a failed delete returns the server detail instead of looking like success', async () => {
  assert.deepEqual(await removeLabel('/b', 'x', reply(404, {detail: 'Label not found'})), {error: 'Label not found'});
  assert.deepEqual(await removeLabel('/b', 'x', reply(500, 'oops')), {error: 'Label not deleted.'});
  const noJson = async () => ({ok: false, status: 502, json: async () => { throw new SyntaxError('bad'); }});
  assert.deepEqual(await removeLabel('/b', 'x', noJson), {error: 'Label not deleted.'});
});

test('a network failure becomes an error, not an unhandled rejection', async () => {
  const down = async () => { throw new TypeError('Failed to fetch'); };
  const del = await removeLabel('/b', 'x', down);
  assert.match(del.error, /^Label not deleted\. The server could not be reached\.$/);
  const save = await saveLabel('/b', {name: 'correct', value: true}, down);
  assert.match(save.error, /^Label not saved\./);
});

test('save posts JSON and reports 422 list details as text, never [object Object]', async () => {
  calls.length = 0;
  assert.deepEqual(await saveLabel('/b', {name: 'n', value: 1}, recording(reply(201, {id: 'l1'}))), {ok: true});
  assert.equal(calls[0].init.method, 'POST');
  assert.deepEqual(JSON.parse(calls[0].init.body), {name: 'n', value: 1});
  const r = await saveLabel('/b', {}, reply(422, {detail: [{loc: ['body', 'name'], msg: 'Field required'}, {msg: 'bad value'}]}));
  assert.deepEqual(r, {error: 'Field required; bad value'});
});

test('errorText falls back for empty or unknown shapes', () => {
  assert.equal(errorText('  ', 'fb'), 'fb');
  assert.equal(errorText({x: 1}, 'fb'), 'fb');
  assert.equal(errorText([{}, null], 'fb'), 'fb');
  assert.equal(errorText('nope', 'fb'), 'nope');
});

test('SpanLabels deletes through removeLabel and keeps the label on failure', () => {
  const src = readFileSync(new URL('./SpanLabels.jsx', import.meta.url), 'utf8');
  assert.match(src, /from '\.\/labelRequests\.js'/);
  assert.doesNotMatch(src, /method:'DELETE'/, 'raw DELETE fetch bypasses error handling');
  assert.match(src, /const remove=async id=>\{const res=await removeLabel\(base,id\);if\(res\.error\)\{setError\(res\.error\);return\}/);
});
