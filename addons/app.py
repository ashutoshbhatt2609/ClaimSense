"""ClaimSense with the add-ons switched on. The core app is built exactly as before; add-on routes are added on top.

    python -m uvicorn addons.app:app --port 8000

Adds
  /addons/pilot           pilot results page for HR admins
  /api/addons/pilot       its data (admins only)
  /addons/assets/...      the page's script and styles
  SIE search              when SIE_URL is set (see addons/sie.py), embeddings and reranking come from SIE
Run the core app (claimsense.main:app) instead and none of this exists.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from claimsense.api.deps import services, session_from_cookie
from claimsense.main import create_app

from . import pilot, sie

WEB = Path(__file__).resolve().parent / "web"


def build():
    sie.install()
    app = create_app()
    app.include_router(pilot.router)
    app.mount("/addons/assets", StaticFiles(directory=WEB), name="addon-assets")

    @app.get("/addons/pilot", include_in_schema=False)
    def pilot_page(request: Request):
        with services(request).db.session() as s:
            sess = session_from_cookie(request, s)
            role = sess.user.role if sess else None
        if role != "admin":
            return RedirectResponse("/login?next=/addons/pilot" if role is None else "/app", status_code=303)
        return FileResponse(WEB / "pilot.html", headers={"Cache-Control": "no-cache"})

    return app


app = build()
