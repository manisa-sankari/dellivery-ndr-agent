"""FastAPI entrypoint exposing health and mandatory evaluator conversation endpoints."""
from __future__ import annotations

import ipaddress
import json
import os
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Literal

import jwt

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agent.orchestrator import NDROrchestrator
from app.agent.state_machine import ConversationStore
from app.integrations.tms_client import (
    AuthError,
    MalformedResponseError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    TMSError,
    TransientError,
    UncertainWriteError,
)
from app.integrations.write_store import WriteStore
from app.services.auth import (
    AuthenticatedPrincipal,
    TokenVerificationError,
    verify_access_token,
)
from app.services.credentials import (
    CredentialError,
    EnvironmentCredentialProvider,
    InMemoryCredentialProvider,
    TMSCredentialProvider,
)
from app.services.customer_workflow import (
    OperationsCase,
    ReminderScheduler,
    WorkflowConflictError,
    WorkflowForbiddenError,
    WorkflowStore,
)
from app.services.messaging import MessagingAdapter, RecordingMessagingAdapter
from app.services.ndr_intake import NDRIntakeStore, NDRPollingService
from app.services.local_mock_tms import (
    DEFAULT_DEMO_FIXTURE_PATH,
    DEFAULT_FIXTURE_PATH,
    LocalMockCredentialProvider,
    LocalMockTMSAdapter,
)
from app.services.brand_config import BrandConfigProvider
from app.services.pii_masking import mask_pii
from app.models.conversation import (
    ConversationDetailResponse,
    ConversationListResponse,
    ConversationMessage,
    ConversationState,
    ConversationWorkflowState,
    ConversationSummary,
    EvalCreateConversationRequest,
    EvalCreateConversationResponse,
    EvalMessageText,
    EvalSendMessageRequest,
    EvalSendMessageResponse,
)

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "ndr_agent.db"


class ReleaseCaseRequest(BaseModel):
    resume_automation: bool = False


class UpdateCaseStatusRequest(BaseModel):
    status: Literal["in_progress", "resolved", "cancelled"]
    resolution_outcome: Literal[
        "customer_guidance_provided",
        "follow_up_scheduled",
        "issue_resolved",
        "no_action_required",
        "duplicate_case",
    ] | None = None


class OperatorResponseRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class AssignCaseRequest(BaseModel):
    operator_id: str = Field(min_length=1, max_length=200)


class OperatorNoteRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class OperationsMetricsResponse(BaseModel):
    ndr_event_count: int
    conversation_count: int
    active_conversation_count: int
    confirmed_contact_count: int
    case_counts: dict[str, int]
    average_case_resolution_seconds: float | None
    delivery_rescue_rate_percent: float | None
    delivery_rescue_rate_note: str


def _safe_tms_error(exc: TMSError) -> HTTPException:
    if isinstance(exc, AuthError):
        detail = "TMS credentials rejected"
    elif isinstance(exc, PermissionDeniedError):
        detail = "TMS permission denied"
    elif isinstance(exc, NotFoundError):
        resource = exc.resource.lower()
        detail = f"{resource} not found" if resource != "tms resource" else "TMS resource not found"
    elif isinstance(exc, RateLimitError):
        detail = "TMS rate limit exceeded"
    elif isinstance(exc, TransientError):
        detail = "TMS temporarily unavailable"
    elif isinstance(exc, MalformedResponseError):
        detail = "TMS returned an invalid response"
    elif isinstance(exc, UncertainWriteError):
        detail = "TMS write outcome is uncertain"
    else:
        detail = "TMS request failed"
    fallback_status = 503 if isinstance(exc, (TransientError, UncertainWriteError)) else 502
    status = exc.status if exc.status is not None and 400 <= exc.status < 600 else fallback_status
    return HTTPException(status_code=status, detail=detail)


def _conversation_message_views(
    store: WorkflowStore,
    tenant_id: str,
    conversation_id: str,
) -> list[ConversationMessage]:
    messages = []
    for message in store.get_conversation_messages(tenant_id, conversation_id):
        try:
            collected_data = json.loads(message["collected_data_json"])
        except (TypeError, ValueError):
            collected_data = {}
        is_customer = message["role"] == "customer"
        messages.append(
            ConversationMessage(
                role=message["role"],
                text=mask_pii(
                    message["text"],
                    customer_name=collected_data.get("customer_name"),
                    address_line1=(
                        collected_data.get("line1")
                        or collected_data.get("existing_address_line1")
                    ),
                    landmark=collected_data.get("landmark"),
                    pincode=collected_data.get("pincode"),
                    mask_pincodes=is_customer,
                    mask_spans=is_customer,
                ),
                created_at=message["created_at"],
                delivery_status=message["delivery_status"],
            )
        )
    return messages


