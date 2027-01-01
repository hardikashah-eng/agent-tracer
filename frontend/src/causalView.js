// Pure helpers for the Context Influence Lab (CausalExplorer in main.jsx).
// The provenance API (backend/causal.py provenance()) returns every item id as a
// string, while snapshot messages keep whatever id the producer sent: numbers
// survive snapshot_context() and external ingest unchanged. Compare ids as
// strings so a numeric message id still finds its provenance items.
export function sameMessageId(a,b){return a!=null&&b!=null&&String(a)===String(b)}

// "Observed in" text for one snapshot message: every model boundary whose prompt
// carried any version of that message, or an em dash when none is known.
export function observedIn(items,id){
 const seen=(items||[]).filter(n=>sameMessageId(n.id,id)).flatMap(n=>n.seen_in||[]);
 return seen.map(x=>x.model+' #'+x.seq).join(', ')||'—';
}
