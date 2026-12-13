"""Build hook: bundle the compiled React UI into the wheel so `agent-tracer open` needs no Node.

All metadata lives in pyproject.toml. Set AGENT_TRACER_SKIP_UI_BUILD=1 to build an API-only wheel.
"""
import os
import sys
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'tools'))
from bundle_ui import bundle_ui  # noqa: E402


class BuildPyWithUI(build_py):
    def run(self):
        if os.environ.get('AGENT_TRACER_SKIP_UI_BUILD') != '1':
            message = bundle_ui(ROOT)
            if message:
                self.announce(message, level=2)
        super().run()


setup(cmdclass={'build_py': BuildPyWithUI})