def create_app(
    db_path: str | Path | None = None,
    orchestrator: NDROrchestrator | None = None,
    *,
    environment: str | None = None,
    auth_secret: str | None = None,
    credential_provider: TMSCredentialProvider | None = None,
    messaging_adapter: MessagingAdapter | None = None,
    local_mock_tms_adapter: LocalMockTMSAdapter | None = None,
    brand_config_provider: BrandConfigProvider | None = None,
) -> FastAPI:
    app_environment = (environment or os.getenv("APP_ENV") or "production").strip().lower()
    if app_environment not in {"development", "evaluation", "local_demo", "production"}:
        raise ValueError("APP_ENV must be development, evaluation, local_demo, or production")
    resolved_db = (
        db_path
        or os.getenv("NDR_DB_PATH")
        or (
            orchestrator.conv_store.database_path
            if orchestrator is not None
            else (
                DEFAULT_DB_PATH.with_name("ndr_local_demo.db")
                if app_environment == "local_demo"
                else DEFAULT_DB_PATH
            )
        )
    )
    if (
        app_environment == "local_demo"
        and str(resolved_db) != ":memory:"
        and Path(resolved_db).resolve() == DEFAULT_DB_PATH.resolve()
    ):
        raise ValueError("local_demo must not use the protected default database")
    local_demo_tenant_id: str | None = None
    local_demo_credentials: LocalMockCredentialProvider | None = None
    if app_environment == "local_demo":
        if messaging_adapter is not None and type(messaging_adapter) is not RecordingMessagingAdapter:
            raise ValueError("local_demo requires the recording-only messaging adapter")
        if (
            orchestrator is not None
            and type(orchestrator.messaging_adapter) is not RecordingMessagingAdapter
        ):
            raise ValueError("local_demo requires the recording-only messaging adapter")
        if os.getenv("LOCAL_DEMO_ENABLED", "").strip().lower() != "true":
            raise ValueError("LOCAL_DEMO_ENABLED=true is required in local_demo mode")
        if auth_secret is not None or "API_AUTH_SECRET" in os.environ:
            raise ValueError("API_AUTH_SECRET must not be set in local_demo mode")
        resolved_auth_secret = os.getenv("LOCAL_DEMO_JWT_SECRET")
        if not resolved_auth_secret or len(resolved_auth_secret.encode("utf-8")) < 32:
            raise ValueError("LOCAL_DEMO_JWT_SECRET must contain at least 32 bytes")
        local_demo_tenant_id = os.getenv("LOCAL_DEMO_TENANT_ID", "").strip()
        if not local_demo_tenant_id:
            raise ValueError("LOCAL_DEMO_TENANT_ID is required in local_demo mode")
        if credential_provider is not None and not isinstance(
            credential_provider,
            LocalMockCredentialProvider,
        ):
            raise ValueError(
                "local_demo requires LocalMockCredentialProvider; external TMS providers are forbidden"
            )
        local_demo_credentials = credential_provider or LocalMockCredentialProvider(
            local_demo_tenant_id
        )
        if (
            local_mock_tms_adapter is not None
            and type(local_mock_tms_adapter) is not LocalMockTMSAdapter
        ):
            raise ValueError("local_demo requires the built-in no-network TMS mock")
        if local_mock_tms_adapter is None:
            fixture_path = Path(
                os.getenv("LOCAL_DEMO_TMS_FIXTURE", str(DEFAULT_FIXTURE_PATH))
            )
            local_mock_tms_adapter = LocalMockTMSAdapter.from_jsonl(fixture_path)
    else:
        resolved_auth_secret = auth_secret or os.getenv("API_AUTH_SECRET")
    issuer = os.getenv("API_AUTH_ISSUER", "dellivery-ndr-agent")
    audience = os.getenv("API_AUTH_AUDIENCE", "dellivery-ndr-agent-api")
    poll_enabled_value = os.getenv("NDR_POLLING_ENABLED", "false").strip().lower()
    if poll_enabled_value not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError("NDR_POLLING_ENABLED must be a boolean")
    polling_enabled = poll_enabled_value in {"true", "1", "yes"}
    if app_environment == "local_demo" and polling_enabled:
        raise ValueError("NDR polling must be disabled in local_demo mode")

    mock_tms_value = os.getenv("MOCK_TMS_MODE", "false").strip().lower()
    if mock_tms_value not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError("MOCK_TMS_MODE must be a boolean")
    mock_tms_mode = app_environment == "production" and mock_tms_value in {"true", "1", "yes"}
    mock_tms_credentials: LocalMockCredentialProvider | None = None
    if mock_tms_mode:
        if polling_enabled:
            raise ValueError("NDR polling must be disabled when MOCK_TMS_MODE=true")
        if messaging_adapter is not None and type(messaging_adapter) is not RecordingMessagingAdapter:
            raise ValueError("MOCK_TMS_MODE requires the recording-only messaging adapter")
        mock_tenant_id = os.getenv("MOCK_TMS_TENANT_ID", "demo").strip() or "demo"
        if credential_provider is not None and not isinstance(
            credential_provider,
            LocalMockCredentialProvider,
        ):
            raise ValueError("MOCK_TMS_MODE requires LocalMockCredentialProvider")
        mock_tms_credentials = credential_provider or LocalMockCredentialProvider(mock_tenant_id)
        if local_mock_tms_adapter is None:
            fixture_path = Path(
                os.getenv("LOCAL_DEMO_TMS_FIXTURE", str(DEFAULT_DEMO_FIXTURE_PATH))
            )
            local_mock_tms_adapter = (
                LocalMockTMSAdapter.from_jsonl(fixture_path)
                if fixture_path.is_file()
                else LocalMockTMSAdapter.empty()
            )
    public_demo_value = os.getenv("PUBLIC_DEMO_ENABLED", "false").strip().lower()
    if public_demo_value not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError("PUBLIC_DEMO_ENABLED must be a boolean")
    public_demo_enabled = public_demo_value in {"true", "1", "yes"}
    if public_demo_enabled and not mock_tms_mode:
        raise ValueError("PUBLIC_DEMO_ENABLED=true requires APP_ENV=production and MOCK_TMS_MODE=true")
    if public_demo_enabled and mock_tenant_id != "local-demo":
        raise ValueError("PUBLIC_DEMO_ENABLED=true requires MOCK_TMS_TENANT_ID=local-demo")

    try:
        public_demo_ttl_seconds = int(os.getenv("PUBLIC_DEMO_TOKEN_TTL_SECONDS", "1800"))
    except ValueError as exc:
        raise ValueError("PUBLIC_DEMO_TOKEN_TTL_SECONDS must be an integer") from exc
    if not 60 <= public_demo_ttl_seconds <= 3600:
        raise ValueError("PUBLIC_DEMO_TOKEN_TTL_SECONDS must be between 60 and 3600")

    try:
        public_demo_rate_limit = int(os.getenv("PUBLIC_DEMO_RATE_LIMIT_PER_MINUTE", "10"))
    except ValueError as exc:
        raise ValueError("PUBLIC_DEMO_RATE_LIMIT_PER_MINUTE must be an integer") from exc
    if public_demo_rate_limit < 1:
        raise ValueError("PUBLIC_DEMO_RATE_LIMIT_PER_MINUTE must be at least 1")

    demo_rate_lock = threading.Lock()
    demo_rate_buckets: dict[str, deque[float]] = defaultdict(deque)

    scheduler_value = os.getenv("REMINDER_SCHEDULER_ENABLED", "true").strip().lower()
    if scheduler_value not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError("REMINDER_SCHEDULER_ENABLED must be a boolean")
    reminder_scheduler_enabled = scheduler_value in {"true", "1", "yes"}
    if app_environment == "local_demo" and reminder_scheduler_enabled:
        raise ValueError("The reminder scheduler must be disabled in local_demo mode")
    resolved_brand_config_provider = brand_config_provider or BrandConfigProvider.from_json(
        os.getenv("NDR_TENANT_BRAND_CONFIG_JSON")
    )

    def positive_seconds(name: str, default: str) -> float:
        try:
            value = float(os.getenv(name, default))
        except ValueError as exc:
            raise ValueError(f"{name} must be a positive number") from exc
        if value <= 0 or value == float("inf") or value != value:
            raise ValueError(f"{name} must be a positive finite number")
        return value

    reminder_initial_wait_seconds = positive_seconds("REMINDER_INITIAL_WAIT_SECONDS", "60")
    reminder_response_timeout_seconds = positive_seconds("REMINDER_RESPONSE_TIMEOUT_SECONDS", "120")
    reminder_scheduler_interval_seconds = positive_seconds(
        "REMINDER_SCHEDULER_INTERVAL_SECONDS", "5"
    )
    reminder_lease_seconds = positive_seconds("REMINDER_DELIVERY_LEASE_SECONDS", "300")

    def validate_credential_provider(provider: TMSCredentialProvider) -> None:
        if app_environment != "production":
            return
        if mock_tms_mode:
            if not isinstance(provider, LocalMockCredentialProvider):
                raise RuntimeError("MOCK_TMS_MODE requires LocalMockCredentialProvider")
            return
        if isinstance(provider, InMemoryCredentialProvider):
            raise RuntimeError("In-memory TMS credentials are not allowed in production")
        if isinstance(provider, EnvironmentCredentialProvider) and not provider.is_configured:
            raise RuntimeError("TMS tenant credentials must be configured in production")

    def authenticated_principal(
        authorization: str | None = Header(default=None),
    ) -> AuthenticatedPrincipal:
        if app_environment == "evaluation":
            return AuthenticatedPrincipal(subject="evaluation", tenant_id="evaluation")
        if app_environment == "development":
            return AuthenticatedPrincipal(subject="development", tenant_id="development")
        if not resolved_auth_secret or len(resolved_auth_secret.encode("utf-8")) < 32:
            raise HTTPException(status_code=503, detail="API authentication is not configured")
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Invalid authentication credentials")
        try:
            principal = verify_access_token(
                authorization[7:],
                resolved_auth_secret,
                issuer=issuer,
                audience=audience,
                reject_local_demo_tokens=app_environment == "production",
                reject_public_demo_tokens=not (public_demo_enabled and mock_tms_mode),
            )
        except TokenVerificationError as exc:
            raise HTTPException(
                status_code=401,
                detail="Invalid authentication credentials",
            ) from exc
        if app_environment == "local_demo" and principal.tenant_id != local_demo_tenant_id:
            raise HTTPException(status_code=401, detail="Invalid authentication credentials")
        return principal

    def authenticated_tenant(
        principal: AuthenticatedPrincipal = Depends(authenticated_principal),
    ) -> str:
        return principal.tenant_id

    def authenticated_operator(
        principal: AuthenticatedPrincipal = Depends(authenticated_principal),
    ) -> AuthenticatedPrincipal:
        if app_environment not in {"production", "local_demo"}:
            raise HTTPException(status_code=404, detail="not found")
        is_full_operator = "operator" in principal.roles
        is_public_demo_operator = (
            public_demo_enabled
            and mock_tms_mode
            and principal.token_use == "public_demo"
            and principal.tenant_id == "local-demo"
            and "demo_operator" in principal.roles
        )
        if not (is_full_operator or is_public_demo_operator):
            raise HTTPException(status_code=403, detail="operator role required")
        return principal

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        if app_environment == "production" and (
            not resolved_auth_secret or len(resolved_auth_secret.encode("utf-8")) < 32
        ):
            raise RuntimeError("API_AUTH_SECRET must contain at least 32 bytes in production")
        owns_stores = orchestrator is None
        if orchestrator is not None:
            if app_environment == "local_demo":
                if local_demo_credentials is None or local_mock_tms_adapter is None:
                    raise RuntimeError("local-demo adapters were not initialized")
                mock_adapter = local_mock_tms_adapter
                orchestrator.credential_provider = local_demo_credentials
                mock_adapter.write_store = orchestrator.write_store
                orchestrator.configure_client_factory(
                    lambda _: mock_adapter,
                    simulated=True,
                )
            elif mock_tms_mode:
                if mock_tms_credentials is None or local_mock_tms_adapter is None:
                    raise RuntimeError("mock TMS adapters were not initialized")
                mock_adapter = local_mock_tms_adapter
                orchestrator.credential_provider = mock_tms_credentials
                mock_adapter.write_store = orchestrator.write_store
                orchestrator.configure_client_factory(
                    lambda _: mock_adapter,
                    simulated=True,
                )
            elif credential_provider is not None:
                validate_credential_provider(credential_provider)
                orchestrator.credential_provider = credential_provider
            elif app_environment == "production":
                provider = EnvironmentCredentialProvider()
                validate_credential_provider(provider)
                orchestrator.credential_provider = provider
            if messaging_adapter is not None:
                orchestrator.messaging_adapter = messaging_adapter
            orchestrator.reminder_initial_wait_seconds = reminder_initial_wait_seconds
            orchestrator.reminder_response_timeout_seconds = reminder_response_timeout_seconds
            active_orchestrator = orchestrator
            provider = active_orchestrator.credential_provider
        else:
            provider = (
                local_demo_credentials
                if app_environment == "local_demo"
                else (mock_tms_credentials if mock_tms_mode else credential_provider)
            )
            if (app_environment == "local_demo" or mock_tms_mode) and (
                provider is None or local_mock_tms_adapter is None
            ):
                raise RuntimeError("mock TMS adapters were not initialized")
            if provider is None:
                provider = (
                    InMemoryCredentialProvider()
                    if app_environment in {"evaluation", "local_demo"}
                    or (app_environment == "development" and not polling_enabled)
                    else EnvironmentCredentialProvider()
                )
            validate_credential_provider(provider)
            conv_store = ConversationStore(resolved_db)
            write_store = WriteStore(resolved_db)
            active_orchestrator = NDROrchestrator(
                conv_store,
                write_store,
                credential_provider=provider,
                messaging_adapter=messaging_adapter or RecordingMessagingAdapter(),
                reminder_initial_wait_seconds=reminder_initial_wait_seconds,
            )
            active_orchestrator.reminder_response_timeout_seconds = (
                reminder_response_timeout_seconds
            )
            if app_environment == "local_demo" or mock_tms_mode:
                if local_mock_tms_adapter is None:
                    raise RuntimeError("mock TMS adapter was not initialized")
                mock_adapter = local_mock_tms_adapter
                mock_adapter.write_store = write_store
                active_orchestrator.configure_client_factory(
                    lambda _: mock_adapter,
                    simulated=True,
                )
        intake_store = NDRIntakeStore(resolved_db)
        active_orchestrator.brand_config_provider = resolved_brand_config_provider
        application.state.orchestrator = active_orchestrator
        application.state.intake_store = intake_store
        application.state.local_mock_tms_adapter = local_mock_tms_adapter
        polling_service = None
        reminder_scheduler = None
        try:
            workflow_store: WorkflowStore = active_orchestrator.workflow_store
            application.state.workflow_store = workflow_store
            if reminder_scheduler_enabled:
                reminder_scheduler = ReminderScheduler(
                    workflow_store,
                    active_orchestrator.messaging_adapter,
                    initial_wait_seconds=reminder_initial_wait_seconds,
                    response_timeout_seconds=reminder_response_timeout_seconds,
                    interval_seconds=reminder_scheduler_interval_seconds,
                    lease_seconds=reminder_lease_seconds,
                )
                reminder_scheduler.start()
            if polling_enabled:
                tenant_ids = getattr(provider, "tenant_ids", ())
                if not tenant_ids:
                    raise RuntimeError(
                        "NDR polling requires server-side credentials for at least one tenant"
                    )
                interval_seconds = float(os.getenv("NDR_POLLING_INTERVAL_SECONDS", "60"))
                polling_service = NDRPollingService(
                    intake_store,
                    active_orchestrator,
                    provider,
                    tenant_ids,
                    interval_seconds=interval_seconds,
                )
                polling_service.start()
            elif mock_tms_mode and local_mock_tms_adapter is not None and local_mock_tms_adapter._records:
                tenant_ids = getattr(provider, "tenant_ids", ())
                if tenant_ids:
                    NDRPollingService(
                        intake_store,
                        active_orchestrator,
                        provider,
                        tenant_ids,
                        client_factory=active_orchestrator._client_factory,
                    ).poll_once()
            yield
        finally:
            try:
                if polling_service is not None:
                    await polling_service.stop()
            finally:
                if reminder_scheduler is not None:
                    await reminder_scheduler.stop()
                intake_store.close()
                if owns_stores:
                    active_orchestrator.workflow_store.close()
                    conv_store.close()
                    write_store.close()

    application = FastAPI(title="Dellivery NDR Rescue Agent", lifespan=lifespan)

    cors_origins = [
        origin.strip()
        for origin in os.getenv("CORS_ALLOW_ORIGINS", "").split(",")
        if origin.strip()
    ]
    if cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Accept"],
        )

    @application.middleware("http")
    async def enforce_local_demo_loopback(request: Request, call_next):
        if app_environment != "local_demo":
            return await call_next(request)

        server = request.scope.get("server")
        try:
            server_is_loopback = (
                server is not None and ipaddress.ip_address(server[0]).is_loopback
            )
        except (TypeError, ValueError):
            server_is_loopback = False
        if not server_is_loopback:
            return JSONResponse(
                status_code=403,
                content={"detail": "local_demo must be bound to a loopback address"},
            )
        return await call_next(request)

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        del request
        details = [
            {
                "loc": error.get("loc", ()),
                "msg": error.get("msg", "Invalid request"),
                "type": error.get("type", "value_error"),
            }
            for error in exc.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": details})

    @application.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @application.post("/api/demo/session")
    def create_public_demo_session(request: Request) -> dict:
        if not public_demo_enabled:
            raise HTTPException(status_code=404, detail="not found")
        if not resolved_auth_secret or len(resolved_auth_secret.encode("utf-8")) < 32:
            raise HTTPException(status_code=503, detail="API authentication is not configured")

        forwarded = request.headers.get("x-forwarded-for", "")
        client_ip = (
            forwarded.split(",")[0].strip()
            if forwarded.strip()
            else (request.client.host if request.client else "unknown")
        )
        now = time.monotonic()
        with demo_rate_lock:
            bucket = demo_rate_buckets[client_ip]
            while bucket and now - bucket[0] >= 60.0:
                bucket.popleft()
            if len(bucket) >= public_demo_rate_limit:
                retry_after = max(1, int(60.0 - (now - bucket[0])) + 1)
                raise HTTPException(
                    status_code=429,
                    detail="Too many demo session requests. Please try again shortly.",
                    headers={"Retry-After": str(retry_after)},
                )
            bucket.append(now)

        token = jwt.encode(
            {
                "exp": int(time.time()) + public_demo_ttl_seconds,
                "iss": issuer,
                "aud": audience,
                "sub": "public-demo-visitor",
                "tenant_id": "local-demo",
                "roles": ["demo_operator"],
                "scope": "public_demo",
                "token_use": "public_demo",
            },
            resolved_auth_secret,
            algorithm="HS256",
        )
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": public_demo_ttl_seconds,
            "tenant_id": "local-demo",
            "mode": "public_demo",
        }

    @application.get("/api/ops/ndr-intake")
    def ndr_intake_status(
        tenant_id: str = Depends(authenticated_tenant),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict:
        if app_environment not in {"production", "local_demo"}:
            raise HTTPException(status_code=404, detail="not found")
        store: NDRIntakeStore = application.state.intake_store
        checkpoint = store.get_checkpoint(tenant_id)
        return {
            "checkpoint": asdict(checkpoint) if checkpoint else None,
            "events": [asdict(event) for event in store.list_events(tenant_id, limit)],
        }

    def serialize_case(case: OperationsCase) -> dict:
        return asdict(case)

    def serialize_audit_event(event: dict) -> dict:
        try:
            details = json.loads(event["details_json"])
        except (KeyError, TypeError, ValueError):
            details = {}
        return {
            "event_type": event["event_type"],
            "actor_id": event["actor_id"],
            "details": details if isinstance(details, dict) else {},
            "created_at": event["created_at"],
        }

    @application.get(
        "/api/ops/conversations",
        response_model=ConversationListResponse,
    )
    def list_operations_conversations(
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0, le=1_000_000),
        status: ConversationState | None = Query(default=None),
        search: str | None = Query(default=None, max_length=128),
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> ConversationListResponse:
        store: ConversationStore = application.state.orchestrator.conv_store
        try:
            conversations, total = store.list_conversations(
                principal.tenant_id,
                limit=limit,
                offset=offset,
                status=status.value if status else None,
                search=search,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid conversation filter") from exc
        return ConversationListResponse(
            conversations=[
                ConversationSummary.model_validate(conversation)
                for conversation in conversations
            ],
            total=total,
            limit=limit,
            offset=offset,
        )

    @application.get(
        "/api/ops/conversations/{conversation_id}",
        response_model=ConversationDetailResponse,
    )
    def get_operations_conversation(
        conversation_id: str,
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> ConversationDetailResponse:
        orchestrator_store: ConversationStore = application.state.orchestrator.conv_store
        loaded = orchestrator_store.get(
            conversation_id,
            tenant_id=principal.tenant_id,
        )
        if loaded is None:
            raise HTTPException(status_code=404, detail="conversation not found")
        record, _ = loaded
        workflow_state = ConversationWorkflowState(
            state=record.state,
            pending_action=record.pending_action,
            escalation_reason=record.escalation_reason,
            automation_paused=record.automation_paused,
            human_owner_id=record.human_owner_id,
            human_owned_at=record.human_owned_at,
            resume_state=record.resume_state,
            waiting_generation=record.waiting_generation,
            write_actions=(
                record.collected_data.get("write_actions", {})
                if isinstance(record.collected_data.get("write_actions", {}), dict)
                else {}
            ),
            operator_instruction=(
                record.collected_data.get("operator_instruction")
                if isinstance(record.collected_data.get("operator_instruction"), str)
                else None
            ),
        )
        return ConversationDetailResponse(
            conversation_id=record.conversation_id,
            awb=record.awb,
            ndr_id=record.ndr_id,
            status=record.state,
            reason_code=record.reason_code,
            created_at=record.created_at,
            updated_at=record.updated_at,
            messages=_conversation_message_views(
                application.state.workflow_store,
                principal.tenant_id,
                record.conversation_id,
            ),
            workflow_state=workflow_state,
        )

    @application.get("/api/ops/cases")
    def list_operations_cases(
        status: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0, le=1_000_000),
        search: str | None = Query(default=None, max_length=128),
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> dict:
        store: WorkflowStore = application.state.workflow_store
        statuses = tuple(status.split(",")) if status else ("pending", "assigned", "in_progress")
        try:
            cases, total = store.list_case_page(
                principal.tenant_id,
                statuses=statuses,
                limit=limit,
                offset=offset,
                search=search,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid case filter") from exc
        return {
            "cases": [serialize_case(case) for case in cases],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    @application.get(
        "/api/ops/metrics",
        response_model=OperationsMetricsResponse,
    )
    def get_operations_metrics(
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> OperationsMetricsResponse:
        store: WorkflowStore = application.state.workflow_store
        return OperationsMetricsResponse(
            **store.dashboard_metrics(principal.tenant_id)
        )

    @application.get("/api/ops/cases/{case_id}")
    def get_operations_case(
        case_id: str,
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> dict:
        store: WorkflowStore = application.state.workflow_store
        case = store.get_case(principal.tenant_id, case_id)
        if case is None:
            raise HTTPException(status_code=404, detail="case not found")
        orchestrator_store: ConversationStore = application.state.orchestrator.conv_store
        loaded = orchestrator_store.get(
            case.conversation_id,
            tenant_id=principal.tenant_id,
        )
        if loaded is None:
            raise HTTPException(status_code=404, detail="conversation not found")
        record, _ = loaded
        messages = _conversation_message_views(
            store,
            principal.tenant_id,
            case.conversation_id,
        )
        return {
            "case": serialize_case(case),
            "audit_events": [
                serialize_audit_event(event)
                for event in store.list_audit_events(
                    principal.tenant_id,
                    case_id=case.case_id,
                )
            ],
            "conversation": {
                "conversation_id": record.conversation_id,
                "awb": record.awb,
                "ndr_id": record.ndr_id,
                "reason_code": record.reason_code,
                "state": record.state.value,
                "messages": messages,
            },
        }

    @application.post("/api/ops/cases/{case_id}/assign")
    def assign_operations_case(
        case_id: str,
        payload: AssignCaseRequest,
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> dict:
        store: WorkflowStore = application.state.workflow_store
        try:
            case = store.assign_case(
                principal.tenant_id,
                case_id,
                principal.subject,
                payload.operator_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="case not found") from exc
        except WorkflowConflictError as exc:
            raise HTTPException(status_code=409, detail="case is not available for assignment") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid operator assignment") from exc
        return {"case": serialize_case(case)}

    @application.post("/api/ops/cases/{case_id}/claim")
    def claim_operations_case(
        case_id: str,
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> dict:
        store: WorkflowStore = application.state.workflow_store
        try:
            case = store.claim_case(
                principal.tenant_id,
                case_id,
                principal.subject,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="case not found") from exc
        except WorkflowConflictError as exc:
            raise HTTPException(status_code=409, detail="case is not available") from exc
        return {"case": serialize_case(case)}

    @application.post("/api/ops/cases/{case_id}/release")
    def release_operations_case(
        case_id: str,
        payload: ReleaseCaseRequest = Body(default=ReleaseCaseRequest()),
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> dict:
        store: WorkflowStore = application.state.workflow_store
        try:
            case = store.release_case(
                principal.tenant_id,
                case_id,
                principal.subject,
                resume_automation=payload.resume_automation,
                reminder_delay_seconds=reminder_initial_wait_seconds,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="case not found") from exc
        except WorkflowForbiddenError as exc:
            raise HTTPException(status_code=403, detail="case is assigned to another operator") from exc
        except WorkflowConflictError as exc:
            raise HTTPException(status_code=409, detail="case cannot be released") from exc
        return {"case": serialize_case(case)}

    @application.patch("/api/ops/cases/{case_id}/status")
    def update_operations_case_status(
        case_id: str,
        payload: UpdateCaseStatusRequest,
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> dict:
        store: WorkflowStore = application.state.workflow_store
        try:
            case = store.update_case_status(
                principal.tenant_id,
                case_id,
                principal.subject,
                payload.status,
                resolution_outcome=payload.resolution_outcome,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="case not found") from exc
        except WorkflowForbiddenError as exc:
            raise HTTPException(status_code=403, detail="case is assigned to another operator") from exc
        except WorkflowConflictError as exc:
            raise HTTPException(status_code=409, detail="case status transition is not allowed") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid status or resolution outcome") from exc
        return {"case": serialize_case(case)}

    @application.post("/api/ops/cases/{case_id}/notes")
    def add_operations_case_note(
        case_id: str,
        payload: OperatorNoteRequest,
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> dict:
        store: WorkflowStore = application.state.workflow_store
        try:
            event = store.add_case_note(
                principal.tenant_id,
                case_id,
                principal.subject,
                payload.text,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="case not found") from exc
        except WorkflowForbiddenError as exc:
            raise HTTPException(status_code=403, detail="operator does not own this case") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid internal note") from exc
        return {"audit_event": serialize_audit_event(event)}

    @application.post("/api/ops/cases/{case_id}/responses")
    def record_operator_response(
        case_id: str,
        payload: OperatorResponseRequest,
        principal: AuthenticatedPrincipal = Depends(authenticated_operator),
    ) -> dict:
        store: WorkflowStore = application.state.workflow_store
        try:
            status = store.record_operator_response(
                principal.tenant_id,
                case_id,
                principal.subject,
                payload.text,
                application.state.orchestrator.messaging_adapter,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="case not found") from exc
        except WorkflowForbiddenError as exc:
            raise HTTPException(status_code=403, detail="operator does not own this conversation") from exc
        return {"delivery_status": status.value}

    @application.post("/api/eval/conversations", response_model=EvalCreateConversationResponse)
    def create_eval_conversation(
        payload: EvalCreateConversationRequest,
        tenant_id: str = Depends(authenticated_tenant),
    ) -> EvalCreateConversationResponse:
        orch: NDROrchestrator = application.state.orchestrator
        if app_environment == "local_demo" and payload.tms_api_key is not None:
            raise HTTPException(
                status_code=422,
                detail="Do not supply TMS credentials in local-demo mode",
            )
        try:
            record, replies = orch.start_conversation(
                payload.awb,
                (
                    None
                    if mock_tms_mode
                    else (
                        payload.tms_api_key.get_secret_value()
                        if payload.tms_api_key is not None
                        else None
                    )
                ),
                tenant_id=tenant_id,
            )
        except CredentialError as exc:
            raise HTTPException(status_code=503, detail="TMS credential is unavailable") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid conversation request") from exc
        except TMSError as exc:
            raise _safe_tms_error(exc) from exc
        return EvalCreateConversationResponse(
            conversation_id=record.conversation_id,
            messages=[EvalMessageText(text=m) for m in replies],
        )

    @application.post("/api/eval/conversations/{conversation_id}/messages", response_model=EvalSendMessageResponse)
    def send_eval_message(
        conversation_id: str,
        payload: EvalSendMessageRequest,
        tenant_id: str = Depends(authenticated_tenant),
    ) -> EvalSendMessageResponse:
        orch: NDROrchestrator = application.state.orchestrator
        try:
            replies = orch.handle_customer_message(
                conversation_id,
                payload.text,
                tenant_id=tenant_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="conversation not found") from exc
        except TMSError as exc:
            raise _safe_tms_error(exc) from exc
        return EvalSendMessageResponse(messages=[EvalMessageText(text=m) for m in replies])

    dist_dir = Path(
        os.getenv(
            "FRONTEND_DIST_DIR",
            str(Path(__file__).resolve().parents[2] / "frontend" / "dist"),
        )
    )
    if dist_dir.is_dir() and (dist_dir / "index.html").is_file():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            application.mount("/assets", StaticFiles(directory=assets_dir), name="assets")
        dist_root = dist_dir.resolve()
        index_html = dist_root / "index.html"

        @application.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str):
            if full_path == "api" or full_path.startswith("api/") or full_path == "health":
                raise HTTPException(status_code=404, detail="not found")
            if full_path:
                candidate = (dist_root / full_path).resolve()
                try:
                    candidate.relative_to(dist_root)
                except ValueError:
                    raise HTTPException(status_code=404, detail="not found")
                if candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(index_html)

    return application


app = create_app()
