"""Locate the compiled UI: explicit directory, the copy bundled in the package, or a repo build."""
import os
from pathlib import Path

PACKAGE_UI = Path(__file__).resolve().parent / 'ui'
REPO_DIST = Path(__file__).resolve().parent.parent / 'frontend' / 'dist'


def find_ui_dir(env=None):
    """Return the first directory holding index.html, or None when no UI is built."""
    env = os.environ if env is None else env
    explicit = env.get('AGENT_TRACER_UI_DIR')
    candidates = [Path(explicit).expanduser()] if explicit else [PACKAGE_UI, REPO_DIST]
    for candidate in candidates:
        if (candidate / 'index.html').is_file():
            return candidate
    return None
