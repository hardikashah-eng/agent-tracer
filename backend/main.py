import asyncio
import os
import secrets
from contextlib import asynccontextmanager, suppress
from fastapi import Header, Request
from pathlib import Path
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from .validation_errors import json_safe
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool
from .tracer import tracer
from .ui_assets import find_ui_dir
from .diagnosis import diagnose
import copy
from .agent import example_agent
from .efficiency import analyze
from .usage import configured_prices, session_usage, sessions_usage
from .causal import provenance
from .experiments import SnapshotNotFound, run_ablation
from .comparison import compare
from .otlp import MAX_BODY, parse_otlp
from .otlp_export import session_to_otlp
from . import otlp_receiver
from .replay import export_fixture, export_safe_fixture, evaluate, intervention
from .infrastructure import correlate, experiment_plan
from .trials import summarize
from .overview import overview as session_overview
from .session_select import select_sessions
from .advisor import analyze_sessions
from .advisor.judge import judge_from_env, judge_status
from .advisor.ledger import SQLiteLedger, evaluate_ledger, make_entry
from .advisor.verify import evaluate_plan
from .safety import check_session, load_baseline, load_manifest, preflight
from .perf import check_session as check_perf, load_perf_manifest, load_profile
from .perf.plan import score_diff
from .perf.suggest import suggest_for_diff
from .labels import SQLiteLabels, export_rows, make_label, summarize as summarize_labels
from typing import Any
from fastapi import Query
from fastapi.responses import JSONResponse, Response
import json
import math


def load_catalog():
    """Optional tool catalog for the advisor (ownership, transport, definition tokens)."""
    path = os.environ.get('AGENT_TRACER_TOOL_CATALOG')
    if not path:
        return {}
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise HTTPException(500, f'Could not read AGENT_TRACER_TOOL_CATALOG: {exc}') from exc

async def _retention_sweep():
    while True:
        await asyncio.sleep(max(1, min(60, tracer.retention_seconds)))
        tracer.prune()


@asynccontextmanager
async def lifespan(_app):
    sweep = asyncio.create_task(_retention_sweep()) if tracer.retention_seconds is not None else None
    try:
        yield
    finally:
        if sweep:
            sweep.cancel()
            with suppress(asyncio.CancelledError):
                await sweep


app = FastAPI(title='Agent Tracer', version='1.1.0', lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=['http://localhost:5173', 'http://127.0.0.1:5173'], allow_credentials=True, allow_methods=['*'], allow_headers=['*'])

class SessionMetadata(BaseModel):
    metadata: dict[str, str] = Field(default_factory=dict)

class StartRequest(SessionMetadata):
    task: str = 'Implement a simple function and run tests'
    start_paused: bool = False

class Breakpoint(BaseModel):
    kind: str = '*'
    name: str = '*'
    contains: str = ''
    enabled: bool = True

class AblationRequest(BaseModel):
    snapshot_seq: int
    remove_ids: list[str] = Field(default_factory=list)
    trials: int = Field(default=30, ge=1, le=500)
    seed: int = 7

class IngestRequest(BaseModel):
    kind: str
    name: str
    payload: dict = Field(default_factory=dict)
    call_id: str | None = None
    parent_call_id: str | None = None

class Command(BaseModel):
    action: str

@app.exception_handler(RequestValidationError)
async def request_validation_error(_request: Request, exc: RequestValidationError):
    """FastAPI's default 422 body, made renderable when the rejected input holds NaN or Infinity."""
    return JSONResponse(status_code=422, content={'detail': json_safe(jsonable_encoder(exc.errors()))})


def get_session(sid):
    s = tracer.get(sid)
    if not s: raise HTTPException(404, 'Session not found')
    return s

def snapshot(s):
    return {'id': s.id, 'status': s.status, 'paused': s.paused, 'events': s.events, 'breakpoints': s.breakpoints, 'state': tracer.redacted_state(s), 'metadata': s.metadata, 'restored': s.restored}

@app.post('/api/sessions')
async def create(req: StartRequest):
    s = tracer.create(req.metadata)
    if req.start_paused: s.breakpoints.append({'kind': 'agent.start', 'name': '*', 'enabled': True, '_temporary': True})
    s.task = asyncio.create_task(example_agent(s, req.task))
    return snapshot(s)

