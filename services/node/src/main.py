"""FastAPI application entry point."""

import asyncio
import logging
import time
from contextlib import asynccontextmanager

from adapters.node_telemetry import NodeTelemetryService
from adapters.traffic_tracker import TrafficTracker
from api.contract import API_VERSION
from api.depends import (
    get_container_runtime,
    get_node_telemetry_service,
    get_traffic_tracker,
    is_valid_api_secret,
    verify_api_secret,
)
from api.routers import outbound, reverse, stats, sub, user
from api.schemas.system import (
    NodeAvailability,
    NodeHealthResponse,
    NodeRuntimeStatus,
    NodeStatus,
    NodeStatusResponse,
)
from domain.errors import (
    ConfigRollbackError,
    InboundNotFoundError,
    OutboundInUseError,
    OutboundNotFoundError,
    OutboundUserNotFoundError,
    ReverseTunnelError,
    SingBoxReloadError,
    UserAlreadyExistsError,
    UserNotFoundError,
)
from domain.ports import IContainerRuntime
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.routing import Match
from utils.logging_config import configure_logging, get_logger
from utils.settings import settings

# Configure logging before creating the app
configure_logging()
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("VPN Node v2 starting up")

    # Verify startup requirements
    success, errors = settings.validate_startup_requirements()

    if not success:
        for error in errors:
            logger.warning("Startup check failed: %s", error)
    else:
        logger.info("Startup validation passed")

    logger.info("Application startup complete")

    tracker = get_traffic_tracker()
    try:
        await tracker.start()
    except Exception:
        logger.warning("Failed to start traffic tracker", exc_info=True)

    try:
        yield
    finally:
        try:
            await tracker.stop()
        except Exception:
            logger.warning("Failed to stop traffic tracker cleanly", exc_info=True)
        logger.info("VPN Node v2 shutting down")


# Create FastAPI application
app = FastAPI(
    title="VPN Node v2",
    description="Stateless REST API wrapper around sing-box VPN server for managing users across multiple protocols",
    version=API_VERSION,
    lifespan=lifespan,
    # Disable docs in production for security
    docs_url="/docs" if settings.DEV_MODE else None,
    redoc_url="/redoc" if settings.DEV_MODE else None,
    openapi_url="/openapi.json" if settings.DEV_MODE else None,
)


def _matches_declared_route(request: Request) -> bool:
    """Return whether the method and path match an application route."""
    for route in request.app.router.routes:
        match, _ = route.matches(request.scope)
        if match is Match.FULL:
            return True
    return False


@app.exception_handler(OutboundNotFoundError)
@app.exception_handler(OutboundUserNotFoundError)
@app.exception_handler(UserNotFoundError)
async def not_found(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(OutboundInUseError)
@app.exception_handler(UserAlreadyExistsError)
async def conflict(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    """Keep field errors without echoing credential-bearing inputs."""
    detail = [
        {key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()
    ]
    return JSONResponse({"detail": detail}, status_code=422)


@app.middleware("http")
async def hide_endpoints(request: Request, call_next):
    """Hide API discovery details from unauthenticated callers when enabled."""
    is_docs = settings.DEV_MODE and request.scope["path"] in (
        app.docs_url,
        app.redoc_url,
        app.openapi_url,
        app.swagger_ui_oauth2_redirect_url,
    )
    if (settings.HIDE_ENDPOINTS or is_docs) and (
        not is_valid_api_secret(request.headers.get("X-API-Secret"))
        or not _matches_declared_route(request)
    ):
        return Response(status_code=404)
    return await call_next(request)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Log the matched route without exposing private URLs or exception text."""
    start = time.perf_counter()
    error = None
    try:
        response = await call_next(request)
    except Exception as exc:  # noqa: BLE001 - Keep private data out of tracebacks.
        error = type(exc).__name__
        match exc:
            case InboundNotFoundError() | SingBoxReloadError() | ConfigRollbackError():
                detail = "Node configuration update failed"
            case ReverseTunnelError():
                detail = "Reverse transport update failed"
            case _:
                detail = "Internal server error"
        response = JSONResponse({"detail": detail}, status_code=500)

    route = request.scope.get("route")
    logger.log(
        logging.ERROR if response.status_code >= 500 else logging.INFO,
        "HTTP request",
        extra={
            "method": request.method,
            "path": route.path if route else None,
            "status_code": response.status_code,
            "process_time": f"{time.perf_counter() - start:.3f}s",
            "error": error,
        },
    )
    return response


# Register routers
app.include_router(user.router)
app.include_router(outbound.router)
app.include_router(reverse.router)
app.include_router(stats.router)

# Optional subscription endpoint (enabled via SUBSCRIPTION_ENABLED=true in .env)
app.include_router(sub.router)


@app.get("/health", tags=["health"], response_model=NodeHealthResponse)
async def health_check() -> NodeHealthResponse:
    """Return the cheap runtime health and API compatibility contract."""

    return NodeHealthResponse(status="ok", api_version=API_VERSION)


@app.get(
    "/status",
    tags=["health"],
    response_model=NodeStatusResponse,
    dependencies=[Depends(verify_api_secret)],
)
async def node_status(
    node_telemetry: NodeTelemetryService = Depends(get_node_telemetry_service),
    runtime: IContainerRuntime = Depends(get_container_runtime),
    tracker: TrafficTracker = Depends(get_traffic_tracker),
) -> NodeStatusResponse:
    telemetry, sing_box_running, statistics_available = await asyncio.gather(
        node_telemetry.get_status(),
        runtime.is_running(),
        tracker.is_available(),
    )
    configuration_available = telemetry.configuration_available
    healthy = configuration_available and sing_box_running and statistics_available
    return NodeStatusResponse(
        status=NodeStatus.OK if healthy else NodeStatus.DEGRADED,
        api_version=API_VERSION,
        uptime=telemetry.uptime,
        configuration=(
            NodeAvailability.AVAILABLE
            if configuration_available
            else NodeAvailability.UNAVAILABLE
        ),
        sing_box=(
            NodeRuntimeStatus.RUNNING if sing_box_running else NodeRuntimeStatus.STOPPED
        ),
        statistics=(
            NodeAvailability.AVAILABLE
            if statistics_available
            else NodeAvailability.UNAVAILABLE
        ),
        user_count=telemetry.user_count,
        protocols=telemetry.protocols,
    )
