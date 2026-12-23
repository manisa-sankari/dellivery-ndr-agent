"""FastAPI entrypoint exposing health and mandatory evaluator conversation endpoints."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException

from app.agent.orchestrator import NDROrchestrator
from app.agent.state_machine import ConversationStore
from app.integrations.tms_client import TMSError
from app.integrations.write_store import WriteStore
from app.models.conversation import (
    EvalCreateConversationRequest,
    EvalCreateConversationResponse,
    EvalMessageText,
    EvalSendMessageRequest,
    EvalSendMessageResponse,
)

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "ndr_agent.db"


def create_app(
    db_path: str | Path | None = None,
    orchestrator: NDROrchestrator | None = None,
) -> FastAPI:
    resolved_db = db_path or os.getenv("NDR_DB_PATH") or DEFAULT_DB_PATH

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        if orchestrator is not None:
            application.state.orchestrator = orchestrator
            yield
            return
        conv_store = ConversationStore(resolved_db)
        write_store = WriteStore(resolved_db)
        application.state.orchestrator = NDROrchestrator(conv_store, write_store)
        try:
            yield
        finally:
            conv_store.close()
            write_store.close()

    application = FastAPI(title="Dellivery NDR Rescue Agent", lifespan=lifespan)

    @application.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @application.post("/api/eval/conversations", response_model=EvalCreateConversationResponse)
    def create_eval_conversation(payload: EvalCreateConversationRequest) -> EvalCreateConversationResponse:
        orch: NDROrchestrator = application.state.orchestrator
        try:
            record, replies = orch.start_conversation(payload.awb, payload.tms_api_key)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except TMSError as exc:
            raise HTTPException(status_code=exc.status or 502, detail=str(exc)) from exc
        return EvalCreateConversationResponse(
            conversation_id=record.conversation_id,
            messages=[EvalMessageText(text=m) for m in replies],
        )

    @application.post("/api/eval/conversations/{conversation_id}/messages", response_model=EvalSendMessageResponse)
    def send_eval_message(conversation_id: str, payload: EvalSendMessageRequest) -> EvalSendMessageResponse:
        orch: NDROrchestrator = application.state.orchestrator
        try:
            replies = orch.handle_customer_message(conversation_id, payload.text)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="conversation not found") from exc
        return EvalSendMessageResponse(messages=[EvalMessageText(text=m) for m in replies])

    return application


app = create_app()
