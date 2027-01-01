# HIL suggestions: credit an added line to the function it was added to

## Problem

`backend.hil.core.enclosing_functions` fills in the changed functions that diff hunk
headers miss. It found each added line by searching the current file for the **first**
identical line, then scanned upward for a signature. Code repeats lines all the time
(`std::lock_guard<std::mutex> g(m);`, a log call, `buf.push_back(x);`), so a line added to
`cycle()` was credited to an earlier function such as `configure()` that already had the
same line.

That function set feeds `hil suggest`, the hint in `hil check`, and the suggestion
written into a failed `hil run`:

- hotness came from the wrong function's profile share, so the predicted impact of a lock
  added to the hot `cycle()` (share 0.4) was scored as if it were in `configure()` (0.01):
  0.19 instead of 0.56;
- a HIL profile diff naming `cycle` no longer marked the suggestion as targeted, so the
  fix for the function that actually got slower was not listed first.

## Fix

`_added_lines` reads the unified diff with its hunk numbers and returns each added line
with its line number in the new file. `enclosing_functions` scans upward from that exact
line. It falls back to the old first-identical-line search when the position is unknown
(`*** Update File:` patches have no numbers) or no longer holds the added text (the working
tree changed after the diff was taken, as when `_finish` runs on a job submitted earlier).

The parser counts lines per hunk from the `@@ -a,b +c,d @@` header, so content lines that
start with `---` or `+++` inside a hunk are read as content, and `\ No newline at end of
file` counts for neither side.

## Trade-offs

- The fallback keeps the old behaviour (first identical line) where no position is
  trustworthy; it can still pick an earlier copy there.
- `hil check`'s own score (`score_diff`) still uses only hunk-header function names; it does
  not call `enclosing_functions`. Changing that would change HIL plans, so it is left as a
  follow-up.
- Git's hunk header can still name the previous function (`configure`) for a hunk whose
  context starts above `cycle()`. That name stays in the union; hotness takes the maximum,
  so the hot function now wins.