@app.post('/api/external/sessions')
async def create_external(req: SessionMetadata | None = None, x_tracer_token: str | None = Header(default=None)):
    require_ingest_token(x_tracer_token)
    s = tracer.create(req.metadata if req else {})
    s.status = 'running'
    tracer.emit(s, 'agent.connected', 'external-harness', {'mode': 'telemetry-only'})
    return {'id': s.id, 'mode': 'telemetry-only'}

def require_ingest_token(token):
    expected = os.environ.get('AGENT_TRACER_INGEST_TOKEN')
    if not expected or not token or not secrets.compare_digest(token, expected):
        raise HTTPException(401, 'Configure AGENT_TRACER_INGEST_TOKEN and supply X-Tracer-Token')

@app.post('/v1/traces')
async def receive_otlp_traces(request: Request, x_tracer_token: str | None = Header(default=None),
                              authorization: str | None = Header(default=None)):
    """Standard OTLP/HTTP trace receiver: point an OpenTelemetry exporter's endpoint at this server."""
    require_ingest_token(x_tracer_token or otlp_receiver.bearer_token(authorization))
    fmt = otlp_receiver.media_format(request.headers.get('content-type'))

    def error(status, code, message):
        content, media = otlp_receiver.error_body(fmt, code, message)
        return Response(content=content, status_code=status, media_type=media)

    if fmt is None:
        return error(415, otlp_receiver.UNIMPLEMENTED, 'Send application/json or application/x-protobuf')
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            return error(413, otlp_receiver.RESOURCE_EXHAUSTED, 'OTLP batch too large')
        body.extend(chunk)
    try:
        traces, skipped = otlp_receiver.read_batch(body, fmt, request.headers.get('content-encoding'))
    except otlp_receiver.Unsupported:
        return error(415, otlp_receiver.UNIMPLEMENTED, 'Send identity or gzip Content-Encoding')
    except otlp_receiver.TooLarge:
        return error(413, otlp_receiver.RESOURCE_EXHAUSTED, 'OTLP batch too large')
    except ValueError:
        # 400 tells exporters not to retry; the batch is never echoed, it may hold secrets.
        return error(400, otlp_receiver.INVALID_ARGUMENT, 'Invalid or unsupported OTLP trace batch')
    tracer.import_traces(traces)
    content, media = otlp_receiver.success_body(fmt, skipped)
    return Response(content=content, media_type=media)

@app.post('/api/external/sessions/{sid}/events')
async def ingest_event(sid: str, req: IngestRequest, x_tracer_token: str | None = Header(default=None)):
    require_ingest_token(x_tracer_token)
    s = get_session(sid)
    if s.restored: raise HTTPException(409, 'Create a new external session after restart')
    if len(str(req.payload)) > 100000:
        raise HTTPException(413, 'Event payload too large')
    payload = dict(req.payload)
    if req.call_id: payload['call_id'] = req.call_id
    if req.parent_call_id: payload['parent_call_id'] = req.parent_call_id
    return tracer.emit(s, req.kind, req.name, payload)

@app.post('/api/external/otlp')
async def import_otlp(request: Request, x_tracer_token: str | None = Header(default=None)):
    require_ingest_token(x_tracer_token)
    if request.headers.get('content-type', '').split(';', 1)[0].lower() != 'application/json':
        raise HTTPException(415, 'OTLP/JSON required')
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise HTTPException(413, 'OTLP batch too large')
        body.extend(chunk)
    try:
        timelines = parse_otlp(json.loads(body))
    except (ValueError, RecursionError) as exc:
        # Do not echo telemetry; malformed JSON can contain unexpected secrets.
        raise HTTPException(422, 'Invalid or unsupported GenAI OTLP/JSON batch') from exc
    sessions = tracer.import_timelines(timelines)
    return {'sessions': [{'id': s.id, 'status': s.status, 'events': s.seq} for s in sessions]}

@app.get('/api/sessions/{sid}/otlp')
def export_otlp(sid: str, include_content: bool = False, max_content_chars: int = Query(default=4000, ge=0, le=100000)):
    s = get_session(sid)
    body = {'id': s.id, 'status': s.status, 'events': copy.deepcopy(s.events), 'metadata': s.metadata,
            'recorded_at': s.recorded_at}
    return JSONResponse(session_to_otlp(body, include_content=include_content, max_content_chars=max_content_chars),
                        headers={'Content-Disposition': f'attachment; filename="agent-tracer-{s.id}.otlp.json"',
                                 'Cache-Control': 'no-store'})


