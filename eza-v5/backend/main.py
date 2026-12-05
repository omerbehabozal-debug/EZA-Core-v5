# -*- coding: utf-8 -*-
"""
EZA-Core V6 - Ethical Zekâ Altyapısı
Main FastAPI Application
"""

import logging
import sys
from pathlib import Path

# Add parent directory to Python path for imports
backend_dir = Path(__file__).parent
project_root = backend_dir.parent
sys.path.insert(0, str(project_root))

from fastapi import FastAPI, HTTPException, status, Depends, Request, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from contextlib import asynccontextmanager
import json
import asyncio
import traceback

from backend.routers import (
    standalone, proxy, proxy_lite, admin, media, autonomy,
    institution, gateway, regulator_router, btk_router, eu_ai_router,
    platform_router, corporate_router, internal_proxy, multimodal,
    test_results, monitor, monitor_ws, standalone_mirror, debug_openai, mirror_network,
    ops_telemetry, standalone_conversations,
)
from backend.routers import proxy_lite_media
from backend.core.utils.dependencies import init_db, init_redis, init_vector_db, get_db
from backend.security.logger_filter import setup_security_logging
from backend.learning.vector_store import VectorStore
from backend.config import get_settings
from backend.core.openai.config import log_openai_config_startup
from backend.services.mirror.mirror_scene_asset_config import (
    MirrorSceneAssetConfigError,
    validate_mirror_scene_asset_startup_config,
)
from backend.services.business_yansi.answers import run_business_or_standard_pipeline as run_full_pipeline
from backend.api.streaming import stream_standalone_response
from backend.services.standalone.generation_persistence import (
    GenerationPersistenceContext,
    build_completion_persistence_status,
    persist_assistant_turn_after_generation,
    persist_user_turn_before_generation,
    try_resolve_generation_persistence,
)
from backend.core.schemas.pipeline import (
    PipelineResponse, StandaloneRequest, ProxyRequest, ProxyLiteRequest
)
from backend.auth.deps import require_admin, require_corporate_or_admin, require_regulator_or_admin
from backend.security.rate_limit import (
    rate_limit_standalone,
    rate_limit_proxy,
    rate_limit_regulator_feed,
)
from backend.security.production_surface import (
    public_internal_error_content,
    public_safe_5xx_detail_code,
    normalize_public_http_error_content,
)
from backend.security.public_demo_guard import enforce_public_demo_limits
from backend.auth.api_key import require_api_key
from backend.auth.deps import security
from backend.core.account.guards import assert_can_send_message, enforce_standalone_message_quota
from backend.services.mirror_network.yansi_own_continuation import (
    record_own_continuation_started_best_effort,
)
from backend.core.account.guest_identity import GUEST_TOKEN_HEADER

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)

