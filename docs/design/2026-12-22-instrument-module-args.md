# Pass arguments to a module run with `python -m backend.instrument -m`

## Problem

The auto-instrument runner documents two forms:

```bash
python -m backend.instrument my_agent.py --its-own-args
python -m backend.instrument -m my_package.agent
```

The script form passes everything after the script path to the script. The module form passed
nothing: `-m` was an ordinary option that took one value, so any word after the module name went
back to the runner's own parser.

- `-m pkg.agent input.txt` read `input.txt` as a script path and stopped with
  "give a script path or -m module".
- `-m pkg.agent --verbose` stopped with "unrecognized arguments: --verbose".
- `-m pkg.agent --url x` silently changed the runner's server URL instead of passing `--url x`
  to the agent.

So no module that takes command-line arguments could be traced this way, though `python -m`
itself passes them.

## Change

- `-m` takes the rest of the command line (`nargs=argparse.REMAINDER`): the first word is the
  module, the others become its `sys.argv[1:]`, as with `python -m`.
- Python also accepts the attached form `-mpkg.agent`. argparse would read only the module name
  that way, so the runner first rewrites `-mNAME` as `-m NAME`, looking only at the runner's own
  options before it (`--url` and its prefixes take a value). After the first other word, the
  script path, it does not rewrite anything, so a script's own `-mX` argument stays as it is.
- `-m` with no module name, or an empty one, is still the usage error
  "give a script path or -m module".

## Trade-offs and assumptions

- Runner options must come before `-m`, as interpreter options come before `python -m`. A runner
  option after the module name now goes to the module. Before this change that order raised an
  error or changed the runner (`--url`), so no working command line loses meaning.
- The attached-form scan knows the runner's one option that takes a value (`--url`). A new
  option that takes a value must be added to that scan.

## Tests

`tests/test_instrument_module_args.py` (no FastAPI import): module arguments that are words,
flags, the runner's own option names and a second `-m`; the attached form; runner options before
`-m`; a script's own `-m` argument left alone; and the usage errors. On `main`, 9 of its 13
cases fail.
