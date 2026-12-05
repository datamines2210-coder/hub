"""Independent Community FastAPI entry point; never imports Market app."""
import os
from pathlib import Path
from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from app.sports.database import init_db as sports_init
from app.travel.database import init_db as travel_init
from app.scorer.router import router as scorer_router
from app.sports.router import router as sports_router
from app.travel.router import router as travel_router

BASE = Path(__file__).resolve().parent.parent
app = FastAPI(title="Indian Family Community", version="1.0.0")
# Same-origin frontend: no permissive CORS middleware needed.
# DB initialization uses each service's existing paths; set env vars before startup.
sports_init()
travel_init()
app.include_router(sports_router)
app.include_router(travel_router)
app.include_router(scorer_router)

def _page(name):
    html = (BASE / "static" / name).read_text(encoding="utf-8")
    return HTMLResponse(html.replace("{{BRAND_NAME}}", os.getenv("COMMUNITY_BRAND_NAME", "Indian Family Community")))

@app.get("/", include_in_schema=False)
def home(): return _page("sports.html")

@app.get("/community", include_in_schema=False)
def community(): return _page("sports.html")

@app.get("/sports", include_in_schema=False)
def sports(): return RedirectResponse(url="/community", status_code=307)

@app.get("/travel", include_in_schema=False)
def travel(): return _page("travel.html")

@app.get("/scorer", include_in_schema=False)
def scorer(): return FileResponse(BASE / "static" / "scorer.html")

@app.get("/healthz", include_in_schema=False)
def healthz(): return {"status":"ok", "application":"community"}

@app.get("/static/{path:path}", include_in_schema=False)
def static_file(path: str):
    static_root=(BASE/"static").resolve()
    candidate=(static_root/path).resolve()
    if not candidate.is_relative_to(static_root) or not candidate.is_file():
        from fastapi import HTTPException
        raise HTTPException(404)
    return FileResponse(candidate)