# Suppress SQLAlchemy engine logging to prevent rate limit issues on Railway
# Set to WARNING to only show warnings and errors, not INFO-level query logs
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy.pool").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy.dialects").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager"""
    # Startup - with error handling for optional dependencies
    try:
        await init_db()
        logging.info("Database initialized")
    except Exception as e:
        logging.warning(f"Database initialization failed (optional): {e}")
    
    try:
        await init_redis()
        logging.info("Redis initialized")
    except Exception as e:
        logging.warning(f"Redis initialization failed (optional): {e}")
    
    try:
        await init_vector_db()
        logging.info("Vector DB initialized")
    except Exception as e:
        logging.warning(f"Vector DB initialization failed (optional): {e}")
    
    # Initialize vector store
    try:
        app.state.vector_store = VectorStore()
        logging.info("Vector store initialized")
    except Exception as e:
        logging.warning(f"Vector store initialization failed (optional): {e}")
        app.state.vector_store = None
    
    # Demo organization seeding removed - production mode
    # Organizations must be created through API

    try:
        log_openai_config_startup()
    except Exception as e:
        logging.warning(f"OpenAI config startup log failed: {e}")

    try:
        validate_mirror_scene_asset_startup_config()
        app.state.mirror_scene_asset_config_ok = True
        logging.info("Mirror scene asset config validated")
    except MirrorSceneAssetConfigError as e:
        app.state.mirror_scene_asset_config_ok = False
        logging.error(
            "Mirror scene asset config invalid — API stays up; mirror scene routes may fail until fixed:\n%s",
            e,
        )

    # Optional in-process media observation worker (Railway API process).
    # Claims only when feature flag + vision model + credentials are ready.
    observe_stop: asyncio.Event | None = None
    observe_task: asyncio.Task | None = None
    try:
        from backend.services.business_yansi.image_observe import credentials_ready
        from backend.services.business_yansi.media_observations import (
            analyzer_ready,
            enabled,
            inprocess_worker_enabled,
        )
        from backend.worker.media_observe import serve as media_observe_serve

        if inprocess_worker_enabled() and enabled() and analyzer_ready() and credentials_ready():
            from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

            from backend.core.utils.database_url import normalize_async_database_url

            observe_stop = asyncio.Event()
            db_url = normalize_async_database_url(get_settings().DATABASE_URL)
            observe_engine = create_async_engine(db_url)
            observe_factory = async_sessionmaker(observe_engine, expire_on_commit=False)

            async def _run_media_observe() -> None:
                try:
                    await media_observe_serve(observe_factory, stop=observe_stop)
                except Exception:
                    logging.exception("media_observe_inprocess_crashed")
                finally:
                    await observe_engine.dispose()

            observe_task = asyncio.create_task(_run_media_observe(), name="media_observe")
            logging.info("media_observe_inprocess_started")
        else:
            logging.info(
                "media_observe_inprocess_skipped enabled=%s inprocess=%s analyzer=%s",
                enabled(),
                inprocess_worker_enabled(),
                analyzer_ready(),
            )
    except Exception as e:
        logging.warning("media_observe_inprocess_init_failed: %s", e)

    yield

    # Shutdown
    if observe_stop is not None:
        observe_stop.set()
    if observe_task is not None:
        try:
            await asyncio.wait_for(observe_task, timeout=5.0)
        except Exception:
            observe_task.cancel()
            try:
                await observe_task
            except Exception:
                pass


settings = get_settings()

app = FastAPI(
    title=settings.PROJECT_NAME,
    description="Global ethical AI decision routing infrastructure - Enterprise Edition",
    version="6.0.0",
    lifespan=lifespan
)

# Add API key documentation to OpenAPI schema
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    
    from fastapi.openapi.utils import get_openapi
    
    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    
    # Add API key security scheme
    openapi_schema["components"]["securitySchemes"] = {
        "ApiKeyAuth": {
            "type": "apiKey",
            "in": "header",
            "name": "X-Api-Key",
            "description": "API Key for authentication. Use either:\n"
                          "- Admin API Key: Set via EZA_ADMIN_API_KEY environment variable\n"
                          "- Organization API Key: Format 'ezak_<random>' (created via /api/org/{org_id}/api-key/create)\n"
                          "- Development: Optional in dev mode (ENV=dev)"
        },
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": "JWT token for user authentication"
        }
    }
    
    app.openapi_schema = openapi_schema
    return app.openapi_schema

app.openapi = custom_openapi

# CORS middleware with domain whitelist
allowed_origins = [
    "https://standalone.ezacore.ai",
    "https://proxy.ezacore.ai",
    "https://proxy-lite.ezacore.ai",  # Proxy-Lite domain
    "https://corporate.ezacore.ai",
    "https://regulator.ezacore.ai",
    "https://platform.ezacore.ai",
    "https://admin.ezacore.ai",
    "https://rtuk.ezacore.ai",
    "https://sanayi.ezacore.ai",
    "https://tech.ezacore.ai",  # Sanayi panel alternative domain
    "https://finance.ezacore.ai",
    "https://health.ezacore.ai",
    "https://eza.global",  # Documentation site
    "https://www.eza.global",  # Documentation site (www)
    # Vercel domains - will be checked dynamically
    "http://localhost:3000",
    "http://localhost:3001",
    "http://localhost:3002",  # RTÜK dev port
    "http://localhost:3003",  # Sanayi dev port
    "http://localhost:3004",  # Finance dev port
    "http://localhost:3005",  # Health dev port
    "http://localhost:3006",  # eza.global dev port
    "http://localhost:3007",  # eza.global dev port (alternative)
    "http://localhost:3008",  # Additional dev port
    "http://localhost:3009",  # Additional dev port
    "http://localhost:3010",  # Additional dev port
    "http://127.0.0.1:3000",
    "http://127.0.0.1:3001",
    "http://127.0.0.1:3002",  # RTÜK dev port
    "http://127.0.0.1:3003",  # Sanayi dev port
    "http://127.0.0.1:3004",  # Finance dev port
    "http://127.0.0.1:3005",  # Health dev port
    "http://127.0.0.1:3006",  # eza.global dev port
    "http://127.0.0.1:3007",  # eza.global dev port (alternative)
    "http://127.0.0.1:3008",
    "http://127.0.0.1:3009",  # Additional dev port
    "http://127.0.0.1:3010",  # Additional dev port
    # Note: FastAPI CORSMiddleware doesn't support wildcards
    # All subdomains must be explicitly listed
]

# Setup security logging
setup_security_logging()

# CRITICAL: CORS middleware must be added AFTER other middleware
# Middleware executes in REVERSE order (last added = first executed)
# We want CORS to execute FIRST to handle preflight requests
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)

# Organization Guard Middleware (Enterprise Lock)
# This must be added BEFORE CORS middleware so it executes AFTER CORS
# This ensures OPTIONS requests pass through CORS first
from backend.middleware.organization_guard import OrganizationGuardMiddleware
app.add_middleware(OrganizationGuardMiddleware)

# Phase 8.8 — opaque request correlation (outermost = last added)
from backend.observability.middleware import RequestIdMiddleware
from backend.observability.request_id import REQUEST_ID_HEADER, get_request_id
from backend.observability.ops_events import emit_ops_event
from backend.observability import error_codes as ops_codes

app.add_middleware(RequestIdMiddleware)

# Exception handlers to ensure CORS headers are always sent
@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Handle HTTP exceptions with CORS headers"""
    origin = request.headers.get("origin")
    # Check if origin is in allowed list
    if origin in allowed_origins:
        cors_origin = origin
    else:
        cors_origin = allowed_origins[0] if allowed_origins else "*"

    request_id = getattr(request.state, "request_id", None) or get_request_id()
    headers = {
        "Access-Control-Allow-Origin": cors_origin,
        "Access-Control-Allow-Credentials": "true",
        "Access-Control-Allow-Methods": "*",
        "Access-Control-Allow-Headers": "*",
    }
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id

    # Server-only breadcrumb for intentional 5xx domain codes (no secrets / raw detail).
    if exc.status_code >= 500:
        safe_code = public_safe_5xx_detail_code(exc.detail)
        if safe_code:
            logging.warning(
                "http_5xx_domain_code code=%s status=%s path=%s request_id=%s",
                safe_code,
                exc.status_code,
                request.url.path,
                request_id or "-",
            )
        else:
            logging.warning(
                "http_5xx_masked status=%s path=%s request_id=%s",
                exc.status_code,
                request.url.path,
                request_id or "-",
            )

    return JSONResponse(
        status_code=exc.status_code,
        content=normalize_public_http_error_content(exc.status_code, exc.detail),
        headers=headers,
    )


