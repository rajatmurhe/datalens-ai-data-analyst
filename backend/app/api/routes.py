"""HTTP API. See docs/DESIGN.md §3.1 for the endpoint table."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.agent.runner import run_turn, turn_to_dict
from app.analysis.dashboard import build_dashboard
from app.config import Settings
from app.core.ingest import ingest_csv
from app.core.session import Session, SessionStore
from app.errors import NotFound, ValidationFailed
from app.export import to_html, to_markdown

router = APIRouter(prefix="/api")


def get_store(request: Request) -> SessionStore:
    return request.app.state.store


def get_session(session_id: str, store: Annotated[SessionStore, Depends(get_store)]) -> Session:
    return store.get(session_id)


SessionDep = Annotated[Session, Depends(get_session)]
def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


SettingsDep = Annotated[Settings, Depends(get_app_settings)]


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


def _session_payload(s: Session) -> dict:
    return {
        "session_id": s.id,
        "tables": [
            {"name": t.name, "source_file": t.source_file, "rows": t.rows,
             "columns": [asdict(c) for c in t.columns], "quality": t.quality}
            for t in s.tables.values()
        ],
        "turns": [turn_to_dict(t) for t in s.turns],
    }


@router.get("/health")
def health(request: Request, settings: SettingsDep) -> dict:
    return {"status": "ok", "mode": "llm" if settings.llm_enabled else "offline",
            "model": settings.model if settings.llm_enabled else None,
            "provider": settings.llm_provider if settings.llm_enabled else None,
            "sessions": len(request.app.state.store)}


@router.post("/sessions", status_code=201)
def create_session(store: Annotated[SessionStore, Depends(get_store)]) -> dict:
    return _session_payload(store.create())


@router.get("/sessions/{session_id}")
def get_session_state(session: SessionDep) -> dict:
    return _session_payload(session)


@router.post("/sessions/{session_id}/files")
async def upload_files(session: SessionDep, settings: SettingsDep,
                       files: Annotated[list[UploadFile], File(description="One or more CSV files")]) -> dict:
    if not files:
        raise ValidationFailed("No files were uploaded.")
    if len(files) > settings.max_files_per_upload:
        raise ValidationFailed(f"Upload at most {settings.max_files_per_upload} files at a time.")
    limit = settings.max_upload_mb * 1024 * 1024
    results = []
    for f in files:
        raw = await f.read(limit + 1)  # bounded read: never buffer more than the limit
        # Parsing/profiling is CPU-bound: keep it off the event loop.
        res = await run_in_threadpool(ingest_csv, session, f.filename or "upload.csv", raw)
        results.append(res.to_dict())
    return {"results": results, **_session_payload(session)}


@router.post("/sessions/{session_id}/sample")
def load_samples(session: SessionDep, settings: SettingsDep) -> dict:
    results = []
    for path in sorted(settings.samples_dir.glob("*.csv")):
        if path.stem in session.tables:
            continue
        results.append(ingest_csv(session, path.name, path.read_bytes()).to_dict())
    return {"results": results, **_session_payload(session)}


@router.delete("/sessions/{session_id}/tables/{table}")
def delete_table(session: SessionDep, table: str) -> dict:
    session.drop_table(table)
    return _session_payload(session)


@router.get("/sessions/{session_id}/tables/{table}/preview")
def preview_table(session: SessionDep, table: str, limit: int = Query(50, ge=1, le=500)) -> dict:
    t = session.table(table)
    from app.core.sql_guard import quote_ident

    r = session.query(f"SELECT * FROM {quote_ident(t.name)}", limit=limit)
    return {"columns": r.columns, "rows": r.rows, "total_rows": t.rows}


@router.post("/sessions/{session_id}/chat")
def chat(session: SessionDep, settings: SettingsDep, body: ChatRequest) -> StreamingResponse:
    def stream():
        for ev in run_turn(session, body.question, settings):
            yield ev.sse()

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/sessions/{session_id}/dashboard")
def dashboard(session: SessionDep, table: str | None = None) -> dict:
    if not session.tables:
        raise NotFound("Load a dataset first.")
    t = session.table(table) if table else max(session.tables.values(), key=lambda x: x.rows)
    return build_dashboard(session, t)


@router.get("/sessions/{session_id}/export")
def export(session: SessionDep, format: str = Query("md", pattern="^(md|html)$")):
    if format == "html":
        return HTMLResponse(to_html(session), headers={
            "Content-Disposition": 'attachment; filename="datalens-report.html"'})
    return PlainTextResponse(to_markdown(session), media_type="text/markdown", headers={
        "Content-Disposition": 'attachment; filename="datalens-report.md"'})