@app.get('/api/sessions')
def list_sessions():
    return [{'id': s.id, 'status': s.status, 'events': len(s.events), 'metadata': s.metadata, 'restored': s.restored} for s in tracer.all()]

@app.get('/api/overview')
def sessions_overview(status: list[str] | None = Query(default=None), q: str | None = None,
                      errors: bool | None = None, since: float | None = None,
                      limit: int = Query(default=50, ge=1, le=1000)):
    bodies = [{'id': s.id, 'status': s.status, 'events': s.events, 'metadata': s.metadata} for s in tracer.all()]
    return session_overview(bodies, status=status, query=q, errors=errors, since=since, limit=limit)

@app.get('/api/sessions/{sid}/diagnosis')
async def diagnosis(sid: str):
    s = get_session(sid)
    return diagnose(copy.deepcopy(s.events), s.status, s.paused)

@app.get('/api/sessions/{sid}/efficiency')
def efficiency(sid: str):
    return analyze(get_session(sid).events)

def _prices():
    try:
        return configured_prices()
    except ValueError as exc:
        raise HTTPException(500, f'Could not read AGENT_TRACER_PRICES: {exc}') from exc

@app.get('/api/sessions/{sid}/usage')
def session_usage_report(sid: str):
    s = get_session(sid)
    return session_usage(copy.deepcopy(s.events), _prices(), s.id)

@app.get('/api/usage')
def usage_report(session_id: list[str] | None = Query(default=None)):
    chosen = _chosen_sessions(session_id)
    return sessions_usage([{'id': s.id, 'events': copy.deepcopy(s.events)} for s in chosen], _prices())


def _advisor_body(s):
    return {'id': s.id, 'status': s.status, 'events': copy.deepcopy(s.events), 'metadata': s.metadata}

ledger_store = SQLiteLedger(os.environ.get('AGENT_TRACER_DB', 'data/agent-tracer.sqlite3'))
judge_cache: dict = {}

def _chosen_sessions(session_id):
    return select_sessions(session_id, get_session, tracer.all)

def _run_advisor(chosen, use_judge=False, plans=3):
    judge = None
    if use_judge:
        try:
            judge = judge_from_env()
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if judge is None:
            raise HTTPException(400, 'LLM judge not configured; set AGENT_TRACER_JUDGE and related variables')
    return analyze_sessions([_advisor_body(s) for s in chosen], load_catalog(), judge=judge, judge_cache=judge_cache,
                            plans=plans, ledger=ledger_store.list())

@app.get('/api/sessions/{sid}/advisor')
def session_advisor(sid: str, judge: bool = False):
    return _run_advisor([get_session(sid)], judge)

@app.get('/api/advisor')
def advisor(session_id: list[str] | None = Query(default=None), judge: bool = False, plans: int = Query(default=3, ge=0, le=20)):
    return _run_advisor(_chosen_sessions(session_id), judge, plans)

@app.get('/api/advisor/judge')
def advisor_judge_status():
    return judge_status()

@app.get('/api/advisor/verification')
def advisor_verification(session_id: list[str] | None = Query(default=None), top: int = Query(default=3, ge=1, le=20)):
    return _run_advisor(_chosen_sessions(session_id), plans=top)['verification_plans']

class PlanEvaluation(BaseModel):
    plan: dict

@app.post('/api/advisor/verification/evaluate')
def advisor_evaluate(req: PlanEvaluation):
    plan = req.plan
    if not isinstance(plan.get('experiment_id'), str) or not isinstance(plan.get('primary_metric'), dict) \
            or not isinstance(plan.get('design'), dict):
        raise HTTPException(422, 'Supply a plan produced by /api/advisor/verification')
    report = analyze_sessions([_advisor_body(s) for s in _chosen_sessions(None)], load_catalog(), plans=0)
    return evaluate_plan(plan, report['session_metrics'])

class LedgerRequest(BaseModel):
    recommendation_id: str
    applied_at: float | None = None
    scope: dict[str, str] = Field(default_factory=dict)
    note: str = Field(default='', max_length=2000)
    plan_id: str | None = None

