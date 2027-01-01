"""The PreToolUse safety hook matches paths against the project root, not the agent's current directory.

Claude Code's hook input `cwd` follows the agent's shell, so after `cd src` it is a subdirectory.
Paths made relative to it no longer match the manifest's repository-relative component patterns,
and an edit to ASIL B code was classified as QM and allowed without a requirement.
"""
import json

from backend.safety.hook import run

FILE = 'src/brake/torque.c'


def _project(tmp_path, *, git=False):
    root = tmp_path / 'repo'
    (root / 'src' / 'brake').mkdir(parents=True)
    if git:
        (root / '.git').mkdir()
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'components': [{'name': 'brake', 'asil': 'B', 'paths': ['src/brake']}]}))
    return root, {'AGENT_TRACER_SAFETY_MANIFEST': str(manifest)}


def _edit(cwd, path):
    return {'tool_name': 'Edit', 'cwd': str(cwd), 'tool_input': {'file_path': str(path)}}


def test_blocks_asil_edit_when_cwd_is_a_subdirectory_of_claude_project_dir(tmp_path):
    root, env = _project(tmp_path)
    env['CLAUDE_PROJECT_DIR'] = str(root)
    code, message = run(_edit(root / 'src', root / FILE), env)
    assert code == 2
    assert f'{FILE} is ASIL B code' in message


def test_blocks_asil_edit_when_cwd_is_a_subdirectory_of_a_git_checkout(tmp_path):
    root, env = _project(tmp_path, git=True)
    code, message = run(_edit(root / 'src' / 'brake', root / FILE), env)
    assert code == 2
    assert f'{FILE} is ASIL B code' in message


def test_relative_patch_paths_resolve_against_cwd(tmp_path):
    root, env = _project(tmp_path)
    env['CLAUDE_PROJECT_DIR'] = str(root)
    patch = {'tool_name': 'apply_patch', 'cwd': str(root / 'src'),
             'tool_input': {'input': '*** Update File: brake/b.c\n+x\n'}}
    code, message = run(patch, env)
    assert code == 2
    assert 'src/brake/b.c is ASIL B code' in message


def test_session_requirements_file_is_read_from_the_project_root(tmp_path):
    root, env = _project(tmp_path)
    (root / '.agent-safety.json').write_text(json.dumps({'requirements': ['SWR-1']}))
    code, message = run(_edit(root / 'src', root / FILE), env)
    assert code == 0
    assert 'must cite a requirement' not in message
    assert 'not cross-checked' in message  # no baseline configured, so the ID is only warned about


def test_cwd_at_root_still_behaves_as_before(tmp_path):
    root, env = _project(tmp_path)
    assert run(_edit(root, root / FILE), env)[0] == 2
    assert run(_edit(root, root / 'docs' / 'a.md'), env)[0] == 0
    assert run(_edit(root, root / FILE), dict(env, AGENT_SAFETY_REQUIREMENTS='SWR-1'))[0] == 0
