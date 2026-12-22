# Advisor HTML report: embedded JSON that parses

Date: 2026-12-22. Status: implemented in `backend/advisor/report.py`.

## Problem

`to_html` embeds the summary and recommendations in
`<script type="application/json" id="advisor-data">` so scripts and tools can read the numbers
behind the page. The payload was written with `html.escape(json.dumps(...))`.

Script content is raw text in HTML: the browser does not decode character references there. So
`document.getElementById('advisor-data').textContent` returned `{&quot;summary&quot;: ...` and
`JSON.parse` threw. Every report the advisor wrote, including `docs/samples/advisor-report.html`,
carried unreadable data. The HTML escaping was still doing a security job (it stopped a tool name,
session id or error text holding `</script>` from closing the block), so dropping it alone would
have opened an XSS hole.

## Change

`_json_island(value)` writes `json.dumps(value, default=str)` and replaces `<`, `>` and `&` with
the JSON escapes `\u003c`, `\u003e` and `\u0026`. Those characters only ever occur inside JSON
strings, so the escapes parse back to the same text, and the block can no longer contain
`</script` or `<!--`. `ensure_ascii` (the default) already escapes U+2028/U+2029 and other
non-ASCII characters. The sample report is regenerated; only its data line changes and it parses
to the same values as before.

## Trade-offs and assumptions

- Same approach as Django's `json_script` and Jinja's `tojson`; no new dependency.
- The visible page is unchanged: every other user string is still HTML-escaped as before.
- Consumers that worked around the bug by HTML-unescaping the block first still get the same data,
  because the new text contains no `&`.
- The Markdown report is not changed. Table cells there still do not escape `|` in tool names
  (a separate, cosmetic issue).
