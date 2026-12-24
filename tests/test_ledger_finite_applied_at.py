"""POST /api/advisor/ledger must refuse a non-finite applied_at instead of storing it.

The request body is parsed with json.loads, which accepts NaN, Infinity, -Infinity and
out-of-range literals such as 1e999 (read as inf). LedgerRequest.applied_at was a plain float,
so such a value reached make_entry and was written to the ledger table. Every response that
carries the ledger (the POST itself, GET /api/advisor/ledger, GET /api/advisor and
GET /api/sessions/{id}/advisor) then failed to serialize and returned 500 until the row was
removed by hand, and the UI could not list the entry to delete it.
"""
import ast
import json
import math
from pathlib import Path

import pytest

MAIN = Path(__file__).resolve().parent.parent / 'backend' / 'main.py'
NON_FINITE_BODIES = ('NaN', 'Infinity', '-Infinity', '1e999')


class Refused(Exception):
    """Stand-in for fastapi.HTTPException, so these tests run without FastAPI installed."""

    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def finite_applied_at():
    """Build finite_applied_at from backend/main.py's source, so this runs without FastAPI."""
    tree = ast.parse(MAIN.read_text(encoding='utf-8'))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'finite_applied_at')
    namespace = {'math': math, 'HTTPException': Refused}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(MAIN), 'exec'), namespace)
    return namespace['finite_applied_at']


@pytest.mark.parametrize('literal', NON_FINITE_BODIES)
def test_non_finite_applied_at_is_refused_with_422(literal):
    value = json.loads(f'{{"applied_at": {literal}}}')['applied_at']
    assert not math.isfinite(value)  # json.loads really does hand these over
    with pytest.raises(Refused) as refused:
        finite_applied_at()(value)
    assert refused.value.status_code == 422
    json.dumps({'detail': refused.value.detail}, allow_nan=False)  # the 422 body itself can be rendered


def test_finite_and_missing_applied_at_pass_through():
    check = finite_applied_at()
    assert check(None) is None
    assert check(2000.0) == 2000.0
    assert check(0.0) == 0.0


def test_route_checks_applied_at_before_anything_is_stored():
    source = MAIN.read_text(encoding='utf-8')
    route = source[source.index("def advisor_ledger_add("):]
    assert route.index('finite_applied_at(req.applied_at)') < route.index('ledger_store.add(')


def test_api_refuses_non_finite_applied_at_and_ledger_stays_readable():
    pytest.importorskip('fastapi')
    from fastapi.testclient import TestClient

    from backend.main import app, ledger_store
    from backend.tracer import tracer

    created = []
    before = {e['id'] for e in ledger_store.list()}
    try:
        for _ in range(3):
            s = tracer.create({'agent': 'finite-bot'})
            created.append(s)
            for _ in range(2):
                tracer.emit(s, 'tool.before', 'get_issue', {'arguments': {'k': 1}})
                tracer.emit(s, 'tool.error', 'get_issue', {'error': 'bad'})
        with TestClient(app) as client:
            for literal in NON_FINITE_BODIES:
                body = f'{{"recommendation_id": "failure_loop:get_issue", "applied_at": {literal}}}'
                response = client.post('/api/advisor/ledger', content=body,
                                       headers={'Content-Type': 'application/json'})
                assert response.status_code == 422, literal
            assert {e['id'] for e in ledger_store.list()} == before
            assert client.get('/api/advisor/ledger').status_code == 200
            assert client.get('/api/advisor').status_code == 200
            ok = client.post('/api/advisor/ledger', json={'recommendation_id': 'failure_loop:get_issue', 'applied_at': 2000})
            assert ok.status_code == 200 and ok.json()['applied_at'] == 2000
    finally:
        for s in created:
            tracer.sessions.pop(s.id, None)
        for e in ledger_store.list():
            if e['id'] not in before:
                ledger_store.delete(e['id'])
