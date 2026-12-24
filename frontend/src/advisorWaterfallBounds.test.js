import test from 'node:test';
import assert from 'node:assert/strict';
import {waterfall} from './advisorView.js';

const inside = r => {
  assert.ok(r.left >= 0, `left ${r.left} < 0`);
  assert.ok(r.left + r.width <= 100 + 1e-9, `left+width ${r.left + r.width} > 100`);
  assert.ok(r.width > 0, `width ${r.width} not visible`);
};

test('a zero-length call at the end of the session stays inside the track', () => {
  const {rows} = waterfall([
    {kind: 'llm', seq: 1, name: 'plan', start_ms: 0, duration_ms: 1000},
    {kind: 'tool', seq: 2, name: 'done', start_ms: 1000, duration_ms: 0},
  ]);
  rows.forEach(inside);
  assert.equal(rows[1].width, 0.3);
  assert.ok(Math.abs(rows[1].left - 99.7) < 1e-9);
});

test('a very short call ending at the session end keeps its minimum width without overflowing', () => {
  const {rows} = waterfall([
    {kind: 'llm', seq: 1, name: 'a', start_ms: 0, duration_ms: 9999},
    {kind: 'tool', seq: 2, name: 'b', start_ms: 9999, duration_ms: 1},
  ]);
  rows.forEach(inside);
  assert.equal(rows[1].width, 0.3);
});

test('a call that starts before the recorded session start is cut at 0', () => {
  const {rows} = waterfall([
    {kind: 'tool', seq: 1, name: 'early', start_ms: -500, duration_ms: 1000},
    {kind: 'llm', seq: 2, name: 'plan', start_ms: 500, duration_ms: 500},
  ]);
  rows.forEach(inside);
  assert.equal(rows[0].left, 0);
  assert.equal(rows[0].width, 50); // only the 0..500 ms part of a 1000 ms span is on the axis
  assert.equal(rows[0].duration, 1000); // the label still shows the real duration
  assert.equal(rows[1].left, 50);
  assert.equal(rows[1].width, 50);
});

test('a call entirely before the session start shows as a minimum-width bar at 0', () => {
  const {rows} = waterfall([
    {kind: 'tool', seq: 1, name: 'stale', start_ms: -800, duration_ms: 100},
    {kind: 'llm', seq: 2, name: 'plan', start_ms: 0, duration_ms: 2000},
  ]);
  rows.forEach(inside);
  assert.equal(rows[0].left, 0);
  assert.equal(rows[0].width, 0.3);
});

test('ordinary bars are unchanged', () => {
  const {rows} = waterfall([
    {kind: 'llm', seq: 1, name: 'a', start_ms: 0, duration_ms: 400},
    {kind: 'tool', seq: 2, name: 'b', start_ms: 400, duration_ms: 600},
  ]);
  assert.deepEqual(rows.map(r => [r.left, r.width]), [[0, 40], [40, 60]]);
});