@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    """Handle all exceptions with CORS headers"""
    request_id = getattr(request.state, "request_id", None) or get_request_id()
    emit_ops_event(
        "internal_error",
        code=ops_codes.INTERNAL_ERROR,
        outcome="failure",
    )
    # Never log exception args that may contain PII — message class only.
    logging.exception("Unhandled exception type=%s", type(exc).__name__)
    origin = request.headers.get("origin")
    # Check if origin is in allowed list
    if origin in allowed_origins:
        cors_origin = origin
    else:
        cors_origin = allowed_origins[0] if allowed_origins else "*"

    content = public_internal_error_content()
    if request_id:
        content = {**content, "request_id": request_id}
    headers = {
        "Access-Control-Allow-Origin": cors_origin,
        "Access-Control-Allow-Credentials": "true",
        "Access-Control-Allow-Methods": "*",
        "Access-Control-Allow-Headers": "*",
    }
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id

    return JSONResponse(
        status_code=500,
        content=content,
        headers=headers,
    )

# Include routers
# OLD auth.router removed - using production_auth.router instead
from backend.routers import production_auth, account_entitlements
app.include_router(production_auth.router, prefix="/api/auth", tags=["Production Auth"])
app.include_router(account_entitlements.router, prefix="/api/account", tags=["Account Entitlements"])
app.include_router(ops_telemetry.router)