@app.get('/api/advisor/ledger')
def advisor_ledger():
    report = analyze_sessions([_advisor_body(s) for s in _chosen_sessions(None)], load_catalog(), plans=0)
    return evaluate_ledger(ledger_store.list(), report)

def finite_applied_at(value):
    """Refuse a non-finite applied_at before it is stored.

    JSON bodies are parsed with json.loads, which accepts NaN, Infinity and 1e999 (read as inf).
    A stored non-finite value makes every ledger and advisor response a 500. The check lives
    here rather than in LedgerRequest because a model error echoes the input, and FastAPI's 422
    body cannot carry NaN either, so it would be a 500 too.
    """
    if value is not None and not math.isfinite(value):
        raise HTTPException(422, 'applied_at must be a finite number of Unix seconds')
    return value

@app.post('/api/advisor/ledger')
def advisor_ledger_add(req: LedgerRequest):
    finite_applied_at(req.applied_at)
    report = analyze_sessions([_advisor_body(s) for s in _chosen_sessions(None)], load_catalog(), plans=0)
    try:
        entry = make_entry(report, req.recommendation_id, applied_at=req.applied_at, scope=req.scope,
                           note=req.note, plan_id=req.plan_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    return ledger_store.add(entry)

@app.delete('/api/advisor/ledger/{entry_id}')
def advisor_ledger_delete(entry_id: str):
    if not ledger_store.delete(entry_id):
        raise HTTPException(404, 'Ledger entry not found')
    return {'deleted': entry_id}


def load_safety_manifest():
    """Safety manifest for the ISO 26262 rule pack; defaults treat all code as QM."""
    path = os.environ.get('AGENT_TRACER_SAFETY_MANIFEST')
    try:
        return load_manifest(path)
    except (OSError, ValueError) as exc:
        raise HTTPException(500, f'Could not read AGENT_TRACER_SAFETY_MANIFEST: {exc}') from exc

def load_requirements_baseline(manifest):
    """Optional requirements baseline; enables requirement ID cross-checks."""
    path = os.environ.get('AGENT_TRACER_REQUIREMENTS')
    if not path:
        return None
    try:
        return load_baseline(path, manifest.get('approved_statuses'))
    except (OSError, ValueError) as exc:
        raise HTTPException(500, f'Could not read AGENT_TRACER_REQUIREMENTS: {exc}') from exc

class PreflightRequest(BaseModel):
    path: str
    requirement_ids: list[str] = Field(default_factory=list)

@app.get('/api/sessions/{sid}/safety')
def session_safety(sid: str, strict: bool = False):
    s = get_session(sid)
    manifest = load_safety_manifest()
    return check_session({'id': s.id, 'events': copy.deepcopy(s.events), 'metadata': s.metadata}, manifest,
                         strict=strict, requirements=load_requirements_baseline(manifest))

@app.post('/api/safety/preflight')
def safety_preflight(req: PreflightRequest):
    manifest = load_safety_manifest()
    return preflight(req.path, req.requirement_ids, manifest, load_requirements_baseline(manifest))

def load_perf_inputs():
    """Perf manifest, baseline profile and calibration ledger for the PERF rule pack."""
    try:
        manifest = load_perf_manifest(os.environ.get('AGENT_TRACER_PERF_MANIFEST'))
        profile = load_profile(os.environ.get('AGENT_TRACER_PERF_PROFILE'))
        cal = os.environ.get('AGENT_TRACER_PERF_CALIBRATION')
        calibration = json.loads(Path(cal).read_text(encoding='utf-8')) if cal and Path(cal).exists() else None
    except (OSError, ValueError) as exc:
        raise HTTPException(500, f'Could not read perf configuration: {exc}') from exc
    return manifest, profile, calibration

class ImpactRequest(BaseModel):
    diff: str
    functions: dict[str, list[str]] = Field(default_factory=dict)

@app.get('/api/sessions/{sid}/perf')
def session_perf(sid: str, strict: bool = False):
    s = get_session(sid)
    manifest, profile, calibration = load_perf_inputs()
    return check_perf({'id': s.id, 'events': copy.deepcopy(s.events), 'metadata': s.metadata}, manifest,
                      profile=profile, calibration=calibration, strict=strict)

class SuggestRequest(BaseModel):
    diff: str
    profile_diff: list[dict] = Field(default_factory=list)
    functions: dict[str, list[str]] = Field(default_factory=dict)

@app.post('/api/hil/suggest')
def hil_suggest(req: SuggestRequest):
    manifest, profile, calibration = load_perf_inputs()
    return suggest_for_diff(req.diff, manifest, profile, calibration, req.profile_diff,
                            {k: set(v) for k, v in req.functions.items()})

@app.post('/api/hil/impact')
def hil_impact(req: ImpactRequest):
    manifest, profile, calibration = load_perf_inputs()
    return score_diff(req.diff, manifest, profile, calibration, {k: set(v) for k, v in req.functions.items()})

@app.get('/api/sessions/{sid}/provenance')
def context_provenance(sid: str):
    return provenance(get_session(sid).events)

@app.post('/api/sessions/{sid}/experiments')
async def run_experiment(sid: str, req: AblationRequest):
    s = get_session(sid)
    try: return run_ablation(tracer, s, req.snapshot_seq, req.remove_ids, req.trials, req.seed)
    except SnapshotNotFound as exc: raise HTTPException(404, str(exc)) from exc
    except ValueError as exc: raise HTTPException(422, str(exc)) from exc

@app.get('/api/sessions/{sid}')
def session(sid: str): return snapshot(get_session(sid))

@app.post('/api/sessions/{sid}/breakpoints')
async def add_breakpoint(sid: str, bp: Breakpoint):
    s = get_session(sid); s.breakpoints.append(bp.model_dump()); tracer.persist(s); return snapshot(s)

@app.delete('/api/sessions/{sid}/breakpoints/{index}')
async def remove_breakpoint(sid: str, index: int):
    s = get_session(sid)
    if index < 0 or index >= len(s.breakpoints): raise HTTPException(404, 'Breakpoint not found')
    s.breakpoints.pop(index); tracer.persist(s); return snapshot(s)

@app.post('/api/sessions/{sid}/command')
async def command(sid: str, cmd: Command):
    s = get_session(sid)
    if s.restored: raise HTTPException(409, 'Restored traces are read-only; start a new run')
    if cmd.action == 'cancel':
        if s.task and not s.task.done(): s.task.cancel()
    elif cmd.action in ('pause', 'resume', 'step'):
        if s.status in ('completed', 'cancelled', 'failed', 'interrupted'): raise HTTPException(409, 'Session already finished')
        tracer.command(s, cmd.action)
    else: raise HTTPException(400, 'Unknown action')
    tracer.persist(s)
    return snapshot(s)

label_store = SQLiteLabels(os.environ.get('AGENT_TRACER_DB', 'data/agent-tracer.sqlite3'))

class LabelRequest(BaseModel):
    name: str
    value: Any
    seq: int | None = None
    call_id: str | None = None
    comment: str | None = None
    author: str | None = None

@app.post('/api/sessions/{sid}/labels', status_code=201)
def add_label(sid: str, req: LabelRequest):
    s = get_session(sid)
    try:
        label = make_label(s.id, s.events, req.model_dump())
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return label_store.add(label)

@app.get('/api/sessions/{sid}/labels')
def session_labels(sid: str, call_id: str | None = None):
    labels = label_store.list(get_session(sid).id)
    return [lab for lab in labels if call_id is None or lab['target']['call_id'] == call_id]

@app.delete('/api/sessions/{sid}/labels/{label_id}')
def delete_label(sid: str, label_id: str):
    if not label_store.delete(get_session(sid).id, label_id):
        raise HTTPException(404, 'Label not found')
    return {'deleted': label_id}

@app.get('/api/labels')
def all_labels(name: str | None = None, format: str = Query(default='json', pattern='^(json|jsonl|summary)$')):
    sessions = {s.id: s for s in tracer.all()}
    label_store.delete_orphans(sessions)
    labels = label_store.list(name=name)
    if format == 'summary':
        return summarize_labels(labels)
    rows = export_rows(labels, {sid: {'status': s.status, 'events': s.events} for sid, s in sessions.items()})
    if format == 'jsonl':
        return Response(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), media_type='application/x-ndjson',
                        headers={'Content-Disposition': 'attachment; filename="labels.jsonl"'})
    return rows

