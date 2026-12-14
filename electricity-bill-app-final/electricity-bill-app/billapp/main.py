"""Local demo app. No automatic contract creation or public deployment."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import uuid

from fastapi import FastAPI, File, UploadFile, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, ConfigDict, UUID4
from typing import Literal

from .core import BillFields, MAX_BYTES, Problem, extract, validate_document

STATIC = Path(__file__).parent / "static"
def db_path():
    return Path(os.getenv("BILL_DB", "data/submissions.sqlite3"))

@contextmanager
def connect():
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    try:
        with conn:
            yield conn
    finally:
        conn.close()

def initialize():
    with connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS submissions(
            id TEXT PRIMARY KEY, created_at TEXT NOT NULL, full_name TEXT NOT NULL,
            address TEXT NOT NULL, postal_code TEXT NOT NULL, city TEXT NOT NULL,
            supply_number TEXT NOT NULL)""")

@asynccontextmanager
async def lifespan(app):
    initialize()
    yield

app = FastAPI(title="Bill Form", lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])
app.mount("/static", StaticFiles(directory=STATIC), name="static")
slots = asyncio.Semaphore(4)

@app.middleware("http")
async def security(request: Request, call_next):
    # Local-only demo. Browser-origin checks prevent cross-site actions on localhost.
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
        return JSONResponse({"error": "Μη επιτρεπτή προέλευση."}, 403)
    if request.method == "POST":
        try:
            if int(request.headers.get("content-length", "0")) > MAX_BYTES + 65536:
                return JSONResponse({"error": "Υπέρβαση μεγέθους αρχείου."}, 413)
        except ValueError:
            return JSONResponse({"error": "Μη έγκυρο αίτημα."}, 400)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' blob:; frame-src blob:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    return response

@app.exception_handler(Problem)
async def error_handler(request, exc):
    return JSONResponse({"error": str(exc), "metrics": exc.metrics}, status_code=exc.status)

@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")

@app.get("/api/health")
def health():
    return {"status": "ok", "api_key_configured": bool(os.getenv("OPENAI_API_KEY"))}

@app.post("/api/extract")
async def review(file: UploadFile = File(...)):
    try:
        data = await file.read(MAX_BYTES + 1)
        async with slots:
            doc = await asyncio.to_thread(validate_document, file.filename or "", data)
            return await asyncio.to_thread(extract, doc)
    finally:
        await file.close()

class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    submission_id: UUID4
    reviewed: Literal[True]
    fields: BillFields

@app.post("/api/submit")
def submit(body: Submission):
    identifier = str(body.submission_id)
    fields = body.fields.model_dump()
    vals = tuple(fields.values())
    with connect() as conn:
        # Idempotency: same ID and same values returns previous receipt.
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT full_name,address,postal_code,city,supply_number,created_at FROM submissions WHERE id=?",
            (identifier,)).fetchone()
        if existing:
            if tuple(existing[:5]) != vals:
                raise Problem("Η συγκεκριμένη υποβολή έχει ήδη αποθηκευτεί με άλλα στοιχεία.", 409)
            return {"id": identifier, "saved_at": existing[5], "duplicate": True}
        ts = datetime.now(timezone.utc).isoformat()
        conn.execute("INSERT INTO submissions VALUES(?,?,?,?,?,?,?)", (identifier, ts, *vals))
        return {"id": identifier, "saved_at": ts, "duplicate": False}
