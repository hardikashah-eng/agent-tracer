import test from 'node:test';
import assert from 'node:assert/strict';
import {fmtRelChange} from './advisorView.js';

test('relative change of a verification result is signed and rounded', () => {
  assert.equal(fmtRelChange(-0.123), '-12%');
  assert.equal(fmtRelChange(0.05), '+5%');
  assert.equal(fmtRelChange(0), '0%');
});

test('a null relative change (baseline mean 0) is not shown as 0%', () => {
  // evaluate_plan returns relative_change: null when the paired baseline mean is 0,
  // e.g. a tool_failures experiment whose baseline arm had no failures.
  assert.equal(fmtRelChange(null), 'n/a: baseline mean is 0');
  assert.equal(fmtRelChange(undefined), 'n/a: baseline mean is 0');
  assert.notEqual(fmtRelChange(null), '0%');
});