@app.websocket('/ws/sessions/{sid}')
async def ws(websocket: WebSocket, sid: str):
    s = tracer.get(sid)
    if not s:
        await websocket.close(code=4404); return
    await websocket.accept()
    q = asyncio.Queue(maxsize=2048); s.subscribers.add(q)
    try:
        await websocket.send_json({'type': 'snapshot', 'data': snapshot(s)})
        while True:
            try:
                ev = await asyncio.wait_for(q.get(), timeout=30)
            except asyncio.TimeoutError:
                if tracer.get(sid) is None:
                    await websocket.close(code=4404)
                    break
                continue
            if tracer.get(sid) is None:
                await websocket.close(code=4404)
                break
            await websocket.send_json({'type': 'event', 'data': ev, 'status': s.status, 'paused': s.paused})
    except (WebSocketDisconnect, RuntimeError): pass
    finally: s.subscribers.discard(q)

class Assertion(BaseModel):
    call_id: str
    path: list[str] = Field(default_factory=list, max_length=20)
    equals: object

class ReplayRequest(BaseModel):
    assertions: list[Assertion] = Field(min_length=1, max_length=100)

class InterventionRequest(ReplayRequest):
    call_id: str
    replacement: dict

class Pair(BaseModel):
    trial_id: str
    baseline: StrictBool
    variant: StrictBool

