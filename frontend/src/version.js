// The UI shows the version the server reports (GET /api/version), which reads pyproject.toml's
// [project] version through backend/version.py. Nothing in the UI hard-codes a version.
export const VERSION_URL='/api/version';
export async function loadVersion(fetchImpl=globalThis.fetch){try{const r=await fetchImpl(VERSION_URL);if(!r.ok)return '';const body=await r.json();return typeof body?.version==='string'?body.version:''}catch{return ''}}
export function versionLabel(version){return version?`Agent Tracer ${version}`:'Agent Tracer'}