from backend.api.routers.safemode_router import router as safemode_router
app.include_router(safemode_router)
from backend.api.routers.admin_events_router import router as admin_events_router
app.include_router(admin_events_router)
from backend.api.routers.admin_system_router import router as admin_system_router
app.include_router(admin_system_router)
from backend.api.routers.admin_governance_router import router as admin_governance_router
app.include_router(admin_governance_router)
from backend.api.routers.experience_events_router import router as experience_events_router
app.include_router(experience_events_router)
# standalone.router removed - using direct endpoint in main.py instead
# app.include_router(standalone.router, prefix="/api/standalone", tags=["Standalone"])
app.include_router(standalone_mirror.router)
app.include_router(debug_openai.router)
from backend.routers import business_yansi
from backend.routers import business_onboarding, business_direct
from backend.routers import corporate_onboarding, corporate_workspace
from backend.routers import yansi_v2
app.include_router(business_yansi.router)
app.include_router(business_onboarding.router)
app.include_router(business_direct.router)
app.include_router(corporate_onboarding.router)
app.include_router(corporate_workspace.router)
app.include_router(yansi_v2.router)
app.include_router(mirror_network.router)
app.include_router(mirror_network.debug_router)
from backend.routers import conversation_groups
app.include_router(conversation_groups.router)
app.include_router(standalone_conversations.router)
app.include_router(standalone_conversations.owner_inventory_router)
app.include_router(proxy.router, prefix="/api/proxy", tags=["Proxy"])
from backend.routers import proxy_corporate, proxy_websocket, proxy_audit, proxy_pipeline, proxy_analysis, organization, policy_management, usage_analytics, billing, sla_monitoring, telemetry_websocket, alerting
from backend.routers import rtuk_endpoints, sanayi_endpoints, finance_endpoints, health_endpoints
app.include_router(proxy_corporate.router, prefix="/api/proxy", tags=["Proxy-Corporate"])
app.include_router(proxy_analysis.router, prefix="/api/proxy/analysis", tags=["Proxy-Analysis"])
app.include_router(proxy_audit.router, prefix="/api/proxy", tags=["Proxy-Audit"])
app.include_router(rtuk_endpoints.router, prefix="/api/proxy", tags=["RTÜK"])
app.include_router(sanayi_endpoints.router, prefix="/api/proxy", tags=["Sanayi Bakanlığı"])
app.include_router(finance_endpoints.router, prefix="/api/proxy", tags=["BDDK/SPK"])
app.include_router(health_endpoints.router, prefix="/api/proxy", tags=["Sağlık Bakanlığı"])
app.include_router(proxy_pipeline.router, prefix="/api/proxy", tags=["Proxy-Pipeline"])
app.include_router(proxy_websocket.router, tags=["Proxy-WebSocket"])

# Telemetry WebSocket endpoints
from backend.routers import telemetry_websocket
app.include_router(telemetry_websocket.router, prefix="/ws", tags=["Telemetry-WebSocket"])

# Alerting endpoints
app.include_router(alerting.router, prefix="/api/org", tags=["Alerting"])
app.include_router(organization.router, prefix="/api/org", tags=["Organization"])
app.include_router(policy_management.router, prefix="/api/policy", tags=["Policy"])
app.include_router(usage_analytics.router, prefix="/api/org", tags=["Usage-Analytics"])
app.include_router(billing.router, prefix="/api/org", tags=["Billing"])
app.include_router(sla_monitoring.router, prefix="/api/org", tags=["SLA-Monitoring"])
app.include_router(proxy_lite.router, prefix="/api/proxy-lite", tags=["Proxy-Lite"])
app.include_router(proxy_lite_media.router, prefix="/api/proxy-lite", tags=["Proxy-Lite"])
app.include_router(admin.router, prefix="/api/admin", tags=["Admin"])

