"""Context snapshots: capture the actual outbound model messages separately from state."""
import copy
import json
import hashlib

# Provider fields that carry prompt tokens besides `content`. OpenAI-style assistant
# turns that call tools send `content: None` and put the calls here.
_CALL_FIELDS = ('tool_calls', 'function_call')


def _serialize(msg):
    """Text that stands for everything the message sends to the model.

    `content: None` (an assistant tool-call turn) counts as no text rather than the
    JSON literal "null", and any tool/function call the message carries is appended
    as JSON so it is counted, hashed and diffed. Plain messages serialize exactly
    as before, so their hashes and estimates do not change.
    """
    content = msg.get('content')
    if content is None:
        text = ''
    elif isinstance(content, str):
        text = content
    else:
        text = json.dumps(content, ensure_ascii=False, default=str)
    calls = {k: msg[k] for k in _CALL_FIELDS if msg.get(k)}
    if not calls:
        return text
    extra = json.dumps(calls, ensure_ascii=False, default=str, sort_keys=True)
    return f'{text}\n{extra}' if text else extra


def snapshot_context(tracer, session, label, messages, state=None, provenance=None, *, call_id=None, goal=None):
    """Call immediately before sending messages to a model; counts are estimates, not tokenizer output."""
    parts = []
    for i, msg in enumerate(messages):
        serialized = _serialize(msg)
        role = msg.get('role', 'unknown')
        category = msg.get('category') or ('tool' if role == 'tool' else 'system' if role in ('system', 'developer') else 'conversation')
        parts.append({'id': msg.get('id', f'{role}-{i}'), 'role': role, 'category': category,
                      'content': serialized, 'chars': len(serialized), 'estimated_tokens': max(1, (len(serialized)+3)//4),
                      'source': msg.get('source', provenance),
                      'source_id': msg.get('source_id', msg.get('source', provenance)),
                      'source_type': msg.get('source_type', category),
                      'source_event_seq': msg.get('source_event_seq'),
                      'goal_ids': copy.deepcopy(msg.get('goal_ids', [])),
                      'content_hash': hashlib.sha256(serialized.encode('utf-8')).hexdigest()})
    return tracer.emit(session, 'context.snapshot', label, {
        'call_id': call_id, 'goal': copy.deepcopy(goal),
        'messages': parts, 'state': copy.deepcopy(state or {}),
        'estimated_tokens': sum(p['estimated_tokens'] for p in parts),
        'note': 'Token counts are approximate; actual provider tokenization may differ.'})
