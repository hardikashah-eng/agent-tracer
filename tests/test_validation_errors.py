"""A request body FastAPI rejects answers 422, not 500, even when the rejected input holds NaN or Infinity."""
import json
import math

import pytest

from backend.validation_errors import json_safe


def test_json_safe_replaces_non_finite_floats_with_their_json_tokens():
    value = {'plan': float('nan'), 'nested': [float('inf'), (-math.inf, 1.5)], 'ok': {'n': 3, 's': 'NaN', 'b': True, 'z': None}}
    assert json_safe(value) == {'plan': 'NaN', 'nested': ['Infinity', ['-Infinity', 1.5]],
                                'ok': {'n': 3, 's': 'NaN', 'b': True, 'z': None}}
    json.dumps(json_safe(value), allow_nan=False)  # strict JSON, as JSONResponse renders it


def test_json_safe_leaves_finite_values_alone():
    value = [{'type': 'missing', 'loc': ['body', 'plan'], 'msg': 'Field required', 'input': {'x': 0.25, 'y': 10 ** 30}}]
    assert json_safe(value) == value


def _post_raw(client, path, body):
    # Raw text: httpx refuses to serialize NaN itself, but Python's json (and so Starlette) reads it.
    return client.post(path, content=body, headers={'content-type': 'application/json'})


@pytest.mark.parametrize(('path', 'body', 'loc', 'echo'), [
    ('/api/advisor/verification/evaluate', '{"plan": NaN}', ['body', 'plan'], 'NaN'),
    ('/api/advisor/verification/evaluate', '{"plan": -Infinity}', ['body', 'plan'], '-Infinity'),
    ('/api/advisor/verification/evaluate', '{"other": Infinity}', ['body', 'plan'], {'other': 'Infinity'}),
])
def test_validation_error_with_non_finite_input_is_a_422(path, body, loc, echo):
    pytest.importorskip('fastapi')
    from fastapi.testclient import TestClient
    from backend.main import app
    with TestClient(app) as client:
        response = _post_raw(client, path, body)
    assert response.status_code == 422
    errors = response.json()['detail']
    assert errors[0]['loc'] == loc
    assert errors[0]['input'] == echo


def test_ordinary_validation_error_keeps_fastapis_shape():
    pytest.importorskip('fastapi')
    from fastapi.testclient import TestClient
    from backend.main import app
    with TestClient(app) as client:
        response = client.post('/api/advisor/verification/evaluate', json={'plan': [1, 2]})
    assert response.status_code == 422
    (error,) = response.json()['detail']
    assert (error['type'], error['loc'], error['input']) == ('dict_type', ['body', 'plan'], [1, 2])
    assert error['msg'] == 'Input should be a valid dictionary'