# Internal setup endpoints (⚠️ FOR INTERNAL USE ONLY - PROTECTED BY INTERNAL_SETUP_KEY)
from backend.routers import internal_setup
app.include_router(internal_setup.router)
app.include_router(media.router, prefix="/api/media", tags=["Media"])
app.include_router(autonomy.router, prefix="/api/autonomy", tags=["Autonomy"])
app.include_router(institution.router, prefix="/api/institution", tags=["Institution"])
app.include_router(gateway.router, prefix="/api/gateway", tags=["Gateway"])
app.include_router(internal_proxy.router, tags=["Proxy-Internal"])
app.include_router(multimodal.router, tags=["Multimodal"])

# EZA-Regulation-API v1.0 routers
app.include_router(regulator_router.router, prefix="/api/regulator", tags=["Regulator (RTÜK)"])
app.include_router(btk_router.router, prefix="/api/btk", tags=["BTK"])
app.include_router(eu_ai_router.router, prefix="/api/eu-ai", tags=["EU AI Act"])
app.include_router(platform_router.router, prefix="/api/platform", tags=["Platform"])
from backend.routers import platform_organizations
app.include_router(platform_organizations.router, prefix="/api/platform", tags=["Platform-Organizations"])
app.include_router(corporate_router.router, prefix="/api/corporate", tags=["Corporate"])

# Test Results API
app.include_router(test_results.router, prefix="/api/test-results", tags=["Test Results"])

# Public Test Results API (Snapshot-based, cached, key-protected)
from backend.routers import public_test_results, publish_test_snapshot, mirror_scene_assets, profile_avatars
app.include_router(public_test_results.router, prefix="/api/public", tags=["Public Benchmarks"])
app.include_router(publish_test_snapshot.router, prefix="/api/public", tags=["Public Benchmarks"])
app.include_router(mirror_scene_assets.router, prefix="/api/public", tags=["Public Mirror Assets"])
app.include_router(profile_avatars.router, prefix="/api/public", tags=["Public Profile Avatars"])

# Monitor API (Live Telemetry - HTTP)
app.include_router(monitor.router, prefix="/api/monitor", tags=["Monitor"])

# Monitor WebSocket (Real-time Telemetry)
app.include_router(monitor_ws.router, prefix="/ws", tags=["Monitor WebSocket"])


@app.get("/metrics")
async def prometheus_metrics():
    """
    Prometheus metrics endpoint
    Exposes all EZA Proxy metrics in Prometheus format
    """
    from backend.infra.observability import get_prometheus_metrics
    metrics_text = get_prometheus_metrics()
    return Response(content=metrics_text, media_type="text/plain")


@app.get("/health")
async def health_check():
    """Minimal production health — no secrets, no dependency exception strings."""
    return {"status": "ok"}


@app.get("/")
async def root():
    """Root endpoint"""
    return {
        "name": settings.PROJECT_NAME,
        "description": "Ethical Zekâ Altyapısı - Enterprise Edition",
        "modes": ["standalone", "proxy", "proxy-lite"],
        "version": "6.0.0",
        "features": [
            "multi-tenant",
            "ai-gateway",
            "regulation-packs",
            "telemetry",
            "audit-logging"
        ]
    }


# ============================================================================
# Unified Pipeline Endpoints
# ============================================================================

