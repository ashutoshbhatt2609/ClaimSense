"""ASGI entry point.

    uvicorn claimsense.main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import logging
import secrets
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout

from . import __version__
from .api import bills, access, admin, auth, community, employee, google, leave, oidc, performance, projects, reviews, scim
from .api.deps import services, session_from_cookie
from .config import Settings, load_dotenv
from .observability import setup_sentry, setup_tracing
from .security import SECURITY_HEADERS
from .services import Services
from .tenants import TenantRegistry

log = logging.getLogger("claimsense")


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        load_dotenv()
        settings = Settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    setup_sentry(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Sync endpoints run in a thread pool (40 threads by default). Size it for concurrent chats, which spend
        # most of their time waiting on the model; the DB pool and LLM concurrency cap are sized to match.
        from anyio import to_thread

        to_thread.current_default_thread_limiter().total_tokens = settings.threadpool_size
        svc = Services(settings)
        svc.startup()
        app.state.services = svc
        app.state.tenants = TenantRegistry(svc) if settings.tenancy == "multi" else None
        log.info("ClaimSense %s ready (env=%s, llm=%s, embedder=%s, kb=%s)", __version__, settings.app_env,
                 settings.llm_provider, svc.embedder.name, svc.kb.current().version or "empty")
        yield
        if app.state.tenants is not None:
            app.state.tenants.shutdown()
        svc.shutdown()

    app = FastAPI(title="ClaimSense", version=__version__, lifespan=lifespan,
                  docs_url=None if settings.is_production else "/api/docs",
                  redoc_url=None, openapi_url=None if settings.is_production else "/api/openapi.json")

    @app.middleware("http")
    async def headers_and_logging(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        t0 = time.perf_counter()
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if settings.cookie_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.url.path.startswith(("/api/", "/scim/")):
            response.headers.setdefault("Cache-Control", "no-store")
        elif request.url.path.startswith("/assets/"):
            # Revalidate on every load (cheap 304s via ETag), so a new deploy is picked up immediately.
            response.headers.setdefault("Cache-Control", "no-cache")
        response.headers["X-Request-ID"] = rid
        svc = getattr(request.app.state, "services", None)
        if svc is not None:
            # Route templates ("/api/admin/kb/versions/{version_id}/activate"), never raw paths: bounded labels.
            route = getattr(request.scope.get("route"), "path", None) or "unmatched"
            took = time.perf_counter() - t0
            svc.metrics.http.inc(request.method, route, str(response.status_code))
            svc.metrics.http_seconds.observe(took, route)
        if request.url.path.startswith("/api/"):
            log.info("%s %s %s %.0fms rid=%s", request.method, request.url.path, response.status_code,
                     (time.perf_counter() - t0) * 1000, rid)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(x) for x in first.get("loc", [])[1:]) or "request"
        return JSONResponse({"detail": f"{where}: {first.get('msg', 'invalid value')}"}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/scim/"):          # the error shape directory services expect
            return JSONResponse({"schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"], "detail": exc.detail,
                                 "status": str(exc.status_code)}, status_code=exc.status_code,
                                headers=getattr(exc, "headers", None), media_type="application/scim+json")
        # People who follow a bad link get a page, not JSON; the API keeps its JSON errors.
        if exc.status_code == 404 and not request.url.path.startswith("/api/") and request.method in ("GET", "HEAD"):
            return FileResponse(settings.web_dir / "404.html", status_code=404, headers={"Cache-Control": "no-cache"})
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.exception_handler(PoolTimeout)
    @app.exception_handler(OperationalError)
    async def _busy(request: Request, exc: Exception):
        # Overload or a database blip is not a bug: say so, and tell clients when to retry.
        log.warning("Database unavailable or saturated on %s %s: %s", request.method, request.url.path,
                    type(exc).__name__)
        return JSONResponse({"detail": "The service is busy right now. Please try again in a few seconds."},
                            status_code=503, headers={"Retry-After": "5"})

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        if isinstance(exc, HTTPException):
            raise exc
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"detail": "Something went wrong on our side. Please try again."}, status_code=500)

    setup_tracing(app, settings)

    app.include_router(auth.router)
    app.include_router(google.router)
    app.include_router(oidc.router)
    app.include_router(scim.router)
    app.include_router(access.public)
    app.include_router(access.admin)
    app.include_router(bills.router)
    app.include_router(leave.router)
    app.include_router(performance.router)
    app.include_router(projects.router)
    app.include_router(employee.router)
    app.include_router(admin.router)
    app.include_router(reviews.router)
    app.include_router(community.router)

    web = settings.web_dir
    app.mount("/assets", StaticFiles(directory=web / "assets"), name="assets")

    def page(name: str) -> FileResponse:
        return FileResponse(web / name, headers={"Cache-Control": "no-cache"})

    def signed_in(request: Request):
        with services(request).db.session() as s:
            sess = session_from_cookie(request, s)
            return (sess.user.role, sess.user.must_change_password) if sess else (None, False)

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def root(request: Request):
        role, _ = signed_in(request)
        if not role:
            return page("landing.html")
        return RedirectResponse("/admin" if role == "admin" else "/app", status_code=303)

    @app.get("/welcome", include_in_schema=False, dependencies=[Depends(services)])
    def welcome_page():
        return page("landing.html")

    @app.get("/login", include_in_schema=False, dependencies=[Depends(services)])   # 404 for an unknown address
    def login_page():
        return page("login.html")

    @app.get("/request-access", include_in_schema=False, dependencies=[Depends(services)])
    def request_access_page():
        return page("request-access.html")

    @app.get("/activate", include_in_schema=False, dependencies=[Depends(services)])
    def activate_page():
        return page("activate.html")

    @app.get("/bills", include_in_schema=False)
    def bills_page():
        return RedirectResponse("/app#claims", status_code=303)        # the old address of the Claims page

    @app.get("/app", include_in_schema=False)
    def employee_page(request: Request):
        role, _ = signed_in(request)
        return page("app.html") if role else RedirectResponse("/login?next=/app", status_code=303)

    @app.get("/admin", include_in_schema=False)
    def admin_page(request: Request):
        role, _ = signed_in(request)
        if role is None:
            return RedirectResponse("/login?next=/admin", status_code=303)
        return page("admin.html") if role == "admin" else RedirectResponse("/app", status_code=303)

    @app.api_route("/health", methods=["GET", "HEAD"], include_in_schema=False)
    def health():
        """Liveness: the process is up."""
        return {"ok": True, "version": __version__}

    @app.api_route("/ready", methods=["GET", "HEAD"], include_in_schema=False)
    def ready(request: Request):
        """Readiness: the database answers and a knowledge base is loaded."""
        svc = request.app.state.services
        with svc.db.session() as s:
            s.execute(text("SELECT 1"))
        snap = svc.kb.current()
        return {"ok": True, "kb_version": snap.version, "clauses": len(snap.clauses)}

    @app.get("/metrics", include_in_schema=False)
    def metrics(request: Request):
        """Prometheus metrics. Needs `Authorization: Bearer <METRICS_TOKEN>`; off in production without a token."""
        token = settings.metrics_token
        if not token:
            if settings.is_production:
                raise HTTPException(404, "Not Found")
        else:
            sent = request.headers.get("authorization", "")
            if not secrets.compare_digest(sent.encode(), f"Bearer {token}".encode()):
                raise HTTPException(401, "Metrics need the METRICS_TOKEN bearer token",
                                    headers={"WWW-Authenticate": "Bearer"})
        return PlainTextResponse(request.app.state.services.metrics.render(),
                                 media_type="text/plain; version=0.0.4; charset=utf-8")

    return app


app = create_app()
