// Which two context snapshots the Context Evolution Explorer compares, and what changed between them.
// current/baseline are indexes into snapshots; -1 (or out of range) means "latest" / "previous snapshot".
// The first snapshot has no previous one: it is compared with an empty prompt, so everything in it is new.
export function contextComparison(snapshots,current=-1,baseline=-1) {
 const inRange=i=>Number.isInteger(i)&&i>=0&&i<snapshots.length;
 const index=inRange(current)?current:snapshots.length-1;
 const active=snapshots[index]??null;
 const prior=inRange(baseline)?snapshots[baseline]:index>0?snapshots[index-1]:null;
 const messages=active?.payload?.messages||[],previous=prior?.payload?.messages||[];
 const old=new Map(previous.map(m=>[m.id,m])),now=new Map(messages.map(m=>[m.id,m]));
 return {active,prior,messages,old,
  added:messages.filter(m=>!old.has(m.id)),
  removed:previous.filter(m=>!now.has(m.id)),
  changed:messages.filter(m=>old.has(m.id)&&old.get(m.id).content!==m.content),
  tokenDelta:(active?.payload?.estimated_tokens||0)-(prior?.payload?.estimated_tokens||0)};
}
