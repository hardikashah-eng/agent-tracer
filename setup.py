"""Build hook: bundle the compiled React UI into the wheel so `agent-tracer open` needs no Node.

All metadata lives in pyproject.toml. Set AGENT_TRACER_SKIP_UI_BUILD=1 to build an API-only wheel:
backend/ui is then left out even if an earlier bundle left it on disk.
"""
import logging
import shutil
import sys
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'tools'))
from bundle_ui import bundle_ui, skip_requested, without_ui  # noqa: E402


class BuildPyWithUI(build_py):
    def run(self):
        # A UI copied into the build directory by an earlier build stays there and goes into the
        # wheel; clear it so the wheel holds what backend/ui holds now, or no UI at all.
        stale = Path(self.build_lib) / 'backend' / 'ui'
        if stale.is_dir():
            shutil.rmtree(stale)
        if not skip_requested():
            message = bundle_ui(ROOT)
            if message:
                # setuptools logs through `logging`, where level 2 is below DEBUG and never shown.
                self.announce(message, level=logging.WARNING)
        super().run()

    def find_data_files(self, package, src_dir):
        files = super().find_data_files(package, src_dir)
        if not skip_requested():
            return files
        # setuptools also finds backend/ui as a namespace package (backend.ui, backend.ui.assets),
        # so filter by directory for every package, not only for `backend`.
        return without_ui(files, Path(self.get_package_dir('backend')) / 'ui')


setup(cmdclass={'build_py': BuildPyWithUI})
