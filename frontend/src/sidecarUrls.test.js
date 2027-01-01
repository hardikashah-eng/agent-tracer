import test from 'node:test';
import assert from 'node:assert/strict';
import {sessionSocketUrl} from './sidecarUrls.js';

const page = 'http://localhost:5173/sidecar.html?session=s1';

test('origin-only base keeps the root WebSocket path', () => {
  assert.equal(sessionSocketUrl('http://127.0.0.1:8000', 's1', page), 'ws://127.0.0.1:8000/ws/sessions/s1');
  assert.equal(sessionSocketUrl('https://tracer.example', 's1', page), 'wss://tracer.example/ws/sessions/s1');
});

test('path-prefixed base keeps its prefix, like the HTTP requests do', () => {
  assert.equal(sessionSocketUrl('https://example.test/tracer', 's1', page), 'wss://example.test/tracer/ws/sessions/s1');
  assert.equal(sessionSocketUrl('http://example.test/a/b/', 's1', page), 'ws://example.test/a/b/ws/sessions/s1');
});

test('relative base resolves against the page instead of throwing', () => {
  assert.equal(sessionSocketUrl('/tracer', 's1', page), 'ws://localhost:5173/tracer/ws/sessions/s1');
  assert.equal(sessionSocketUrl('/tracer', 's1', 'https://host.example/ui/sidecar.html'), 'wss://host.example/tracer/ws/sessions/s1');
});

test('session id is encoded and base query or hash is dropped', () => {
  assert.equal(sessionSocketUrl('http://h.example/p?x=1#y', 'a b/c', page), 'ws://h.example/p/ws/sessions/a%20b%2Fc');
});
