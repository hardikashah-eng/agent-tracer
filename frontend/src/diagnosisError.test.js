import test from 'node:test';
import assert from 'node:assert/strict';
import {detailText, diagnosisErrorMessage, readDiagnosisError} from './diagnosisError.js';

const response = (status, text) => ({status, text: async () => text});

test('a missing session shows the server detail, not only the status', async () => {
  assert.equal(await readDiagnosisError(response(404, '{"detail":"Session not found"}')), 'Diagnosis failed (404): Session not found');
});

test('validation detail lists each field with its message', () => {
  const body = {detail: [{loc: ['query', 'limit'], msg: 'Input should be less than 1000', type: 'less_than'}, {loc: ['body', 'pairs', 0, 'trial_id'], msg: 'Field required'}]};
  assert.equal(diagnosisErrorMessage(422, body), 'Diagnosis failed (422): limit: Input should be less than 1000; pairs.0.trial_id: Field required');
});

test('items without a field keep their message; empty items are skipped', () => {
  assert.equal(detailText([{loc: ['body'], msg: 'Invalid JSON'}, {msg: ''}, null, 'plain']), 'Invalid JSON; plain');
});

test('non-JSON or detail-less bodies fall back to the status alone', async () => {
  assert.equal(await readDiagnosisError(response(500, 'Internal Server Error')), 'Diagnosis failed (500)');
  assert.equal(await readDiagnosisError(response(502, '<html>Bad gateway</html>')), 'Diagnosis failed (502)');
  assert.equal(await readDiagnosisError(response(500, '{}')), 'Diagnosis failed (500)');
  assert.equal(await readDiagnosisError(response(500, '{"detail":"   "}')), 'Diagnosis failed (500)');
  assert.equal(await readDiagnosisError(response(500, '[1,2]')), 'Diagnosis failed (500)');
  assert.equal(diagnosisErrorMessage(500, {detail: {code: 7}}), 'Diagnosis failed (500)');
});

test('a body that cannot be read still yields a message', async () => {
  const broken = {status: 503, text: async () => { throw new Error('stream aborted'); }};
  assert.equal(await readDiagnosisError(broken), 'Diagnosis failed (503)');
});

test('very long detail is clipped', () => {
  const text = detailText('x'.repeat(1000));
  assert.equal(text.length, 300);
  assert.ok(text.endsWith('…'));
});

test('the Diagnosis panel builds its error text from the response body', async () => {
  const {readFile} = await import('node:fs/promises');
  const source = await readFile(new URL('./DiagnosisPanel.jsx', import.meta.url), 'utf8');
  assert.match(source, /import \{readDiagnosisError\} from '\.\/diagnosisError\.js'/);
  assert.match(source, /throw Error\(await readDiagnosisError\(response\)\)/);
  assert.doesNotMatch(source, /throw Error\(`Diagnosis failed \(\$\{response\.status\}\)`\)/);
});
