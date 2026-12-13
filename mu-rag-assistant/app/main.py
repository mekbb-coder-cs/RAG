from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.auth.service import seed_default_admin
from app.core.config import settings
from app.core.db import init_db
from app.core.logging import get_logger, setup_logging
from app.core.rate_limit import rate_limit_middleware

setup_logging(settings.log_level)
logger = get_logger(__name__)

LOCAL_NETWORK_ORIGIN_REGEX = (
    r"^https?://(localhost|127\.0\.0\.1|"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3})(:\d+)?$"
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.validate_secrets()
    settings.ensure_dirs()
    init_db()
    seed_default_admin()
    logger.info("Application started", extra={"extra_data": {"offline_mode": settings.offline_mode}})
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="Secure Offline AI Document Assistant (RAG) for Mekelle University.",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=LOCAL_NETWORK_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
app.middleware("http")(rate_limit_middleware)


_API_CACHE_PREFIXES = ("/auth", "/documents", "/admin", "/chat", "/ask")


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
    )
    if request.url.path.startswith(_API_CACHE_PREFIXES):
        response.headers.setdefault("Cache-Control", "no-store")
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": f"HTTP_{exc.status_code}",
                "message": str(exc.detail),
                "details": None,
            }
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "Invalid request payload.",
                "details": exc.errors(),
            }
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.error("Unhandled server error", extra={"extra_data": {"error": str(exc)}})
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": "An unexpected error occurred.",
                "details": None,
            }
        },
    )


app.include_router(router)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_ui():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return {"status": "ok", "app": settings.app_name}
    return FileResponse(str(index_file))


@app.get("/manifest.webmanifest", include_in_schema=False)
def serve_manifest():
    manifest_file = STATIC_DIR / "manifest.webmanifest"
    if not manifest_file.exists():
        raise HTTPException(status_code=404, detail="Manifest not found.")
    return FileResponse(str(manifest_file), media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def serve_service_worker():
    sw_file = STATIC_DIR / "sw.js"
    if not sw_file.exists():
        raise HTTPException(status_code=404, detail="Service worker not found.")
    return FileResponse(
        str(sw_file),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )
