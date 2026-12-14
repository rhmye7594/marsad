"""FastAPI application entry point."""
from __future__ import annotations

import logging
import logging.handlers
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .db import init_db, session_scope
from .deps import AuthRequired, Forbidden, render
from .routers import account, admin, api, auth, dashboard, news, notifications
from .scheduler import scheduler


def configure_logging() -> None:
    handler = logging.handlers.RotatingFileHandler(
        settings.logs_dir / "marsad.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root.handlers):
        root.addHandler(handler)
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(stream)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    logging.getLogger("marsad").info("starting %s", settings.base_url)
    import os as _os

    # On a serverless host the schema is created once by the operator (or by the
    # scheduled job), so skip the DDL work on every cold start.
    if _os.environ.get("SKIP_DB_INIT", "").lower() not in {"1", "true", "yes"}:
        init_db()
        from .seed import run_seed

        with session_scope() as session:
            run_seed(session)
    # On a serverless host (Vercel and friends) there is no long-lived process:
    # ingestion runs from the scheduled GitHub workflow instead.
    import os as _os

    if _os.environ.get("DISABLE_SCHEDULER", "").lower() not in {"1", "true", "yes"}:
        scheduler.start()
    try:
        yield
    finally:
        import os as _os

        if _os.environ.get("DISABLE_SCHEDULER", "").lower() not in {"1", "true", "yes"}:
            scheduler.stop()


app = FastAPI(title="منظومة الرصد البيئي والنهري", docs_url="/api/docs", redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(settings.base_dir / "app" / "static")), name="static")

app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(news.router)
app.include_router(notifications.router)
app.include_router(account.router)
app.include_router(admin.router)
app.include_router(api.router)


@app.exception_handler(AuthRequired)
async def auth_required_handler(request: Request, exc: AuthRequired):
    return RedirectResponse(f"/login?next={request.url.path}", status_code=303)


@app.exception_handler(Forbidden)
async def forbidden_handler(request: Request, exc: Forbidden):
    from .db import SessionLocal
    from .deps import get_current_user

    with SessionLocal() as db:
        user = get_current_user(request, db)
        return render(request, "errors/403.html", user, db, status_code=403)


# Web Push needs two files at the site root, not under /static: the service
# worker's scope is the folder it is served from, and browsers only read the
# manifest from the page's own origin root. Both are plain files on disk.
@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    response = FileResponse(
        settings.base_dir / "app" / "static" / "sw.js", media_type="application/javascript"
    )
    response.headers["Service-Worker-Allowed"] = "/"
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/manifest.webmanifest", include_in_schema=False)
async def web_manifest():
    return FileResponse(
        settings.base_dir / "app" / "static" / "manifest.webmanifest",
        media_type="application/manifest+json",
    )


@app.get("/healthz")
async def healthz():
    from sqlalchemy import text

    from .db import engine

    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}
