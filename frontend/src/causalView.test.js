import test from 'node:test';import assert from 'node:assert/strict';import {observedIn,sameMessageId} from './causalView.js';
// Shape returned by GET /api/sessions/{sid}/provenance: ids are always strings.
const items=[{id:'1',hash:'a',seen_in:[{model:'planner',seq:3}]},{id:'1',hash:'b',seen_in:[{model:'planner',seq:7}]},{id:'m2',hash:'c',seen_in:[{model:'coder',seq:7}]}];
test('numeric snapshot message ids find their string provenance ids',()=>{assert.equal(observedIn(items,1),'planner #3, planner #7')});
test('string ids still match as before',()=>{assert.equal(observedIn(items,'m2'),'coder #7');assert.equal(observedIn(items,'1'),'planner #3, planner #7')});
test('unknown, missing ids and a graph not loaded yet show an em dash',()=>{assert.equal(observedIn(items,99),'—');assert.equal(observedIn(items,undefined),'—');assert.equal(observedIn(undefined,1),'—');assert.equal(observedIn([{id:'x'}],'x'),'—')});
test('null and undefined never match each other or the strings "null"/"undefined"',()=>{assert.equal(sameMessageId(undefined,undefined),false);assert.equal(sameMessageId(null,'null'),false);assert.equal(sameMessageId(0,'0'),true)});
