"""FastAPI entry point for the first vertical slice."""
from contextlib import asynccontextmanager
import logging
import os
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from .graph import build_graph
from .retrieval import FilingIndex
from .service import RiskService
from .snapshot import load_snapshot

log = logging.getLogger(__name__)


class QueryBody(BaseModel):
    question: str = Field(min_length=1, max_length=800)

    @field_validator("question", mode="before")
    @classmethod
    def trim_question(cls, value):
        return value.strip() if isinstance(value, str) else value


def create_app(provided_service: RiskService | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if provided_service is not None:
            app.state.service = provided_service
            yield
            return
        snapshot = load_snapshot()
        graph = build_graph(snapshot, os.getenv("GRAPH_BACKEND", "neo4j"))
        try:
            index = FilingIndex(snapshot, os.getenv("EMBEDDING_BACKEND", "e5"))
            app.state.service = RiskService(snapshot, graph, index)
            yield
        finally:
            graph.close()

    app = FastAPI(title="半导体供应链风险核查 Agent", version="0.1.0", lifespan=lifespan)

    @app.get("/api/v1/coverage")
    def coverage(request: Request):
        return request.app.state.service.get_graph_scope()

    @app.post("/api/v1/queries")
    def query(body: QueryBody, request: Request):
        try:
            return request.app.state.service.query(body.question)
        except Exception:
            request_id = uuid4().hex
            log.exception("query_failed request_id=%s", request_id)
            return JSONResponse(status_code=503, content={
                "request_id": request_id,
                "error": {"code": "SERVICE_UNAVAILABLE", "message": "查询未完成，请稍后重试。",
                          "retryable": True},
            })

    @app.get("/api/v1/evidence/{evidence_id}")
    def evidence(evidence_id: str, snapshot_id: str, request: Request):
        snapshot = request.app.state.service.snapshot
        if snapshot_id != snapshot.id or evidence_id not in snapshot.passages:
            return JSONResponse(status_code=404, content={
                "request_id": uuid4().hex,
                "error": {"code": "EVIDENCE_NOT_FOUND", "message": "该快照中没有这条证据。",
                          "retryable": False},
            })
        return snapshot.evidence(evidence_id)

    return app


app = create_app()
