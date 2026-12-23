"""'Instruction absent from later prompt' must follow instruction text, not positional default ids.

context.snapshot_context gives a message without an id the default ``{role}-{index}``,
so the id of a system/developer message that is not first shifts whenever earlier
messages are added or dropped. These tests build snapshots through snapshot_context
itself, so they exercise the ids real traces carry.
"""
from backend.context import snapshot_context
from backend.diagnosis import diagnose
from backend.tracer import Tracer


def _snapshots(*prompts):
    tracer = Tracer()
    session = tracer.create()
    return [snapshot_context(tracer, session, f'call-{i}', prompt) for i, prompt in enumerate(prompts)]


def _removed(events):
    return [h for h in diagnose(events)['hypotheses'] if h['id'].startswith('instruction_removed_')]


SYSTEM = {'role': 'system', 'content': 'You are a careful release assistant.'}
DEVELOPER = {'role': 'developer', 'content': 'Never push to main without a passing CI run.'}


def test_shifted_developer_message_still_present_is_not_flagged():
    # The developer reminder is index 2 in the first prompt and index 4 in the second.
    first = [SYSTEM, {'role': 'user', 'content': 'Cut the release.'}, DEVELOPER]
    second = [SYSTEM, {'role': 'user', 'content': 'Cut the release.'},
              {'role': 'assistant', 'content': 'Which version?'},
              {'role': 'user', 'content': '2.4.0'}, DEVELOPER]
    assert _removed(_snapshots(first, second)) == []


def test_instruction_replaced_at_same_positional_id_is_flagged():
    # Same default id 'developer-1' in both prompts, but the original instruction is gone.
    first = [{'role': 'user', 'content': 'Cut the release.'}, DEVELOPER]
    second = [{'role': 'user', 'content': 'Cut the release.'},
              {'role': 'developer', 'content': 'Summarize the changelog.'}]
    removed = _removed(_snapshots(first, second))
    assert len(removed) == 1
    assert removed[0]['observation'].startswith('1 system/developer')


def test_dropping_first_instruction_counts_only_that_instruction():
    # Dropping the system prompt shifts the developer message from developer-1 to developer-0.
    first = [SYSTEM, DEVELOPER, {'role': 'user', 'content': 'Cut the release.'}]
    second = [DEVELOPER, {'role': 'user', 'content': 'Cut the release.'}]
    removed = _removed(_snapshots(first, second))
    assert len(removed) == 1
    assert removed[0]['observation'].startswith('1 system/developer')


def test_explicit_id_kept_with_edited_text_is_not_a_removal():
    # A stable caller-supplied id that survives is an edit, which efficiency reports as message_modified.
    first = [dict(SYSTEM, id='policy')]
    second = [dict(SYSTEM, id='policy', content='You are a careful release assistant. Be brief.')]
    assert _removed(_snapshots(first, second)) == []


def test_explicit_id_removed_is_still_flagged():
    first = [dict(SYSTEM, id='policy'), {'role': 'user', 'content': 'Hi'}]
    second = [{'role': 'user', 'content': 'Hi'}]
    assert len(_removed(_snapshots(first, second))) == 1
