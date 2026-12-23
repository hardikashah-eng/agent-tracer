import test from 'node:test';import assert from 'node:assert/strict';
import {loadVersion,versionLabel,VERSION_URL} from './version.js';
const reply=(status,body)=>async url=>{assert.equal(url,VERSION_URL);return {ok:status<400,status,json:async()=>body}};
test('reads the version the server reports',async()=>{assert.equal(await loadVersion(reply(200,{name:'agent-tracer',version:'2.0.0.dev0'})),'2.0.0.dev0')});
test('falls back to no version when the server cannot say',async()=>{assert.equal(await loadVersion(reply(404,{})),'');assert.equal(await loadVersion(reply(200,{version:2})),'');assert.equal(await loadVersion(async()=>{throw Error('offline')}),'')});
test('label',()=>{assert.equal(versionLabel('2.0.0.dev0'),'Agent Tracer 2.0.0.dev0');assert.equal(versionLabel(''),'Agent Tracer')});
