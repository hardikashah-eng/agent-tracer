// Builds the sidecar's live-stream WebSocket URL from the same API base that
// its HTTP requests use (`API + '/api/...'`), so a base with a path prefix
// (for example a reverse proxy at /tracer) reaches /tracer/ws/sessions/ID.
// A relative base such as `?api=/tracer` resolves against the page address.
export function sessionSocketUrl(api, sid, pageHref) {
  const url = new URL(api, pageHref);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  url.pathname = url.pathname.replace(/\/+$/, '') + '/ws/sessions/' + encodeURIComponent(sid);
  url.search = '';
  url.hash = '';
  return url.href;
}
