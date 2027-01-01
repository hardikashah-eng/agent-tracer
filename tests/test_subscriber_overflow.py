"""A live viewer that falls behind must be told to resync, not silently stop receiving events.

Tracer.emit hands each event to every WebSocket subscriber queue with put_nowait. When one
viewer's queue is full, that viewer used to be dropped from the subscriber set with nothing
left in its queue to say so: the socket stayed open, the handler drained the stale backlog
and then waited forever, and the timeline and status pill froze while showing "connected".
"""
import asyncio

from backend import tracer as tracer_module
from backend.tracer import Tracer


def _drain(q):
    items = []
    while not q.empty():
        items.append(q.get_nowait())
    return items


def _marker():
    marker = getattr(tracer_module, 'SUBSCRIBER_RESYNC', None)
    assert marker is not None, 'backend.tracer must expose a resync marker for overflowing subscribers'
    return marker


def test_overflowing_subscriber_gets_a_resync_marker_instead_of_stale_events():
    tracer = Tracer()
    session = tracer.create()
    slow, fast = asyncio.Queue(maxsize=2), asyncio.Queue(maxsize=100)
    session.subscribers.update({slow, fast})

    for i in range(5):
        tracer.emit(session, 'tool.before', f'tool-{i}', {'arguments': {}})

    # The fast viewer is unaffected and sees every event in order.
    assert [e['seq'] for e in _drain(fast)] == [1, 2, 3, 4, 5]
    # The slow viewer is unsubscribed, and its queue now says "resync" and nothing else, so
    # its handler wakes at once and can send a fresh snapshot instead of waiting forever.
    assert slow not in session.subscribers
    assert _drain(slow) == [_marker()]


def test_resync_marker_is_queued_once_and_later_events_do_not_reach_the_dropped_queue():
    tracer = Tracer()
    session = tracer.create()
    slow = asyncio.Queue(maxsize=1)
    session.subscribers.add(slow)

    tracer.emit(session, 'agent.start', 'a')
    tracer.emit(session, 'llm.before', 'a')      # overflow: marker replaces the backlog
    tracer.emit(session, 'agent.completed', 'a')  # the queue is no longer subscribed

    assert session.status == 'completed'
    assert _drain(slow) == [_marker()]


def test_resubscribed_queue_receives_events_again():
    tracer = Tracer()
    session = tracer.create()
    slow = asyncio.Queue(maxsize=1)
    session.subscribers.add(slow)
    tracer.emit(session, 'agent.start', 'a')
    tracer.emit(session, 'llm.before', 'a')
    assert _drain(slow) == [_marker()]

    # What the WebSocket handler does after sending a fresh snapshot.
    session.subscribers.add(slow)
    event = tracer.emit(session, 'llm.after', 'a')
    assert _drain(slow) == [event]