@app.post("/api/standalone", response_model=PipelineResponse, status_code=status.HTTP_200_OK, tags=["Standalone"])
async def standalone_endpoint(
    request: StandaloneRequest,
    db=Depends(get_db),
    credentials=Depends(security),
    x_guest_token: str | None = Header(None, alias=GUEST_TOKEN_HEADER),
    _: None = Depends(rate_limit_standalone),
):
    """
    Standalone mode endpoint - Unified pipeline
    
    Returns:
    - Score mode (safe_only=False): assistant_answer, user_score, assistant_score
    - SAFE-only mode (safe_only=True): assistant_answer, safe_answer, mode="safe-only"
    
    Note: Public endpoint; message quota enforced per account tier.
    """
    from backend.services.mirror_network.guest_trial import begin_guest_turn, finish_guest_turn, guest_history, record_trial_continuation
    trial = await begin_guest_turn(db, request, credentials, x_guest_token)
    if trial is not None:
        row, cached = trial
        if cached:
            await db.rollback()
            return {"ok": True, "mode": "standalone", "data": cached["result"]}
        try:
            history = await guest_history(db, row, request)
            result = await run_full_pipeline(user_input=request.query_value, mode="standalone", db_session=None,
                safe_only=request.safe_only or False, analysis_model=request.model, chat_history=history)
            result = PipelineResponse.model_validate(result) if isinstance(result, dict) else result
            if not result.ok or not isinstance(result.data, dict):
                await db.rollback()
                return result
            answer = result.data.get("safe_answer") or result.data.get("assistant_answer") or ""
            await finish_guest_turn(db, row, request, answer, result.data)
            await record_trial_continuation(db, row, x_guest_token)
            return result
        except BaseException:
            await db.rollback()
            raise

    persistence = try_resolve_generation_persistence(request, credentials)
    from backend.services.mirror_network.public_replay_continuation import resolve_generation_replay_history
    chat_history = await resolve_generation_replay_history(db, request, persistence)

    await enforce_standalone_message_quota(
        db,
        message_text=request.query_value,
        credentials=credentials,
        guest_token=x_guest_token,
        chat_history=chat_history,
        source_id=request.clientUserMessageId,
    )
    await db.commit()
    await record_own_continuation_started_best_effort(
        db,
        lineage_proof_token=request.lineageProofToken,
        history=request.history,
        guest_token=x_guest_token,
        credentials=credentials,
    )

    if persistence is not None:
        await persist_user_turn_before_generation(
            db,
            persistence,
            content=request.query_value,
        )

    result = await run_full_pipeline(
        user_input=request.query_value,
        mode="standalone",
        db_session=db,
        safe_only=request.safe_only or False,
        analysis_model=request.model,
        chat_history=chat_history,
    )

    if persistence is not None and result.ok and result.data is not None:
        from backend.services.standalone.generation_persistence import (
            update_user_turn_evaluation,
        )

        data = result.data if isinstance(result.data, dict) else {}
        user_score = data.get("user_score")
        if user_score is not None:
            try:
                await update_user_turn_evaluation(
                    db,
                    persistence,
                    user_score=user_score,
                )
            except Exception:
                logging.getLogger(__name__).exception(
                    "Failed to update user-turn evaluation metadata"
                )

        assistant_persisted = False
        assistant_text = (
            data.get("safe_answer")
            or data.get("assistant_answer")
            or ""
        )
        if isinstance(assistant_text, str) and assistant_text.strip():
            try:
                persisted = await persist_assistant_turn_after_generation(
                    db,
                    persistence,
                    content=assistant_text,
                    assistant_score=data.get("assistant_score"),
                    behavioral=getattr(result, "behavioral", None),
                    safety=data.get("safety"),
                )
                if persisted is not None:
                    assistant_persisted = True
                    result.data["conversationPersistence"] = {
                        "userMessageId": persistence.client_user_message_id,
                        "assistantMessageId": persistence.client_assistant_message_id,
                        "assistantSequence": persisted.sequence,
                    }
            except Exception:
                logging.getLogger(__name__).exception(
                    "Failed to persist non-stream assistant turn"
                )
        result.data["persistence"] = build_completion_persistence_status(
            user_persisted=True,
            assistant_persisted=assistant_persisted,
        )

    return result