class TrialRequest(BaseModel):
    baseline_id: str
    candidate_id: str
    pairs: list[Pair] = Field(min_length=2, max_length=1000)

@app.get('/api/compare')
async def compare_runs(baseline: str, candidate: str):
    return compare(get_session(baseline), get_session(candidate))

@app.get('/api/infrastructure')
async def infrastructure():
    return correlate(list(tracer.all()))

@app.get('/api/experiment-plan')
async def plan(baseline: str, candidate: str):
    return experiment_plan(get_session(baseline), get_session(candidate))

@app.post('/api/trials')
async def trials(req: TrialRequest):
    a, b = get_session(req.baseline_id), get_session(req.candidate_id)
    try:
        report = summarize([p.model_dump() for p in req.pairs])
    except ValueError as exc:  # duplicate or empty trial IDs: a client error, not a 500
        raise HTTPException(422, str(exc)) from exc
    s = tracer.create({'analysis': 'paired-trials'})
    s.status = 'completed'
    tracer.emit(s, 'analysis.completed', 'paired-trials', {'baseline_id': a.id, 'candidate_id': b.id,
                'plan': experiment_plan(a, b), 'report': report, 'pairs': [p.model_dump() for p in req.pairs]})
    return {'analysis_session_id': s.id, 'report': report}

def fixture_for(sid, req):
    try:
        return export_fixture(get_session(sid), [a.model_dump() for a in req.assertions])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

@app.post('/api/sessions/{sid}/regression')
async def regression(sid: str, req: ReplayRequest):
    try:
        fixture = export_safe_fixture(get_session(sid), [a.model_dump() for a in req.assertions])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return JSONResponse(fixture, headers={
        'Content-Disposition': 'attachment; filename="regression.json"', 'Cache-Control': 'no-store',
    })

@app.post('/api/sessions/{sid}/replay')
async def replay(sid: str, req: ReplayRequest):
    return evaluate(fixture_for(sid, req))

@app.post('/api/sessions/{sid}/intervention')
async def intervene(sid: str, req: InterventionRequest):
    fixture = fixture_for(sid, req)
    try:
        report = intervention(fixture, req.call_id, req.replacement)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    analysis = tracer.create({'analysis': 'recorded-intervention', 'source_session_id': sid})
    analysis.status = 'completed'
    tracer.emit(analysis, 'analysis.completed', 'recorded-intervention', {'report': report})
    return {**report, 'analysis_session_id': analysis.id}

DIST = find_ui_dir()
@app.get('/')
def index():
    if DIST is not None: return FileResponse(DIST / 'index.html')
    return {'message': 'UI not built: run `python tools/bundle_ui.py` (or `npm run dev` in frontend); API docs at /docs'}

# Register after API routes so the compiled multi-page UI serves its assets.
if DIST is not None:
    app.mount("/", StaticFiles(directory=DIST, html=True), name="frontend")
