"""Pick the sessions a multi-session report covers (usage, advisor, verification plans)."""


def select_sessions(session_ids, lookup, everything):
    """Sessions named by ``session_ids``, each once, in first-mention order.

    With no IDs, every captured session except analysis results (sessions whose metadata has
    ``analysis``, such as paired-trial or intervention reports). ``lookup(sid)`` returns a session
    or raises (the API raises its 404); ``everything()`` returns all sessions.

    A repeated ID (``?session_id=a&session_id=a``) counts once, as the CLI's repeated ``--session``
    already does; otherwise the report adds that run's tokens, cost and tool calls twice.
    """
    if session_ids:
        return [lookup(sid) for sid in dict.fromkeys(session_ids)]
    return [s for s in everything() if not (s.metadata or {}).get('analysis')]