@app.post(
    "/api/standalone/stream",
    tags=["Standalone"],
    response_class=StreamingResponse,
    include_in_schema=True  # Explicitly include in OpenAPI schema
)
async def standalone_stream_endpoint(
    request: StandaloneRequest,
    db=Depends(get_db),
    credentials=Depends(security),
    x_guest_token: str | None = Header(None, alias=GUEST_TOKEN_HEADER),
    _: None = Depends(rate_limit_standalone),
):
    """
    Standalone mode streaming endpoint
    
    Streams response token by token:
    - data: {"token": "<word>"}
    - data: {"token": "<word>"}
    - ...
    - data: {"done": true, "assistant_score": 42, "user_score": 85}
    
    Note: Public endpoint; message quota enforced per account tier.
    """
    from backend.api.standalone_chat_memory import serialized_history_text

    from backend.services.mirror_network.guest_trial import begin_guest_turn, guest_history, guest_stream
    trial = await begin_guest_turn(db, request, credentials, x_guest_token)
    if trial is not None:
        row, cached = trial
        if cached:
            await db.rollback()
            async def replay_cached():
                import json
                yield "data: " + json.dumps({"token": cached["answer"]}) + "\n\n"
                yield "data: " + json.dumps({**cached["result"], "done": True}) + "\n\n"
            stream = replay_cached()
        else:
            try:
                history = await guest_history(db, row, request)
                enforce_public_demo_limits(request.query_value,
                    estimated_output_tokens=220 if request.safe_only else 180,
                    quota_context_text=serialized_history_text(request.query_value, history))
                stream = guest_stream(db, row, request, history, x_guest_token)
            except BaseException:
                await db.rollback()
                raise
        return StreamingResponse(stream, media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    persistence = try_resolve_generation_persistence(request, credentials)
    from backend.services.mirror_network.public_replay_continuation import resolve_generation_replay_history
    chat_history = await resolve_generation_replay_history(db, request, persistence)

    await enforce_standalone_message_quota(
        db,
        message_text=request.query_value,
        credentials=credentials,
        guest_token=x_guest_token,
        chat_history=chat_history,
        source_id=request.clientUserMessageId,
    )
    await db.commit()
    await record_own_continuation_started_best_effort(
        db,
        lineage_proof_token=request.lineageProofToken,
        history=request.history,
        guest_token=x_guest_token,
        credentials=credentials,
    )

    if persistence is not None:
        await persist_user_turn_before_generation(
            db,
            persistence,
            content=request.query_value,
        )

    enforce_public_demo_limits(
        request.query_value,
        estimated_output_tokens=220 if request.safe_only else 180,
        quota_context_text=serialized_history_text(request.query_value, chat_history),
    )
    return StreamingResponse(
        stream_standalone_response(
            query=request.query_value,
            safe_only=request.safe_only or False,
            db_session=db,
            analysis_model=request.model,
            chat_history=chat_history,
            persistence=persistence,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"  # Disable nginx buffering
        }
    )


@app.post("/api/proxy", response_model=PipelineResponse, status_code=status.HTTP_200_OK)
async def proxy_endpoint(
    request: ProxyRequest,
    db=Depends(get_db),
    _: dict = Depends(require_admin()),  # Admin only
    __: None = Depends(rate_limit_proxy)  # Rate limiting
):
    """
    Proxy mode endpoint - Unified pipeline
    
    Returns raw outputs, scores, and detailed analysis report in data field.
    
    Requires: admin role
    """
    result = await run_full_pipeline(user_input=request.message, mode="proxy", db_session=db)
    # Always return 200, even if ok=False (for frontend convenience)
    return result


@app.post("/api/proxy-lite", response_model=PipelineResponse, status_code=status.HTTP_200_OK)
async def proxy_lite_endpoint(
    request: ProxyLiteRequest,
    db=Depends(get_db),
    _: dict = Depends(require_corporate_or_admin())  # Corporate or admin
):
    """
    Proxy-Lite mode endpoint - Unified pipeline
    
    Returns concise summary with risk levels and recommendations in data field.
    
    Requires: corporate or admin role
    """
    # For proxy-lite, if output_text is provided, pass it to the pipeline
    result = await run_full_pipeline(
        user_input=request.message,
        mode="proxy-lite",
        output_text=request.output_text,
        db_session=db
    )
    # Always return 200, even if ok=False (for frontend convenience)
    return result
