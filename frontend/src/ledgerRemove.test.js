import test from 'node:test';
import assert from 'node:assert/strict';
import {deleteLedgerEntry, failureMessage, removeLedgerEntry} from './ledgerRemove.js';

const response = (status, body) => ({ok: status >= 200 && status < 300, status,
  json: async () => { if (body === undefined) throw SyntaxError('no body'); return body; }});

function harness(res) {
  const calls = {fetch: [], refresh: 0, errors: []};
  const fetchFn = async (url, init) => { calls.fetch.push([url, init]); if (res instanceof Error) throw res; return res; };
  const opts = {api: 'http://x', fetchFn, refresh: async () => { calls.refresh++; }, onError: m => calls.errors.push(m)};
  return {calls, opts};
}

test('a failed DELETE keeps the entry (no refresh) and reports the API detail', async () => {
  const {calls, opts} = harness(response(500, {detail: 'database is locked'}));
  assert.equal(await removeLedgerEntry('led 1/a', opts), false);
  assert.equal(calls.refresh, 0);
  assert.deepEqual(calls.errors, ['database is locked']);
  assert.deepEqual(calls.fetch, [['http://x/api/advisor/ledger/led%201%2Fa', {method: 'DELETE'}]]);
});

test('a 404 is reported, not treated as a successful removal', async () => {
  const {calls, opts} = harness(response(404, {detail: 'Ledger entry not found'}));
  assert.equal(await removeLedgerEntry('gone', opts), false);
  assert.deepEqual(calls.errors, ['Ledger entry not found']);
  assert.equal(calls.refresh, 0);
});

test('a failure with no JSON body or a non-string detail falls back to the status', async () => {
  const {calls, opts} = harness(response(502));
  await removeLedgerEntry('e', opts);
  assert.deepEqual(calls.errors, ['Could not remove ledger entry (502)']);
  assert.equal(await failureMessage(response(422, {detail: [{msg: 'bad'}]}), 'fallback'), 'fallback');
});

test('a network error is reported and nothing is refreshed', async () => {
  const {calls, opts} = harness(new TypeError('Failed to fetch'));
  assert.equal(await removeLedgerEntry('e', opts), false);
  assert.deepEqual(calls.errors, ['Failed to fetch']);
  assert.equal(calls.refresh, 0);
});

test('a successful DELETE refreshes the report and reports no error', async () => {
  const {calls, opts} = harness(response(200, {deleted: 'e'}));
  assert.equal(await removeLedgerEntry('e', opts), true);
  assert.equal(calls.refresh, 1);
  assert.deepEqual(calls.errors, []);
  assert.equal(await deleteLedgerEntry('e', {fetchFn: async () => response(204)}), true);
});
