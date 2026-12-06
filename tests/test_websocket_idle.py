import asyncio

import pytest
from fastapi import WebSocketDisconnect

from backend import main
from backend.tracer import Tracer


@pytest.mark.asyncio
@pytest.mark.parametrize('expired', [False, True])
async def test_websocket_survives_idle_timeout_or_closes_if_expired(monkeypatch, expired):
    tracer = Tracer()
    session = tracer.create()
    session.paused = True
    session.status = 'paused'
    monkeypatch.setattr(main, 'tracer', tracer)
    real_wait_for = asyncio.wait_for
    calls = 0

    async def fast_wait_for(awaitable, timeout):
        nonlocal calls
        assert timeout == 30
        calls += 1
        if calls == 1:
            if expired:
                tracer.sessions.pop(session.id)
            # Use the real runtime's timeout exception (different on Python 3.10).
            return await real_wait_for(awaitable, timeout=0)
        assert calls == 2
        tracer.emit(session, 'debug.resume', 'resume')
        return await awaitable

    class Socket:
        def __init__(self):
            self.messages = []
            self.close_code = None

        async def accept(self):
            pass

        async def close(self, code):
            self.close_code = code

        async def send_json(self, message):
            self.messages.append(message)
            if message['type'] == 'event':
                raise WebSocketDisconnect()

    sock = Socket()
    monkeypatch.setattr(main.asyncio, 'wait_for', fast_wait_for)
    await main.ws(sock, session.id)
    assert not session.subscribers
    if expired:
        assert [m['type'] for m in sock.messages] == ['snapshot']
        assert sock.close_code == 4404
    else:
        assert [m['type'] for m in sock.messages] == ['snapshot', 'event']
        assert sock.messages[1]['data']['kind'] == 'debug.resume'
        assert sock.close_code is None
