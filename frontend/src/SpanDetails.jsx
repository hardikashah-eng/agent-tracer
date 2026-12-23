import React,{useState} from 'react';
import GoalProvenance from './GoalProvenance';
import SpanLabels from './SpanLabels';
import {spanInsights} from './spanInsights.js';
import {spanStatusText} from './flame.js';
const show=v=>v===null||v===undefined?'Not captured':v;
const json=v=>JSON.stringify(v,null,2);
export default function SpanDetails({span,events,onSelect,onClose,sid,api}) {
 const [tab,setTab]=useState('Overview');
 const info=spanInsights(span,events),u=info.usage;
 const tabs=['Overview','Tokens & cost','Content','Context changes','Decision evidence','Goal & provenance','Labels'];
 return <aside className="span-drawer" aria-label="Operation details"><div className="span-heading"><h4>{span.name} · {span.family}</h4><button onClick={onClose} aria-label="Close operation details">Close</button></div><p aria-live="polite">{spanStatusText(span).long} Observed duration: {(span.duration*1000).toFixed(1)} ms.</p><div className="span-tabs" role="tablist" aria-label="Operation insights">{tabs.map(t=><button key={t} id={`span-tab-${t.replaceAll(' ','-')}`} role="tab" aria-selected={t===tab} aria-controls="span-tab-panel" onClick={()=>setTab(t)}>{t}</button>)}</div><div role="tabpanel" id="span-tab-panel" aria-labelledby={`span-tab-${tab.replaceAll(' ','-')}`}>
 {tab==='Labels'&&<SpanLabels sid={sid} api={api} callId={span.id}/>}
 {tab==='Goal & provenance'&&<GoalProvenance span={span} events={events} context={info.context} onSelect={onSelect}/>}
 {tab==='Overview'&&<><dl><dt>Call ID</dt><dd>{span.id}</dd><dt>Parent</dt><dd>{span.parent||'Not supplied'}{span.invalidParent?' (cycle detected)':''}</dd><dt>Model</dt><dd>{show(info.model)}</dd><dt>Attempt</dt><dd>{show(info.attempt)}</dd><dt>Retry of</dt><dd>{show(info.retryOf)}</dd></dl>{span.finish?.error&&<pre>{json(span.finish.error)}</pre>}<button onClick={()=>onSelect?.(span.event)}>Inspect start event #{span.event.seq}</button>{span.finish&&<button onClick={()=>onSelect?.(span.finish)}>Inspect end event #{span.finish.seq}</button>}</>}
 {tab==='Tokens & cost'&&<><dl>{Object.entries({Input:u.input,Output:u.output,Total:u.total,'Cached input (subset)':u.cached,'Reasoning output (subset)':u.reasoning,'Cost (USD)':u.cost}).map(([k,v])=><React.Fragment key={k}><dt>{k}</dt><dd>{show(v)}</dd></React.Fragment>)}</dl><p>Provider-reported counts only. Cached and reasoning tokens are subsets; they are not added again. Missing values are not zero.</p>{info.messages.length>0&&<><h4>Context contribution estimates</h4><p>{info.contextAttribution} · character-based estimates, not billed tokens.</p><ul>{info.messages.map((m,i)=><li key={i}>{m.source||m.id||m.role}: {show(m.estimated_tokens)} estimated tokens</li>)}</ul></>}</>}
 {tab==='Content'&&<><h4>Captured start payload</h4><pre>{json(span.event.payload)}</pre><h4>Captured completion payload</h4><pre>{span.finish?json(span.finish.payload):'Awaiting completion or completion was not captured.'}</pre><h4>Associated prompt snapshot</h4><p>{info.contextAttribution}</p><pre>{info.context?json(info.messages):'No snapshot captured.'}</pre></>}
 {tab==='Context changes'&&<><p>{info.contextAttribution}</p>{info.context?<>{info.prior?<><p>Snapshot #{info.prior.seq} → #{info.context.seq}: +{info.changes.added.length} added · −{info.changes.removed.length} removed · {info.changes.modified.length} modified.</p><pre>{json(info.changes)}</pre></>:<p>No previous snapshot is available for comparison.</p>}</>:<p>No context snapshot available for this operation.</p>}</>}
 {tab==='Decision evidence'&&<><p>Captured plans, decisions, explanations and validation only. Hidden chain-of-thought is unavailable. Reasoning-token counts do not expose reasoning content.</p>{info.evidence.length?info.evidence.map((e,i)=><article key={i}><button onClick={()=>onSelect?.(events.find(x=>x.seq===e.seq))}>Event #{e.seq} · {e.field}</button><pre>{json(e.value)}</pre></article>):<p>No explicit decision evidence captured for this call.</p>}</>}
 </div></aside>
}
