import os, json, math, sqlite3
import asyncio, logging, random
from bisect import bisect_left
from contextlib import asynccontextmanager, suppress
from collections import deque, defaultdict
from hmac import compare_digest
from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
import feedparser
from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

APP_DIR = Path(__file__).parent
DB_PATH = os.getenv("DB_PATH", str(APP_DIR / "football_ai.db"))
FD_TOKEN = os.getenv("FOOTBALL_DATA_TOKEN", "")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
FD_BASE = "https://api.football-data.org/v4"
logger = logging.getLogger("uvicorn.error")
SETTLE_INTERVAL = 300
MODEL_VERSION = "4.0.0"
MIN_PROBABILITY = 0.60  # Prag de afișare, nu garanție de reușită.
MAX_PICKS = 3
HISTORY_DAYS = 150
HALF_LIFE_DAYS = 55
refresh_lock = asyncio.Lock()
# Numai coordonate verificate, introduse de administrator, după numele stadionului.
try:
    VENUE_COORDS = json.loads(os.getenv("VENUE_COORDS_JSON", "{}"))
    if not isinstance(VENUE_COORDS, dict):
        VENUE_COORDS = {}
except ValueError:
    VENUE_COORDS = {}

settle_lock = asyncio.Lock()
api_lock = asyncio.Lock()
api_calls = deque()
last_settlement = None

@asynccontextmanager
async def lifespan(app):
    init_db()
    task = asyncio.create_task(automatic_settlement()) if FD_TOKEN else None
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

app = FastAPI(title="Football Intelligence AI", version=MODEL_VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")

def db():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS predictions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id INTEGER NOT NULL,
            kickoff TEXT NOT NULL,
            home_team TEXT NOT NULL,
            away_team TEXT NOT NULL,
            competition TEXT,
            market TEXT NOT NULL,
            selection TEXT NOT NULL,
            probability REAL NOT NULL,
            confidence TEXT NOT NULL,
            rationale TEXT,
            source_updated TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            actual_result TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(match_id, market, selection)
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS refresh_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            refreshed_at TEXT NOT NULL,
            status TEXT NOT NULL,
            details TEXT
        )""")
        con.execute("CREATE INDEX IF NOT EXISTS idx_predictions_status_kickoff ON predictions(status,kickoff)")
        con.execute("""CREATE TABLE IF NOT EXISTS prediction_revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER NOT NULL,
            archived_at TEXT NOT NULL, snapshot TEXT NOT NULL)""")

async def reserve_api_call():
    # Free football-data plan: at most 10 requests/minute per process.
