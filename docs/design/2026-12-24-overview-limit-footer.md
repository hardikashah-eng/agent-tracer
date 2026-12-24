# Overview footer counts the rows it lists

## Problem

`python -m backend.overview` lists at most `--limit` runs (default 20), newest first. Its last
line printed `{matched} of {total} sessions shown`, where `matched` is every run that passed the
filters, before the limit. With 143 runs in the store the table listed 20 rows and then said
`143 of 143 sessions shown`, so nothing told the reader that 123 runs were left out or that
`--limit` would bring them in. The Markdown format had the same count (`143 of 143 sessions.`).
The JSON output and `/api/overview` were already right: they return `matched` and `total` next
to the cut `sessions` list.

## Change

One helper, `_count_line`, writes the footer for both formats.

- Every match listed: the text is unchanged (`2 of 3 sessions shown (completed 1, failed 2).`),
  so existing scripts and docs that read it keep working.
- The limit cut the list: `20 of 143 matching sessions shown; 143 in total (completed 120,
  failed 23). Raise --limit to see more.` The Markdown footer reads the same without "shown"
  and without the status breakdown, as before.

## Trade-offs

- The cut-list footer is a new sentence shape rather than a fourth number squeezed into the old
  one; anything parsing `N of M sessions shown` still matches the uncut case, and a cut list now
  reads differently on purpose.
- The `--limit` hint names a CLI flag inside `to_table`/`to_markdown`; only the CLI calls these.
- The status breakdown stays over all stored runs (as before), not over the matches.
