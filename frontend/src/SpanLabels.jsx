import React,{useCallback,useEffect,useState} from 'react';
import {labelsFor,labelsQuery} from './labels.js';
import {labelRequest,labelText} from './labels.js';
import {saveLabel,removeLabel} from './labelRequests.js';
// Human labels on one call: quick correct/wrong verdicts or any name and value, stored beside the trace.
export default function SpanLabels({sid,api='',callId}) {
 const [labels,setLabels]=useState([]),[name,setName]=useState('correct'),[value,setValue]=useState(''),[comment,setComment]=useState(''),[error,setError]=useState('');
 const base=`${api}/api/sessions/${encodeURIComponent(sid)}/labels`;
 const load=useCallback(()=>fetch(`${base}${labelsQuery(callId)}`).then(r=>r.ok?r.json():[]).then(list=>setLabels(labelsFor(list,callId))).catch(()=>setError('Could not load labels.')),[base,callId]);
 useEffect(()=>{if(sid&&callId)load()},[sid,callId,load]);
 const add=async(n,v,c)=>{const req=labelRequest(n,v,c,callId);if(req.error){setError(req.error);return}const res=await saveLabel(base,req.body);if(res.error){setError(res.error);return}setError('');setValue('');setComment('');load()};
 // A failed delete keeps the list as it is and says why; only a confirmed delete reloads.
 const remove=async id=>{const res=await removeLabel(base,id);if(res.error){setError(res.error);return}setError('');load()};
 if(!sid)return <p>Labels need a saved session.</p>;
 return <div className="span-labels"><p>Labels are your own judgements, stored beside the trace (the trace itself is not changed). Export them with <code>python -m backend.labels export</code>.</p>
  <div><button onClick={()=>add('correct','true',comment)}>Mark correct</button> <button onClick={()=>add('correct','false',comment)}>Mark wrong</button></div>
  <form onSubmit={e=>{e.preventDefault();add(name,value,comment)}}><label>Name <input aria-label="Label name" value={name} onChange={e=>setName(e.target.value)}/></label> <label>Value <input aria-label="Label value" placeholder="true, 0.8 or a category" value={value} onChange={e=>setValue(e.target.value)}/></label> <label>Comment <input aria-label="Label comment" value={comment} onChange={e=>setComment(e.target.value)}/></label> <button type="submit">Add label</button></form>
  {error&&<p role="alert">{error}</p>}
  {labels.length?<ul>{labels.map(l=><li key={l.id}>{labelText(l)} <button aria-label={`Delete label ${l.name}`} onClick={()=>remove(l.id)}>Delete</button></li>)}</ul>:<p>No labels on this call yet.</p>}</div>;
}
