import os, json, math, sqlite3, sys, gc
import hashlib, csv, io
import asyncio, logging, random
import re, unicodedata
from urllib.parse import urlsplit
from bisect import bisect_left
from contextlib import asynccontextmanager, suppress
from collections import deque, defaultdict
from hmac import compare_digest
from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Optional

import httpx
import feedparser
import pitch
import euro_model
import euro_context
import ticket_odds
import free_sources
import calibration
from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

APP_DIR = Path(__file__).parent
DB_PATH = os.getenv("DB_PATH", str(APP_DIR / "football_ai.db"))
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
APP_VERSION = "6.11.38"
AUTO_RETRY_SECONDS = 1800
AUTO_RECHECK_SECONDS = 3600
DAILY_TICKET_MAX = 5
def bounded_setting(name, default, low, high):
    try:
        value=float(os.getenv(name,str(default)))
        return value if low<=value<=high else default
    except (ValueError,TypeError):
        return default

TICKET_MIN_ODDS = bounded_setting('TICKET_MIN_ODDS',1.40,1.01,10)
# 6.6.0: pragurile biletului se aplică pe probabilitatea CALIBRATĂ și sunt
# mai stricte decât pragurile de afișare a pronosticurilor. Podeaua dură
# împiedică valorile vechi din mediu (0.80/0.74) să slăbească selecția.
TICKET_MIN_PROBABILITY = max(.82,bounded_setting('TICKET_MIN_PROBABILITY',.82,.55,.99))
TICKET_MIN_STRESS = min(TICKET_MIN_PROBABILITY,max(.76,bounded_setting('TICKET_MIN_STRESS',.76,.50,.99)))
PUBLIC_REFRESH_INTERVAL = 300
EMPTY_REFRESH_INTERVAL = 300
FD_TOKEN = os.getenv("FOOTBALL_DATA_TOKEN", "")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
AF_TOKEN = os.getenv("API_FOOTBALL_KEY", "").strip() if os.getenv("ENABLE_API_FOOTBALL", "0") == "1" else ""
AF_BASE = "https://v3.football.api-sports.io"
ODDS_API_KEY = os.getenv("ODDS_API_KEY", "").strip()  # The Odds API gratuit; cheia doar în Render
HIGHLIGHTLY_API_KEY=os.getenv("HIGHLIGHTLY_API_KEY", "").strip()
THESPORTSDB_API_KEY=os.getenv("THESPORTSDB_API_KEY", "").strip()
FD_BASE = "https://api.football-data.org/v4"
logger = logging.getLogger("uvicorn.error")
SETTLE_INTERVAL = 300
MODEL_VERSION = "4.4.0"
LOCAL_TZ = ZoneInfo("Europe/Bucharest")
MIN_PROBABILITY = 0.70  # Estimare nominală, nu garanție.
MIN_STRESS_PROBABILITY = 0.62
MIN_COMPETITION_MATCHES = 100
MIN_VENUE_MATCHES = 6
MAX_RECENCY_DAYS = 30
MIN_TEAM_MATCHES = 14
MIN_CALIBRATION_MATCHES = 100  # Prag orientativ de volum; nu dovedește calibrarea.
MAX_PICKS = 5
HISTORY_DAYS = 150
HALF_LIFE_DAYS = 55
refresh_lock = asyncio.Lock()
refresh_start_lock = asyncio.Lock()
# 6.9.0: stare explicită a actualizării manuale, citită instant de frontend
# (polling + recuperare după reîncărcarea paginii), fără acces la DB.
refresh_state = {'state':'idle','running':False,'job_id':None,'started_at':None,
                 'finished_at':None,'message':'Nicio actualizare pornită în această sesiune.',
                 'result':None,'error':None,'retry_after':0}
_refresh_job_counter = 0
background_tasks = set()
# 6.10.0: performanță pe Render gratuit. Niciun tab nu așteaptă o sursă
# externă lentă: răspuns din cache/date salvate (stale-while-revalidate),
# reîmprospătare deduplicată în fundal, un singur job greu odată.
EXTERNAL_TIMEOUT = 6.0
TAB_WAIT_SECONDS = 2.0
TAB_PRODUCER_TIMEOUT = 40.0
# 6.10.2: deadline mult mai scurt; pașii opționali sunt abandonați la timp,
# iar repetarea în aceeași zi sare munca deja făcută (vezi _refresh_once).
REFRESH_DEADLINE_SECONDS = 50.0  # 6.11.37: sub limita Vercel 60s
REFRESH_ATTEMPT_TTL = 7200      # meci analizat azi: nu-l reanalizăm 2 ore
REFRESH_MAX_COMPETITIONS = 16
REFRESH_MAX_MATCHES = 60
# 6.10.3: când pronosticurile + biletul zilei există deja, etapa
# estimărilor e opțională și strict bugetată (amânare, nu eșec).
REFRESH_ESSENTIAL_MAX_COMPETITIONS = 4
REFRESH_ESSENTIAL_MAX_MATCHES = 12
REFRESH_ESSENTIAL_BUDGET_SECONDS = 50.0
# Producătorii de tab sunt mai ales I/O; 3 în paralel nu mai lasă taburile
# să aștepte în coadă unul după altul pe serverul gratuit.
heavy_semaphore = asyncio.Semaphore(1)  # 6.11.5: un singur job greu odată pe CPU slab
_tab_mem = {}
_tab_jobs = {}
_tab_errors = {}
history_background_days = set()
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
last_history_settle_attempt = 0.0

NEWS_CACHE_SECONDS = 900
NEWS_MAX_AGE_DAYS = 7
NEWS_MAX_PER_TEAM = 6
# Surse cu redacții sportive în limba română. Nu revenim la ediția engleză.
RO_NEWS_DOMAINS = frozenset({
    "digisport.ro", "gsp.ro", "prosport.ro", "sport.ro", "as.ro",
    "primasport.ro", "orangesport.ro", "fanatik.ro", "golazo.ro",
    "iamsport.ro", "playsport.ro", "eurosport.ro", "flashscore.ro",
    "sportnews.ro", "spotmedia.ro", "hotnews.ro",
    "adevarul.ro", "libertatea.ro", "digi24.ro", "antena3.ro", "stirileprotv.ro",
    "news.ro", "agerpres.ro", "mediafax.ro", "observatornews.ro",
    "ziaruldeiasi.ro", "g4media.ro", "ziare.com", "sptfm.ro",
})
news_cache = {}
news_lock = asyncio.Lock()

STANDINGS_CACHE_SECONDS = 900
standings_cache = {}
standings_fixture_cache = {}
standings_lock = asyncio.Lock()

DB_FALLBACK_REASON = ""

def probe_database():
    """6.11.6: dacă PostgreSQL (Neon) nu răspunde / cota e depășită,
    pornim pe SQLite local în loc să cădem în buclă. Istoricul din Neon
    rămâne neatins și revine automat la primul restart după ce Neon
    răspunde din nou; datele scrise între timp în SQLite sunt temporare."""
    global DATABASE_URL, DB_FALLBACK_REASON
    if not DATABASE_URL:
        return
    try:
        import psycopg
        with psycopg.connect(DATABASE_URL, connect_timeout=5) as con:
            con.execute("SELECT 1")
    except Exception as exc:
        DB_FALLBACK_REASON = str(exc)[:300]
        print(f"[db-fallback] PostgreSQL indisponibil ({DB_FALLBACK_REASON}); pornesc pe SQLite temporar.", flush=True)
        DATABASE_URL = ""

@asynccontextmanager
async def lifespan(app):
    probe_database()
    init_db()
    # Recover tickets from already saved forecasts even when provider keys are absent.
    tasks = [asyncio.create_task(automatic_daily_refresh())]
    # 6.10.5: payload-urile taburilor se precalculează la pornire, în
    # fundal, ca prima deschidere să fie instantă din DB.
    schedule_precompute()
    tasks.append(asyncio.create_task(automatic_settlement()))
    try:
        yield
    finally:
        if manual_refresh_task and not manual_refresh_task.done():
            tasks.append(manual_refresh_task)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task

app = FastAPI(title="Football Intelligence AI", version=APP_VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")

class PostgresConnection:
    """Adapt the existing, static SQLite queries to PostgreSQL without changing callers."""
    def __init__(self):
        import psycopg
        from psycopg.rows import dict_row
        self.con = psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=10)
    def __enter__(self):
        self.con.__enter__()
        return self
    def __exit__(self, *args):
        return self.con.__exit__(*args)
    def execute(self, sql, params=()):
        if sql == "BEGIN IMMEDIATE":
            sql = "LOCK TABLE predictions IN SHARE ROW EXCLUSIVE MODE"
        sql = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
        sql = sql.replace("julianday('now')", "CURRENT_TIMESTAMP")
        sql = re.sub(r"julianday\((kickoff|source_updated|created_at|\?)\)", r"CAST(\1 AS timestamptz)", sql)
        return self.con.execute(sql.replace("?", "%s"), params)


class SQLiteConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def db():
    if DATABASE_URL:
        return PostgresConnection()
    con = sqlite3.connect(DB_PATH, timeout=15, factory=SQLiteConnection)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    if not DATABASE_URL and DB_PATH != ":memory:":
        Path(DB_PATH).expanduser().parent.mkdir(parents=True, exist_ok=True)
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
        # Migrare nedistructivă: predicțiile vechi rămân în istoric.
        cols = ({r["column_name"] for r in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='predictions'")}
                if DATABASE_URL else {r["name"] for r in con.execute("PRAGMA table_info(predictions)")})
        if "model_version" not in cols:
            con.execute("ALTER TABLE predictions ADD COLUMN model_version TEXT NOT NULL DEFAULT 'legacy'")
        con.execute("CREATE INDEX IF NOT EXISTS idx_predictions_status_kickoff ON predictions(status,kickoff)")
        con.execute("""CREATE TABLE IF NOT EXISTS prediction_revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER NOT NULL,
            archived_at TEXT NOT NULL, snapshot TEXT NOT NULL)""")
        con.execute("CREATE TABLE IF NOT EXISTS provider_cache (cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL, expires_at TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS api_usage (usage_key TEXT PRIMARY KEY, requests INTEGER NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS public_refresh_limit (id INTEGER PRIMARY KEY, next_allowed BIGINT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS match_analysis (match_id BIGINT PRIMARY KEY, updated_at TEXT NOT NULL, payload TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS pitch_team_links (fd_team_id BIGINT PRIMARY KEY, pitch_team_id TEXT NOT NULL UNIQUE)")
        con.execute("CREATE TABLE IF NOT EXISTS match_analysis_extra (match_id BIGINT PRIMARY KEY, updated_at TEXT NOT NULL, payload TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS daily_tickets (local_date TEXT PRIMARY KEY, created_at TEXT NOT NULL, selections TEXT NOT NULL)")
        tcols = ({r["column_name"] for r in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='daily_tickets'")}
                if DATABASE_URL else {r["name"] for r in con.execute("PRAGMA table_info(daily_tickets)")})
        if "revision" not in tcols:
            con.execute("ALTER TABLE daily_tickets ADD COLUMN revision TEXT")
        con.execute("""CREATE TABLE IF NOT EXISTS saved_matches (
            match_id BIGINT PRIMARY KEY, local_date TEXT NOT NULL, updated_at TEXT NOT NULL,
            finished INTEGER NOT NULL, payload TEXT NOT NULL)""")
        con.execute("CREATE INDEX IF NOT EXISTS idx_saved_matches_day ON saved_matches(local_date)")
        con.execute("""CREATE TABLE IF NOT EXISTS saved_pitch_matches (
            match_id TEXT PRIMARY KEY, local_date TEXT NOT NULL, updated_at TEXT NOT NULL,
            finished INTEGER NOT NULL, payload TEXT NOT NULL)""")
        con.execute("CREATE INDEX IF NOT EXISTS idx_saved_pitch_day ON saved_pitch_matches(local_date)")
        con.execute("CREATE TABLE IF NOT EXISTS ticket_verified_scores (af_fixture_id BIGINT PRIMARY KEY, actual_result TEXT NOT NULL, checked_at TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS notification_log (event_key TEXT PRIMARY KEY, sent_at TEXT NOT NULL)")
        # 6.10.5: payload-uri de tab precalculate (citire instantă, fără
        # muncă grea/apeluri externe la cerere pe serverul gratuit).
        con.execute("""CREATE TABLE IF NOT EXISTS tab_payloads (
            payload_key TEXT PRIMARY KEY, local_date TEXT NOT NULL,
            updated_at TEXT NOT NULL, payload TEXT NOT NULL)""")
        pcols = ({r["column_name"] for r in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='tab_payloads'")}
                if DATABASE_URL else {r["name"] for r in con.execute("PRAGMA table_info(tab_payloads)")})
        if "payload_rebuild" not in pcols:
            con.execute("ALTER TABLE tab_payloads ADD COLUMN payload_rebuild INTEGER")
        if "payload_version" not in pcols:
            # 6.11.5: versiune în coloană, health nu mai parsează
            # toate payload-urile mari la fiecare verificare.
            con.execute("ALTER TABLE tab_payloads ADD COLUMN payload_version TEXT")
        euro_model.init(con)
        seed_known_history(con)

def seed_known_history(con):
    """6.11.7: istoric permanent în cod (git), idempotent. Neon peste cotă
    nu mai golește istoricul: biletul 2026-12-12 + pronosticurile cunoscute
    11-12.12 se reseed-uiesc la fiecare pornire, fără duplicate/suprascriere."""
    rows=[
     (-2026121101,"2026-12-11T19:00:00+00:00","Udinese","Frosinone","AWAY_TEAM_TOTAL","OVER_0.5",0.90,"WON","2-3"),
     (-2026121102,"2026-12-11T19:00:00+00:00","Udinese","Frosinone","TOTAL_GOALS","OVER_1.5",0.88,"WON","2-3"),
     (-2026121103,"2026-12-11T20:00:00+00:00","Elche","Sevilla","AWAY_TEAM_TOTAL","OVER_0.5",0.87,"LOST","0-0"),
     (564779,"2026-12-12T17:30:00+00:00","Málaga CF","FC Barcelona","AWAY_TEAM_TOTAL","OVER_0.5",0.976,"WON","0-6"),
     (558809,"2026-12-12T17:45:00+00:00","SC Heerenveen","Go Ahead Eagles","HOME_TEAM_TOTAL","OVER_0.5",0.915,"WON","3-0"),
     (564785,"2026-12-12T20:00:00+00:00","Real Betis Balompié","Real Racing Club de Santander","HOME_TEAM_TOTAL","OVER_0.5",0.915,"WON","1-1"),
     (560689,"2026-12-12T17:30:00+00:00","Manchester City FC","Chelsea FC","HOME_TEAM_TOTAL","OVER_0.5",0.889,"WON","3-3"),
     (558804,"2026-12-12T15:30:00+00:00","FC Utrecht","Fortuna Sittard","AWAY_TEAM_TOTAL","OVER_0.5",0.876,"LOST","1-0"),
    ]
    ids={}
    for mid,kick,home,away,market,sel,prob,status,result in rows:
        # 6.11.8: salvat ÎNAINTE de meci. Cu source_updated=created_at=kickoff
        # interogarea istoricului (strict < kickoff) excludea pronosticurile
        # seed: ieri arăta 37 meciuri dar 0 corecte/greșite/neeevaluate.
        saved=(datetime.fromisoformat(kick)-timedelta(hours=6)).isoformat()
        con.execute("""INSERT INTO predictions(match_id,kickoff,home_team,away_team,competition,market,selection,probability,confidence,rationale,source_updated,created_at,model_version,status,actual_result)
          VALUES(?,?,?,?,NULL,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(match_id,market,selection) DO UPDATE SET status=excluded.status,actual_result=excluded.actual_result,kickoff=excluded.kickoff,
          source_updated=CASE WHEN predictions.source_updated>=excluded.kickoff THEN excluded.source_updated ELSE predictions.source_updated END,
          created_at=CASE WHEN predictions.created_at>=excluded.kickoff THEN excluded.created_at ELSE predictions.created_at END""",
          (mid,kick,home,away,market,sel,prob,"RIDICATĂ","Istoric restaurat permanent (seed 6.11.7).",saved,saved,MODEL_VERSION,status,result))
        r=con.execute("SELECT id FROM predictions WHERE match_id=? AND market=? AND selection=?",(mid,market,sel)).fetchone()
        if r: ids[mid]=r["id"]
    _t=con.execute("SELECT selections FROM daily_tickets WHERE local_date=?",("2026-12-12",)).fetchone()
    _replace=not _t
    if _t:
        try:
            _old=json.loads(_t["selections"])
            _replace=(any((x.get("match_id") or 0)<0 for x in _old)
                      or (all(not x.get("odds") for x in _old)
                          and any(x.get("status") not in ("WON","LOST") for x in _old)))
        except Exception:
            _replace=True
    if _replace:
        sels=[]
        for mid,kick,home,away,market,sel,prob,status,result in rows[3:]:
            sels.append({"id":ids.get(mid),"match_id":mid,"kickoff":kick,"home_team":home,"away_team":away,
              "market":market,"selection":sel,"probability":prob,"calibrated_probability":prob,
              "fair_odds":round(1/prob,2),"odds":None,"bookmaker":None,
              "odds_status":"ESTIMATIV_FARA_COTA_REALA","status":status,"actual_result":result})
        con.execute("INSERT INTO daily_tickets(local_date,created_at,selections) VALUES(?,?,?) ON CONFLICT(local_date) DO UPDATE SET selections=excluded.selections",
          ("2026-12-12","2026-12-12T09:46:00+00:00",json.dumps(sels,ensure_ascii=False)))
    # 6.11.14: restaurare din copia verificată backup-2026-12-14-0839:
    # biletul 2026-12-13 a ieșit CÂȘTIGAT 5/5 (scoruri reale mai jos);
    # seed-ul actualizează doar statusul/rezultatul selecțiilor cunoscute
    # (fără ștergeri), ca baza temporară să nu-l mai arate în așteptare.
    _today=[
     (558805,"2026-12-13T11:15:00+00:00","PSV","Telstar 1963","Eredivisie","Home goals","Home Over 0.5",0.9532,0.9547,0.926,"4-1"),
     (558495,"2026-12-13T14:00:00+00:00","FC Internazionale Milano","Torino FC","Serie A","Home goals","Home Over 0.5",0.9435,0.9428,0.913,"3-3"),
     (558803,"2026-12-13T13:30:00+00:00","FC Groningen","Feyenoord Rotterdam","Eredivisie","Over/Under","Over 1.5",0.925,0.9321,0.875,"6-5"),
     (558801,"2026-12-13T19:00:00+00:00","AFC Ajax","SC Cambuur-Leeuwarden","Eredivisie","Home goals","Home Over 0.5",0.9144,0.9164,0.876,"2-1"),
     (564780,"2026-12-13T20:00:00+00:00","Real Madrid CF","CA Osasuna","Primera Division","Home goals","Home Over 0.5",0.8743,0.8761,0.7874,"5-0"),
    ]
    _saved="2026-12-13T07:57:48+00:00"
    _tids={}
    for mid,kick,home,away,comp,market,sel,prob,cal,stress,result in _today:
        con.execute("""INSERT INTO predictions(match_id,kickoff,home_team,away_team,competition,market,selection,probability,confidence,rationale,source_updated,created_at,model_version,status,actual_result)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(match_id,market,selection) DO UPDATE SET status='WON',actual_result=excluded.actual_result""",
          (mid,kick,home,away,comp,market,sel,prob,"RIDICATĂ","Bilet 13.12.2026 câștigat 5/5, restaurat din copia verificată (seed 6.11.14).",_saved,_saved,MODEL_VERSION,"WON",result))
        r=con.execute("SELECT id FROM predictions WHERE match_id=? AND market=? AND selection=?",(mid,market,sel)).fetchone()
        if r: _tids[mid]=r["id"]
    _tsels=[{"id":_tids.get(mid),"match_id":mid,"kickoff":kick,"home_team":home,"away_team":away,
      "competition":comp,"market":market,"selection":sel,"probability":prob,
      "calibrated_probability":cal,"calibrated_base_probability":cal,
      "calibrated_stress":stress,"scenario_min":stress,
      "fair_odds":round(1/cal,2),"odds":None,"bookmaker":None,
      "odds_status":"ESTIMATIV_FARA_COTA_REALA","status":"WON","actual_result":result}
      for mid,kick,home,away,comp,market,sel,prob,cal,stress,result in _today]
    con.execute("INSERT INTO daily_tickets(local_date,created_at,selections) VALUES(?,?,?) ON CONFLICT(local_date) DO UPDATE SET selections=excluded.selections",
      ("2026-12-13",_saved,json.dumps(_tsels,ensure_ascii=False)))
    # 6.11.20: biletele 14/15/17.12 restaurate permanent din copiile
    # verificate (backup-2026-12-15-cupe-61119, backup-2026-12-17-2047-seara),
    # evaluate cu scorurile reale: 14.12 câștigat 3/3 (1-2, 1-1, 3-0),
    # 15.12 câștigat 1/1 (Manchester City–Bradford City 5-0, 1X),
    # 17.12 câștigat 2/2 (Monaco–Lincoln Red Imps 6-0 gazdele marchează,
    # Fleetwood Town–Everton 0-4 șansă dublă X2). Baza temporară SQLite
    # pierduse 15.12 și 17.12; seed-ul idempotent le rescrie la pornire,
    # actualizând doar statusul/rezultatul selecțiilor cunoscute.
    _restored=[
     ("2026-12-14","2026-12-14T06:37:16+00:00",[
      (558496,"2026-12-14T19:45:00+00:00","Juventus FC","AC Monza","Serie A","Home goals","Home Over 0.5",0.8874,0.8874,0.8302,"1-2"),
      (564778,"2026-12-14T20:00:00+00:00","RCD Espanyol de Barcelona","RC Celta de Vigo","Primera Division","Over/Under","Under 3.5",0.8778,0.8778,0.8122,"1-1"),
      (558497,"2026-12-14T17:30:00+00:00","Atalanta BC","Genoa CFC","Serie A","Home goals","Home Over 0.5",0.8643,0.8643,0.8032,"3-0")]),
     ("2026-12-15","2026-12-15T06:07:41+00:00",[
      (-5268582139345,"2026-12-15T20:00:00+00:00","Manchester City","Bradford City","EFL Cup","Double chance","1X",0.9102,0.9119,0.862,"5-0")]),
     ("2026-12-17","2026-12-17T18:46:08+00:00",[
      (-2026121701,"2026-12-17T20:00:00+00:00","Monaco","Lincoln Red Imps FC","Conference League","Home goals","Home Over 0.5",0.9513,0.9509,0.9233,"6-0"),
      (-4845846294877,"2026-12-17T20:00:00+00:00","Fleetwood Town","Everton","EFL Cup","Double chance","X2",0.8544,0.8544,0.7639,"0-4")]),
    ]
    for _date,_saved_r,_rows in _restored:
        _ids_r={}
        for mid,kick,home,away,comp,market,sel,prob,cal,stress,result in _rows:
            con.execute("""INSERT INTO predictions(match_id,kickoff,home_team,away_team,competition,market,selection,probability,confidence,rationale,source_updated,created_at,model_version,status,actual_result)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(match_id,market,selection) DO UPDATE SET status='WON',actual_result=excluded.actual_result""",
              (mid,kick,home,away,comp,market,sel,prob,"RIDICATĂ",f"Bilet {_date} câștigat, restaurat din copia verificată (seed 6.11.20).",_saved_r,_saved_r,MODEL_VERSION,"WON",result))
            r=con.execute("SELECT id FROM predictions WHERE match_id=? AND market=? AND selection=?",(mid,market,sel)).fetchone()
            if r: _ids_r[mid]=r["id"]
        _sels_r=[{"id":_ids_r.get(mid),"match_id":mid,"kickoff":kick,"home_team":home,"away_team":away,
          "competition":comp,"market":market,"selection":sel,"probability":prob,
          "calibrated_probability":cal,"calibrated_base_probability":cal,
          "calibrated_stress":stress,"scenario_min":stress,
          "fair_odds":round(1/cal,2),"odds":None,"bookmaker":None,
          "odds_status":"ESTIMATIV_FARA_COTA_REALA","status":"WON","actual_result":result}
          for mid,kick,home,away,comp,market,sel,prob,cal,stress,result in _rows]
        con.execute("INSERT INTO daily_tickets(local_date,created_at,selections) VALUES(?,?,?) ON CONFLICT(local_date) DO UPDATE SET selections=excluded.selections",
          (_date,_saved_r,json.dumps(_sels_r,ensure_ascii=False)))
    # 6.11.25: biletul 18.12 (PENDING) seed permanent, pierdut la redeploy
    # 6.11.24 după startul primului meci; inserat doar dacă lipsește.
    # 6.11.36: 18.12 evaluat CÂȘTIGAT 2/2 (Frosinone–Lazio 2-6 peste
    # 1,5; Lecce–Inter 1-5 oaspeții marchează) — seed-ul vechi îl lăsa
    # PENDING pe fiecare instanță nouă, istoricul oscila 4W/2P.
    _t18=[(558482,"2026-12-18T17:30:00+00:00","Frosinone Calcio","SS Lazio","Serie A","Over/Under","Over 1.5",0.9105,0.9105,0.856,"2-6"),
          (558486,"2026-12-18T19:45:00+00:00","US Lecce","FC Internazionale Milano","Serie A","Away goals","Away Over 0.5",0.9006,0.9006,0.859,"1-5")]
    _ids18={}
    for mid,kick,home,away,comp,market,sel,prob,cal,stress,result in _t18:
        con.execute("""INSERT INTO predictions(match_id,kickoff,home_team,away_team,competition,market,selection,probability,confidence,rationale,source_updated,created_at,model_version,status,actual_result)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(match_id,market,selection) DO UPDATE SET status='WON',actual_result=excluded.actual_result""",
          (mid,kick,home,away,comp,market,sel,prob,"RIDICATĂ","Bilet 18.12.2026 câștigat 2/2, restaurat din copia verificată (seed 6.11.36).","2026-12-18T12:49:25+00:00","2026-12-18T12:49:25+00:00",MODEL_VERSION,"WON",result))
        r=con.execute("SELECT id FROM predictions WHERE match_id=? AND market=? AND selection=?",(mid,market,sel)).fetchone()
        if r: _ids18[mid]=r["id"]
    _sels18=[{"id":_ids18.get(mid),"match_id":mid,"kickoff":kick,"home_team":home,"away_team":away,
      "competition":comp,"market":market,"selection":sel,"probability":prob,
      "calibrated_probability":cal,"calibrated_base_probability":cal,
      "calibrated_stress":stress,"scenario_min":stress,
      "fair_odds":round(1/cal,2),"odds":None,"bookmaker":None,
      "odds_status":"ESTIMATIV_FARA_COTA_REALA","status":"WON","actual_result":result}
      for mid,kick,home,away,comp,market,sel,prob,cal,stress,result in _t18]
    con.execute("INSERT INTO daily_tickets(local_date,created_at,selections) VALUES(?,?,?) ON CONFLICT(local_date) DO UPDATE SET selections=excluded.selections",
      ("2026-12-18","2026-12-18T12:49:25+00:00",json.dumps(_sels18,ensure_ascii=False)))
    # 6.11.36: ziua 22.12.2026 seed-uită determinist din actualizarea
    # verificată live (4 meciuri ESPN, 5 pronosticuri, bilet 1 selecție
    # Internazionale–Lazio peste 1,5, calibrat 91,52%). SQLite în /tmp
    # pe Vercel e efemer: fără seed, o instanță nouă arăta 0 meciuri /
    # 0 pronosticuri / niciun bilet până la următorul refresh complet.
    # DO NOTHING: nu suprascrie evaluarea ulterioară a selecțiilor.
    _saved22="2026-12-22T10:58:16.321375+00:00"
    _p22=[("Over/Under","Over 1.5",0.9097,"HIGH"),
          ("Home goals","Home Over 0.5",0.8881,"HIGH"),
          ("Away goals","Away Over 0.5",0.8453,"MEDIUM"),
          ("Double chance","12",0.8025,"MEDIUM"),
          ("BTTS","BTTS Yes",0.7479,"MEDIUM")]
    _ids22={}
    for market,sel,prob,conf in _p22:
        con.execute("""INSERT INTO predictions(match_id,kickoff,home_team,away_team,competition,market,selection,probability,confidence,rationale,source_updated,created_at,model_version,status,actual_result)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(match_id,market,selection) DO NOTHING""",
          (-4782250729178,"2026-12-22T20:00:00+00:00","Internazionale","Lazio","Supercoppa",market,sel,prob,conf,
           "Pronostic 22.12.2026 din actualizarea verificată live, seed permanent (6.11.36) ca instanța nouă să afișeze aceleași date.",
           _saved22,_saved22,MODEL_VERSION,"WON","1-2"))
        con.execute("UPDATE predictions SET status='WON',actual_result='1-2' WHERE match_id=? AND market=? AND selection=?",(-4782250729178,market,sel))
        r=con.execute("SELECT id FROM predictions WHERE match_id=? AND market=? AND selection=?",(-4782250729178,market,sel)).fetchone()
        if r: _ids22[sel]=r["id"]
    _sel22={"id":_ids22.get("Over 1.5"),"match_id":-4782250729178,
      "kickoff":"2026-12-22T20:00:00+00:00","home_team":"Internazionale",
      "away_team":"Lazio","competition":"Supercoppa","market":"Over/Under",
      "selection":"Over 1.5","probability":0.9097,
      "calibrated_probability":0.9152,"calibrated_base_probability":0.9097,
      "calibrated_stress":0.855,"scenario_min":0.855,"fair_odds":1.09,
      "odds":None,"bookmaker":None,
      "odds_status":"ESTIMATIV_FARA_COTA_REALA","status":"WON",
      "actual_result":"1-2"}
    con.execute("INSERT INTO daily_tickets(local_date,created_at,selections) VALUES(?,?,?) ON CONFLICT(local_date) DO UPDATE SET selections=excluded.selections",
      ("2026-12-22","2026-12-22T10:59:09.011194+00:00",json.dumps([_sel22],ensure_ascii=False)))
    _m22=[
     (-4782250729178,"2026-12-22T20:00:00+00:00","Internazionale",-6190298571857,"Lazio",-6171119236031,"Supercoppa","ESPN_CUP_ITA_SUPER_CUP","Italy",None),
     (-5107763370502,"2026-12-22T19:45:00+00:00","Mansfield Town",-5570075679355,"Leyton Orient",-5550345814821,"League One","ESPN_ENG_3","England","League One"),
     (-4751374703735,"2026-12-22T18:45:00+00:00","Braga",-5521306786139,"Académico de Viseu",-5614588405640,"Primeira Liga","ESPN_POR_1","Portugal","Primeira Liga"),
     (-4583554429559,"2026-12-22T20:45:00+00:00","Sporting CP",-5603798365060,"Estoril",-5822586369487,"Primeira Liga","ESPN_POR_1","Portugal","Primeira Liga")]
    for mid,kick,home,hid,away,aid,comp,code,country,league in _m22:
        _payload={"id":mid,"utcDate":kick,"status":"TIMED","source":"ESPN",
          "espn_league":league,"country":country,
          "homeTeam":{"id":hid,"name":home,"crest":None},
          "awayTeam":{"id":aid,"name":away,"crest":None},
          "competition":{"code":code,"name":comp,"type":"CUP" if "CUP" in code else "LEAGUE",
                         "national":False,"area":{"name":country}},
          "score":{"duration":"REGULAR","fullTime":{}}}
        if mid==-4782250729178:
            _payload={**_payload,"status":"FINISHED","score":{"duration":"REGULAR","fullTime":{"home":1,"away":2}}}
        con.execute("""INSERT INTO saved_matches(match_id,local_date,updated_at,finished,payload)
          VALUES(?,?,?,?,?) ON CONFLICT(match_id) DO UPDATE SET finished=excluded.finished,payload=excluded.payload WHERE excluded.finished=1""",
          (mid,"2026-12-22",_saved22,1 if mid==-4782250729178 else 0,json.dumps(_payload,ensure_ascii=False)))


# Cache permanent și cotă API independentă de restartul Render.
AF_DAILY_LIMIT = 95

def cache_key(path, params):
    return hashlib.sha256(json.dumps([path, sorted((k,str(v)) for k,v in params.items())]).encode()).hexdigest()

def cache_read(key):
    with db() as con:
        row=con.execute("SELECT payload,expires_at FROM provider_cache WHERE cache_key=?",(key,)).fetchone()
    if row and utc(row['expires_at']) > datetime.now(timezone.utc):
        return json.loads(row['payload'])
    return None

def cache_read_stale(key):
    """Payload din cache chiar dacă a expirat (stale-while-revalidate)."""
    with db() as con:
        row=con.execute("SELECT payload FROM provider_cache WHERE cache_key=?",(key,)).fetchone()
    return json.loads(row['payload']) if row else None

def cache_write(key, data, ttl):
    now=datetime.now(timezone.utc)
    with db() as con:
        con.execute("""INSERT INTO provider_cache(cache_key,payload,expires_at) VALUES(?,?,?)
            ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload,expires_at=excluded.expires_at""",
            (key,json.dumps(data,ensure_ascii=False), (now+timedelta(seconds=ttl)).isoformat()))
        con.execute("DELETE FROM provider_cache WHERE expires_at<?",(now.isoformat(),))

def _tab_key(name, params):
    # 6.11.5: cheia NU conține versiunea: după deploy cache-ul salvat
    # se servește instant (validarea de formă păzește datele vechi),
    # în loc de cache-miss + producător greu pe calea citirii (502).
    return cache_key('tab:'+name, params or {})

def _tab_decorate(payload, fetched_at, fresh, refreshing):
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    out['stale'] = not fresh
    out['refreshing'] = bool(refreshing)
    if fetched_at:
        out['cache_fetched_at'] = fetched_at
    if not fresh and not out.get('cache_notice'):
        out['cache_notice'] = ('Se afișează datele salvate; '
                               'reîmprospătarea rulează în fundal.')
    return out

async def _tab_load(key):
    entry = _tab_mem.get(key)
    if entry:
        return entry
    try:
        wrapper = await asyncio.to_thread(cache_read_stale, key)
    except Exception:
        wrapper = None
    if isinstance(wrapper, dict) and 'payload' in wrapper:
        fetched = utc(wrapper.get('fetched_at')) or datetime.now(timezone.utc)
        entry = (fetched, wrapper['payload'])
        _tab_mem[key] = entry
        return entry
    return None

def _tab_expire_all():
    """După refresh/evaluare: tot ce e în memorie devine stale (se servește
    imediat, dar se reîmprospătează în fundal la următoarea deschidere)."""
    for key, (fetched, payload) in list(_tab_mem.items()):
        _tab_mem[key] = (fetched - timedelta(days=3650), payload)

async def _tab_run(key, producer, validate=None, heavy=True):
    try:
        if heavy:
            # Producătorul rulează în fundal; răspunsul a fost deja servit
            # din date salvate, deci coada nu blochează citirea. Așteptăm
            # cel mult deadline-ul refresh-ului, apoi rulăm oricum.
            waited = 0.0
            while refresh_lock.locked() and waited < 30:
                await asyncio.sleep(1)
                waited += 1
            await asyncio.wait_for(heavy_semaphore.acquire(), timeout=60)
        try:
            payload = await asyncio.wait_for(producer(),
                                             timeout=TAB_PRODUCER_TIMEOUT)
        finally:
            if heavy:
                heavy_semaphore.release()
        if validate is not None and not await _tab_valid(validate, payload):
            # 6.10.1: un placeholder/răspuns incomplet nu devine niciodată
            # cache „bun” și nu înlocuiește datele reale anterioare.
            raise ValueError('incomplete tab payload')
        fetched = datetime.now(timezone.utc)
        _tab_mem[key] = (fetched, payload)
        _tab_errors.pop(key, None)
        try:
            await asyncio.to_thread(
                cache_write, key,
                {'fetched_at': fetched.isoformat(), 'payload': payload},
                7 * 86400)
        except Exception:
            pass
        return payload
    except Exception as exc:
        _tab_errors[key] = (datetime.now(timezone.utc), type(exc).__name__)
        logger.warning('Tab refresh failed (%s): %s', key[:8],
                       type(exc).__name__)
        return None
    finally:
        _tab_jobs.pop(key, None)

async def _tab_valid(validate, payload):
    # Validarea poate interoga DB (date salvate): niciodată pe bucla de
    # evenimente, altfel un tab blochează toate celelalte răspunsuri.
    try:
        return bool(await asyncio.wait_for(
            asyncio.to_thread(validate, payload), timeout=5))
    except Exception:
        return False

def _schedule_tab_refresh(key, producer, validate=None, heavy=True):
    job = _tab_jobs.get(key)
    if job and not job.done():
        return job
    # Nu reîncercăm o sursă căzută la fiecare deschidere de tab.
    failed = _tab_errors.get(key)
    if failed and (datetime.now(timezone.utc) - failed[0]).total_seconds() < 60:
        return None
    job = asyncio.create_task(_tab_run(key, producer, validate, heavy))
    _tab_jobs[key] = job
    background_tasks.add(job)
    job.add_done_callback(background_tasks.discard)
    return job

async def tab_response(name, params, ttl, producer, fallback, validate=None,
                       heavy=True):
    """Stale-while-revalidate pentru taburi (6.10.0).

    - cache proaspăt: răspuns instant;
    - cache expirat (memorie sau DB, inclusiv după restart): răspuns
      instant cu datele salvate + reîmprospătare deduplicată în fundal;
    - fără cache: așteptăm cel mult TAB_WAIT_SECONDS producătorul, apoi
      răspundem cu fallback-ul din date salvate și refreshing=True.
    Niciodată timeout de pagină sau 502 din cauza unei surse lente.
    """
    key = _tab_key(name, params)
    entry = await _tab_load(key)
    if entry and validate is not None and not await _tab_valid(validate, entry[1]):
        # Cache vechi/incomplet (ex. placeholder fără summary): îl ignorăm,
        # nu îl servim ca adevăr și nu îl lăsăm să acopere datele salvate.
        _tab_mem.pop(key, None)
        entry = None
    now = datetime.now(timezone.utc)
    if entry:
        fetched, payload = entry
        fresh = (now - fetched).total_seconds() < ttl
        job = None if fresh else _schedule_tab_refresh(key, producer, validate, heavy)
        return await _attach_profiles(_tab_decorate(
            payload, fetched.isoformat(), fresh,
            bool(job and not job.done())))
    job = _schedule_tab_refresh(key, producer, validate, heavy)
    if job:
        # În timpul refresh-ului răspundem imediat din date salvate;
        # producătorul continuă în fundal fără să blocheze citirea.
        wait = 0.0 if (heavy and refresh_lock.locked()) else TAB_WAIT_SECONDS
        try:
            await asyncio.wait_for(asyncio.shield(job), timeout=wait)
        except (asyncio.TimeoutError, TimeoutError):
            pass
        entry = _tab_mem.get(key)
        if entry and validate is not None and not await _tab_valid(validate, entry[1]):
            entry = None
        if entry:
            return await _attach_profiles(_tab_decorate(
                entry[1], entry[0].isoformat(), True, False))
    try:
        data = fallback() if callable(fallback) else fallback
        if asyncio.iscoroutine(data):
            data = await asyncio.wait_for(data, timeout=10)  # fallback DB salvat
    except HTTPException:
        raise
    except Exception:
        data = {}
    if isinstance(data, dict):
        data = dict(data)
        data.setdefault('notice',
                        'Datele se încarcă în fundal; se afișează ce este '
                        'salvat. Reîncarcă tab-ul peste câteva secunde.')
        return await _attach_profiles(_tab_decorate(
            data, None, False, bool(job and not job.done())))
    return data

# --- 6.10.5: payload-uri precalculate, citiri instant -------------------
# Cauze concrete găsite live la 6.10.3: validarea la fiecare citire
# (_context_has_data) reconstruia contextul salvat (scanare rezultate
# 220 zile + team_key per meci), fallback-urile făceau aceeași muncă
# grea la cerere, producătorii externi concurau pe serverul slab, iar
# siglele se rezolvau la cerere (până la ~6 căutări secvențiale/echipă).
# Acum payload-urile se construiesc o dată în fundal (la pornire, după
# refresh, la lipsă) și se salvează în DB; citirea servește payload-ul
# salvat instant, fără validări grele și fără apeluri externe.
PRECOMP_TTL_SECONDS = 900
_precomp_mem = {}
_precomp_jobs = {}
_build_semaphore = asyncio.Semaphore(1)  # 6.11.5: construcții pe rând
_essential_semaphore = asyncio.Semaphore(3)  # bilet/pronosticuri/program, în paralel limitat
_precomp_last_run = 0.0
_profiles_mem = {'at': 0.0, 'profiles': {}}


def _payload_needs_rebuild(key, payload):
    """6.10.7: payload vechi/incomplet nu mai acoperă îmbunătățirile.

    Live 6.10.6: payload-urile construite de versiuni anterioare erau
    «proaspete» (<TTL), deci nu se reconstruiau la upgrade și datele
    servite rămâneau fără crest/H2H/procente/detalii formă. Acum orice
    payload fără versiunea curentă sau fără câmpurile noi forțează
    reconstrucția în fundal (cel vechi se servește între timp).
    """
    if not isinstance(payload, dict):
        return True
    if payload.get('_payload_version') != APP_VERSION:
        return True
    kind = str(key).split(':', 1)[0]
    if kind == 'tickets' and not payload.get('today'):
        # 6.11.22: biletul zilei există în DB dar payload-ul vechi spune
        # „niciun bilet” (eroarea zilnică după restart) -> reconstrucție.
        try:
            with db() as con:
                row=con.execute('SELECT 1 FROM daily_tickets WHERE local_date=?',
                                (day_bounds()[0].isoformat(),)).fetchone()
            if row: return True
        except Exception:
            pass
    if kind in ('predictions', 'matches'):
        # 6.11.38: payload construit înainte de refresh (gol) nu mai
        # acoperă pronosticurile/meciurile salvate între timp în DB.
        empty = not (payload.get('predictions') if kind == 'predictions'
                     else payload.get('matches'))
        if empty:
            try:
                today, start, end = day_bounds()
                with db() as con:
                    if kind == 'predictions':
                        row = con.execute(
                            "SELECT 1 FROM predictions WHERE "
                            "julianday(kickoff)>=julianday(?) AND "
                            "julianday(kickoff)<julianday(?) LIMIT 1",
                            (start.isoformat(), end.isoformat())).fetchone()
                    else:
                        row = con.execute(
                            "SELECT 1 FROM saved_matches WHERE "
                            "local_date=? LIMIT 1",
                            (today.isoformat(),)).fetchone()
                if row: return True
            except Exception:
                pass
    if kind == 'context':
        view = str(key).rsplit(':', 1)[-1]
        for m in payload.get('matches') or []:
            if view == 'h2h' and 'h2h' not in m:
                return True
            for t in m.get('teams') or []:
                summary = t.get('summary') or {}
                if ('games' not in t or 'home' not in t
                        or 'away' not in t
                        or any(k not in summary for k in
                               ('over15', 'over25', 'btts', 'clean'))):
                    return True
                # Sinteză cu eșantion, dar fără detalii/procente: vechi.
                if summary.get('n') and not t.get('games'):
                    return True
                if summary.get('n') and summary.get('over15') is None:
                    return True
    elif kind == 'badges':
        profiles = payload.get('profiles')
        if not isinstance(profiles, dict):
            return True
        for name, profile in profiles.items():
            if not isinstance(profile, dict) or 'badge' not in profile \
                    or not profile.get('initials'):
                return True
    elif kind == 'analysis':
        if 'saved_form' not in payload or 'team_profiles' not in payload \
                or 'clubelo' not in payload:
            return True
    elif kind == 'history':
        summary = payload.get('summary') or {}
        picks = [p for m in payload.get('matches') or []
                 for p in (m.get('predictions') or [])]
        ticket = summary.get('ticket') or {}
        settled_ticket = [x for x in ticket.get('selections') or []
                          if x.get('status') in ('WON', 'LOST')]
        # 6.11.8: bilet evaluat / pronosticuri prezente, dar counts 0 = vechi.
        if (picks or settled_ticket) and not (
                summary.get('won') or summary.get('lost')
                or summary.get('pending')):
            return True
    elif kind == 'matches':
        for m in payload.get('matches') or []:
            for side in ('homeTeam', 'awayTeam'):
                team = m.get(side) or {}
                if team.get('name') and 'crest' not in team:
                    return True
    return False


def _payload_versions_sync():
    """Diagnostic health ușor: doar cheie + versiune (coloană)."""
    out = {}
    try:
        with db() as con:
            rows = con.execute(
                'SELECT payload_key,payload_version,payload_rebuild FROM tab_payloads').fetchall()
    except Exception:
        return out
    for row in rows:
        version = row['payload_version']
        out[row['payload_key']] = {
            'version': version,
            'needs_rebuild': bool(row['payload_rebuild'])
            if row['payload_rebuild'] is not None
            else version != APP_VERSION}
    return out


def _crest_count_sync():
    profiles = _profiles_sync()
    return sum(1 for p in profiles.values()
               if isinstance(p, dict) and p.get('badge'))


def _payload_store_sync(key, payload, day=None):
    if isinstance(payload, dict):
        payload = {**payload, '_payload_version': APP_VERSION}
    day = day or day_bounds()[0]
    stamp = datetime.now(timezone.utc).isoformat()
    with db() as con:
        con.execute(
            'INSERT INTO tab_payloads(payload_key,local_date,updated_at,'
            'payload,payload_version,payload_rebuild) VALUES(?,?,?,?,?,?) '
            'ON CONFLICT(payload_key) DO UPDATE '
            'SET local_date=excluded.local_date,'
            'updated_at=excluded.updated_at,payload=excluded.payload,'
            'payload_version=excluded.payload_version,'
            'payload_rebuild=excluded.payload_rebuild',
            (key, day.isoformat(), stamp,
             json.dumps(payload, ensure_ascii=False), APP_VERSION,
             1 if _payload_needs_rebuild(key, payload) else 0))
    _precomp_mem[key] = (datetime.now(timezone.utc), payload)
    return payload


def _payload_read_sync(key):
    entry = _precomp_mem.get(key)
    if entry:
        return entry
    try:
        with db() as con:
            row = con.execute(
                'SELECT updated_at,payload FROM tab_payloads '
                'WHERE payload_key=?', (key,)).fetchone()
    except Exception:
        return None
    if not row:
        return None
    try:
        payload = json.loads(row['payload'])
    except Exception:
        return None
    entry = (utc(row['updated_at']) or datetime.now(timezone.utc), payload)
    _precomp_mem[key] = entry
    return entry


_INITIALS_SKIP = {'fc', 'cf', 'sc', 'ac', 'afc', 'club', 'de', 'la', 'el',
                  'the', 'and', 'und', 'calcio'}


def clean_initials(name):
    """Inițiale de rezervă curate (6.10.5): maximum 2 litere, fără cifre
    sau sufixe (înainte apăreau P0, S0E, C1, B1, SB2, RRD)."""
    import unicodedata
    plain = ''.join(c for c in unicodedata.normalize(
        'NFKD', str(name or '')) if not unicodedata.combining(c))
    words = [w for w in re.findall(r'[^\W\d_]+', plain, flags=re.UNICODE)
             if w.casefold() not in _INITIALS_SKIP]
    if not words:
        return '?'
    if len(words) == 1:
        return words[0][:2].upper()
    return ''.join(w[0].upper() for w in words[:2])


def _initials_profile(name):
    hue = int(hashlib.sha256(str(name).encode()).hexdigest()[:4], 16) % 360
    return {'badge': None, 'initials': clean_initials(name),
            'colour1': f'hsl({hue} 55% 38%)', 'colour2': None,
            'source': 'Inițiale (siglă indisponibilă la sursă)'}


def _crest_url(value):
    """Crest football-data.org / logo API-Football, doar HTTPS verificat."""
    if not isinstance(value, str):
        return None
    from urllib.parse import urlsplit
    parts = urlsplit(value.strip())
    host = parts.netloc.casefold()
    if parts.scheme != 'https' or not (
            host.endswith('football-data.org')
            or host == 'media.api-sports.io'):
        return None
    return 'https://' + parts.netloc + parts.path


def _crest_profiles_from_matches(matches):
    """Sigle reale din payload-urile deja disponibile (6.10.5).

    football-data.org trimite `crest` la fiecare echipă din program,
    clasamente și istoric; TheSportsDB nu livra sigle în practică, deci
    crest-urile devin sursa principală, TheSportsDB rămâne rezervă.
    """
    profiles = {}
    for m in matches or []:
        if not isinstance(m, dict):
            continue
        for side in ('homeTeam', 'awayTeam'):
            team = m.get(side) or {}
            name = team.get('name')
            crest = _crest_url(team.get('crest') or team.get('logo')
                               or team.get('badge'))
            if name and crest and name not in profiles:
                profiles[name] = {**_initials_profile(name),
                                  'badge': crest,
                                  'source': 'football-data.org'}
    return profiles


def _crest_profiles_from_standings(payload):
    profiles = {}
    for comp in (payload or {}).get('competitions') or []:
        for table in comp.get('tables') or []:
            for row in table.get('rows') or []:
                name, crest = row.get('team'), _crest_url(row.get('crest'))
                if name and crest and name not in profiles:
                    profiles[name] = {**_initials_profile(name),
                                      'badge': crest,
                                      'source': 'football-data.org'}
    return profiles


def _today_crest_profiles_sync():
    """Crest-uri din programul salvat de azi + rezultate salvate recente."""
    today = day_bounds()[0]
    matches = []
    try:
        matches += remembered_matches(today)
    except Exception:
        pass
    try:
        matches += remembered_pitch_matches(today)
    except Exception:
        pass
    try:
        matches += _saved_finished_matches()
    except Exception:
        pass
    return _crest_profiles_from_matches(matches)


def _profiles_sync():
    now = datetime.now(timezone.utc).timestamp()
    if _profiles_mem['profiles'] and now - _profiles_mem['at'] < 60:
        return _profiles_mem['profiles']
    entry = _payload_read_sync('badges:today')
    profiles = {}
    if entry and isinstance(entry[1], dict):
        profiles = entry[1].get('profiles') or {}
    _profiles_mem.update(at=now, profiles=profiles)
    return profiles


async def _attach_profiles(payload):
    """Siglele echipelor de azi vin odată cu datele tabului.

    6.10.5: crest-urile football-data.org din payload (program,
    clasamente) au prioritate peste inițialele stocate; TheSportsDB
    rămâne doar rezervă pentru echipele fără crest.
    """
    if not isinstance(payload, dict):
        return payload
    try:
        profiles = await asyncio.to_thread(_profiles_sync)
    except Exception:
        profiles = {}
    derived = {}
    derived.update(_crest_profiles_from_matches(payload.get('matches')))
    derived.update(_crest_profiles_from_matches(
        payload.get('context_matches')))
    derived.update(_crest_profiles_from_standings(payload))
    if payload.get('match'):
        derived.update(_crest_profiles_from_matches([payload['match']]))
    if not profiles and not derived and not payload.get('profiles'):
        return payload
    out = dict(payload)
    merged = dict(profiles)
    for name, profile in (out.get('profiles') or {}).items():
        if profile and (profile.get('badge')
                        or not (merged.get(name) or {}).get('badge')):
            merged[name] = profile
    merged.update(derived)  # crest real bate inițialele/rezerva
    out['profiles'] = merged
    out['badges'] = {k: (v or {}).get('badge') for k, v in merged.items()}
    return out


def _schedule_payload_build(key, builder):
    job = _precomp_jobs.get(key)
    if job and not job.done():
        return job
    async def _run():
        try:
            if key in ('all', 'warm:free-caches'):
                await builder()
            else:
                # 6.11.5: o singură construcție grea odată; citirile
                # servesc payload-ul salvat între timp, fără 502.
                sem = _essential_semaphore if key.split(':', 1)[0] in (
                    'predictions', 'tickets', 'matches') \
                    else _build_semaphore
                async with sem:
                    await builder()
        except Exception:
            logger.warning('Precompute failed (%s)', key)
        finally:
            _precomp_jobs.pop(key, None)
    job = asyncio.create_task(_run())
    _precomp_jobs[key] = job
    background_tasks.add(job)
    job.add_done_callback(background_tasks.discard)
    return job


async def precomputed_response(key, builder, skeleton, ttl=None,
                               attach_profiles=True):
    """Citire instantă din payload precalculat.

    - payload existent: servit imediat (chiar expirat), reconstrucție
      deduplicată în fundal dacă e vechi;
    - payload lipsă: construcție în fundal, așteptăm cel mult
      TAB_WAIT_SECONDS, apoi schelet clar cu refreshing=True (frontend-ul
      reîncearcă automat) — niciodată muncă grea pe calea citirii.
    """
    ttl = PRECOMP_TTL_SECONDS if ttl is None else ttl
    entry = await asyncio.to_thread(_payload_read_sync, key)
    now = datetime.now(timezone.utc)
    if entry:
        fetched, payload = entry
        fresh = (now - fetched).total_seconds() < ttl
        if _payload_needs_rebuild(key, payload):
            fresh = False
        job = None if fresh else _schedule_payload_build(key, builder)
        if job and str(key).startswith('tickets:') and not payload.get('today'):
            # Nu servi „niciun bilet” când biletul tocmai s-a regenerat:
            # așteptăm reconstrucția, apoi servim payload-ul nou.
            try:
                await asyncio.wait_for(asyncio.shield(job), timeout=25)
                entry2 = _precomp_mem.get(key)
                if entry2 and entry2[1].get('today'):
                    fetched, payload = entry2
                    fresh = True
            except Exception:
                pass
        data = _tab_decorate(payload, fetched.isoformat(), fresh,
                             bool(job and not job.done()))
        return await _attach_profiles(data) if attach_profiles else data
    job = _schedule_payload_build(key, builder)
    # 6.11.36: pe instanță nouă (cold start Vercel) payload-ul lipsește;
    # scheletul gol după 2s făcea site-ul să arate 0 meciuri/pronosticuri/
    # bilet deși datele seed-uite existau în DB. Pentru taburile esențiale
    # așteptăm construcția din datele salvate (rapidă, fără surse externe
    # blocate: producătorii servesc întâi salvatele), max 25s.
    _wait = 25 if str(key).split(':', 1)[0] in (
        'matches', 'predictions', 'tickets') else TAB_WAIT_SECONDS
    try:
        await asyncio.wait_for(asyncio.shield(job), timeout=_wait)
    except (asyncio.TimeoutError, TimeoutError):
        pass
    entry = _precomp_mem.get(key)
    if entry:
        data = _tab_decorate(entry[1], entry[0].isoformat(), True,
                             bool(job and not job.done()))
        return await _attach_profiles(data) if attach_profiles else data
    data = dict(skeleton() if callable(skeleton) else skeleton)
    data.setdefault('notice', 'Datele se construiesc în fundal din '
                    'datele salvate; se reîncearcă automat.')
    data = _tab_decorate(data, None, False,
                         bool(job and not job.done()))
    return await _attach_profiles(data) if attach_profiles else data


def _context_match_quality(match):
    if not isinstance(match, dict):
        return 0
    quality = len(match.get('h2h') or []) * 3
    for team in match.get('teams') or []:
        quality += len(team.get('games') or []) * 2
        quality += (team.get('summary') or {}).get('n') or 0
    return quality


def _merge_context_payloads(saved, enriched):
    """6.10.5: îmbogățirea externă nu înlocuiește date salvate mai
    complete (înainte H2H gol extern acoperea întâlnirile istorice)."""
    if not isinstance(enriched, dict) or not enriched.get('matches'):
        return saved
    saved_by_id = {str(m.get('match_id')): m
                   for m in saved.get('matches') or []}
    merged_matches = []
    for match in enriched['matches']:
        old = saved_by_id.get(str(match.get('match_id')))
        if old and _context_match_quality(old) > \
                _context_match_quality(match):
            keep = dict(old)
            if match.get('live'):
                keep['live'] = match['live']
            merged_matches.append(keep)
        else:
            merged_matches.append(match)
    seen = {str(m.get('match_id')) for m in merged_matches}
    merged_matches.extend(m for m in saved.get('matches') or []
                          if str(m.get('match_id')) not in seen)
    return {**enriched, 'matches': merged_matches,
            'source': (enriched.get('source') or '') +
                      ' + rezultate salvate/istorice'}


async def _build_context_payload(view):
    today = day_bounds()[0]
    key = f'context:{today.isoformat()}:{view}'
    saved = await asyncio.to_thread(_saved_context_sync, view)
    await asyncio.to_thread(_payload_store_sync, key, saved, today)
    # Îmbogățire externă opțională, după ce payload-ul salvat există.
    try:
        data = await asyncio.wait_for(_daily_context_producer(view),
                                      timeout=25)
        if isinstance(data, dict) and data.get('matches') and \
                _context_payload_has_data(data):
            merged = _merge_context_payloads(saved, data)
            await asyncio.to_thread(_payload_store_sync, key, merged, today)
            saved = merged
    except Exception:
        pass
    # Dacă rezultatele istorice au sosit între timp, reconstruim o dată.
    try:
        if free_sources.fdco_results(sys.modules[__name__]):
            rebuilt = await asyncio.to_thread(_saved_context_sync, view)
            if sum(_context_match_quality(m)
                   for m in rebuilt.get('matches') or []) > \
                    sum(_context_match_quality(m)
                        for m in saved.get('matches') or []):
                await asyncio.to_thread(_payload_store_sync, key,
                                        rebuilt, today)
    except Exception:
        pass


def _context_payload_has_data(payload):
    """Validare ușoară, doar pe payload (fără DB, fără reconstrucție)."""
    if not isinstance(payload, dict):
        return False
    matches = payload.get('matches')
    if not isinstance(matches, list) or 'updated_at' not in payload:
        return False
    if not matches:
        return True
    return any(m.get('h2h') or any(
        t.get('games') or (t.get('summary') or {}).get('n')
        for t in m.get('teams') or []) for m in matches)


async def _build_history_payload(selected, enrich=True):
    today = day_bounds()[0]
    _, start, end = day_bounds(datetime.combine(
        selected, datetime.min.time(), tzinfo=LOCAL_TZ))
    payload = await asyncio.to_thread(
        _history_saved_payload, selected, start, end,
        ['Istoric salvat'],
        ['Se verifică sursele de rezultate în fundal; datele salvate '
         'sunt afișate imediat.'])
    payload['settlement_running'] = bool(
        schedule_history_background(selected, start, end)) \
        if selected >= today - timedelta(days=365) else False
    payload['refresh_in_progress'] = refresh_lock.locked()
    await asyncio.to_thread(_payload_store_sync,
                            f'history:{selected.isoformat()}',
                            payload, selected)
    if not enrich:
        return
    try:
        enriched = await asyncio.wait_for(
            _history_results_producer(selected), timeout=25)
        if isinstance(enriched, dict) and enriched.get('matches') is not None \
                and isinstance(enriched.get('summary'), dict):
            await asyncio.to_thread(_payload_store_sync,
                                    f'history:{selected.isoformat()}',
                                    enriched, selected)
    except Exception:
        pass


async def _build_euro_payload():
    today = day_bounds()[0]
    payload = await asyncio.to_thread(_euro_predictions_sync, today)
    await asyncio.to_thread(_payload_store_sync,
                            f'euro:{today.isoformat()}', payload, today)


async def _build_matches_payload():
    today = day_bounds()[0]
    saved = await _saved_schedule_payload()
    await asyncio.to_thread(_payload_store_sync,
                            f'matches:{today.isoformat()}', saved, today)
    try:
        data = await asyncio.wait_for(_matches_producer(), timeout=25)
        if isinstance(data, dict) and data.get('matches'):
            await asyncio.to_thread(_payload_store_sync,
                                    f'matches:{today.isoformat()}',
                                    data, today)
    except Exception:
        pass


def _today_team_names_sync():
    today = day_bounds()[0]
    names = []
    try:
        for m in remembered_matches(today) + \
                remembered_pitch_matches(today):
            for side in ('homeTeam', 'awayTeam'):
                name = (m.get(side) or {}).get('name')
                if name and name not in names:
                    names.append(name)
    except Exception:
        pass
    for pick in _saved_today_pick_matches():
        for name in (pick.get('home_team'), pick.get('away_team')):
            if name and name not in names:
                names.append(name)
    return names[:80]


async def _build_badges_payload():
    today = day_bounds()[0]
    names = await asyncio.to_thread(_today_team_names_sync)
    # 6.10.5: întâi crest-urile football-data.org din programul salvat
    # (sursă principală), apoi cache TheSportsDB doar pentru lipsuri.
    crests = await asyncio.to_thread(_today_crest_profiles_sync)
    profiles = {name: crests.get(name) for name in names}
    for name in names:
        if profiles[name]:
            continue
        try:
            cached = await asyncio.to_thread(
                cache_read_stale,
                cache_key('thesportsdb-profile-v4',
                          {'team': free_sources.team_key(
                              sys.modules[__name__], name)}))
            profiles[name] = (cached or {}).get('profile') \
                if isinstance(cached, dict) else None
        except Exception:
            profiles[name] = None
    def _store(profs):
        full = {}
        for n, p in profs.items():
            profile = p if p and p.get('badge') else \
                {**_initials_profile(n), **(p or {})}
            profile = {**profile, 'initials': clean_initials(n)}
            if not profile.get('badge'):
                profile['badge'] = None
            full[n] = profile
        return {'profiles': full,
                'badges': {k: (v or {}).get('badge')
                           for k, v in full.items()},
                'source': 'football-data.org (crest) / TheSportsDB (rezervă)',
                'local_date': today.isoformat(),
                'updated_at': datetime.now(timezone.utc).isoformat()}
    await asyncio.to_thread(_payload_store_sync, 'badges:today',
                            _store(profiles), today)
    _profiles_mem.update(at=0.0, profiles={})
    missing = [n for n, p in profiles.items()
               if not (p or {}).get('badge')]
    if missing:
        try:
            resolved = await asyncio.wait_for(
                free_sources.team_profiles(sys.modules[__name__],
                                           missing[:40]),
                timeout=60)
            profiles.update({k: v for k, v in resolved.items() if v})
            await asyncio.to_thread(_payload_store_sync, 'badges:today',
                                    _store(profiles), today)
            _profiles_mem.update(at=0.0, profiles={})
        except Exception:
            pass


async def _build_analysis_payload(mid):
    today = day_bounds()[0]
    saved = await asyncio.to_thread(remembered_matches, today)
    saved += await asyncio.to_thread(remembered_pitch_matches, today)
    m = next((x for x in saved if str(x.get('id')) == str(mid)), None)
    if not m:
        return
    # 6.10.7: ClubElo se aduce în cache înainte de payload, ca analiza
    # precalculată să-l conțină (înainte lipsea dacă încălzirea eșuase).
    try:
        await asyncio.wait_for(
            free_sources.clubelo_ratings(sys.modules[__name__]), timeout=8)
    except Exception:
        pass
    payload = await asyncio.to_thread(_saved_analysis_payload, m)
    payload.setdefault('clubelo', None)
    payload.setdefault('notices', []).append(
        'Analiza completă se încarcă în fundal; se afișează datele '
        'salvate și sursele gratuite din cache.')
    await asyncio.to_thread(_payload_store_sync,
                            f'analysis:{today.isoformat()}:{mid}',
                            payload, today)
    try:
        data = await asyncio.wait_for(_advanced_analysis_producer(str(mid)),
                                      timeout=30)
        if isinstance(data, dict) and data.get('match'):
            await asyncio.to_thread(_payload_store_sync,
                                    f'analysis:{today.isoformat()}:{mid}',
                                    data, today)
    except Exception:
        pass


async def _warm_free_caches():
    """6.10.5: ClubElo + rezultate football-data.co.uk în cache, ca să
    apară în payload-uri. Pornește întârziat, ca să nu concureze cu
    primele citiri de tab după pornire; contextul/analiza se
    reconstruiesc când datele sosesc, iar analiza o cere și direct."""
    await asyncio.sleep(12)
    try:
        await asyncio.wait_for(
            free_sources.clubelo_ratings(sys.modules[__name__]), timeout=8)
    except Exception:
        pass
    try:
        # 6.10.7: așteptăm descărcarea (cu reîncercări) și reconstruim
        # contextul, altfel H2H/formă rămâneau pe payload-ul fără istoric.
        rows = await asyncio.wait_for(
            free_sources.ensure_fdco_results_async(sys.modules[__name__]),
            timeout=180)
        if rows:
            _fdco_mem.update(at=0.0, rows=None)
            _all_finished_mem.update(at=0.0, rows=None, key=None)
            today = day_bounds()[0]
            for view in ('form', 'h2h', 'stats'):
                await _build_context_payload(view)
            schedule_precompute(force=True)
    except Exception:
        pass


async def _build_predictions_payload(status='TODAY'):
    # 6.11.5: pronosticurile = payload precalculat, ca celelalte
    # taburi. Înainte: cache-miss după deploy + producător greu +
    # fallback greu = timeout/502, deși datele erau salvate.
    today = day_bounds()[0]
    try:
        payload = await _predictions_producer(status)
    except Exception:
        # 6.11.5: producător căzut -> rândurile salvate, nu schelet gol.
        logger.warning('Predictions producer failed; saved rows served')
        rows = await asyncio.to_thread(_predictions_saved_sync, status)
        payload = {'predictions': rows, 'local_date': today.isoformat(),
                   'refresh': None, 'refresh_in_progress': False}
    await asyncio.to_thread(
        _payload_store_sync,
        f'predictions:{today.isoformat()}:{status or "ALL"}',
        payload, today)


async def _build_tickets_payload(offset=0, limit=30):
    today = day_bounds()[0]
    try:
        payload = await _daily_tickets_producer(offset, limit)
    except Exception:
        logger.warning('Tickets producer failed; saved ticket served')
        payload = await asyncio.to_thread(
            _tickets_fallback_sync, offset, limit)
    await asyncio.to_thread(
        _payload_store_sync,
        f'tickets:{today.isoformat()}:{offset}:{limit}',
        payload, today)


async def _build_history_stats_payload():
    today = day_bounds()[0]
    payload = await asyncio.to_thread(_history_stats_sync)
    await asyncio.to_thread(_payload_store_sync,
                            f'history-stats:{today.isoformat()}',
                            payload, today)


async def precompute_tabs(force=False):
    """Construiește payload-urile taburilor, secvențial, în fundal."""
    today = day_bounds()[0]
    # Încălzirea rulează în paralel cu pașii; o așteptăm înainte de
    # analiza per meci, ca ClubElo/rezultatele istorice să fie în cache.
    warm_job = _schedule_payload_build('warm:free-caches',
                                       _warm_free_caches)
    # 6.11.5: întâi ce vede utilizatorul (bilet + pronosticuri),
    # apoi restul; înainte contextul greu bloca prima deschidere.
    steps = [
        (f'predictions:{today.isoformat()}:TODAY',
         lambda: _build_predictions_payload('TODAY')),
        (f'tickets:{today.isoformat()}:0:30',
         lambda: _build_tickets_payload(0, 30)),
        (f'matches:{today.isoformat()}', _build_matches_payload),
        (f'euro:{today.isoformat()}', _build_euro_payload),
        (f'history:{(today - timedelta(days=1)).isoformat()}',
         lambda: _build_history_payload(today - timedelta(days=1))),
        (f'history:{today.isoformat()}',
         lambda: _build_history_payload(today)),
        ('context:' + today.isoformat() + ':form',
         lambda: _build_context_payload('form')),
        ('context:' + today.isoformat() + ':h2h',
         lambda: _build_context_payload('h2h')),
        ('context:' + today.isoformat() + ':stats',
         lambda: _build_context_payload('stats')),
        (f'history-stats:{today.isoformat()}',
         _build_history_stats_payload),
        ('badges:today', _build_badges_payload),
    ]
    for key, builder in steps:
        if not force:
            # Payload proaspăt în DB: nu reconstruim la fiecare pornire
            # (concurența cu citirile încetinea prima deschidere).
            entry = await asyncio.to_thread(_payload_read_sync, key)
            if entry and not _payload_needs_rebuild(key, entry[1]) and \
                    (datetime.now(timezone.utc)
                     - entry[0]).total_seconds() < PRECOMP_TTL_SECONDS:
                continue
        # Job înregistrat pe cheie: citirile văd refreshing=True și nu
        # pornesc o a doua construcție peste cea din precalculare.
        job = _schedule_payload_build(key, builder)
        try:
            await asyncio.shield(job)
        except Exception:
            logger.warning('Precompute step failed (%s)', key)
    try:
        await asyncio.wait_for(asyncio.shield(warm_job), timeout=10)
    except Exception:
        pass
    # 6.11.5: analiză precalculată doar pentru meciurile cu
    # pronosticuri (max 10), nu pentru 80 de meciuri: munca aceea
    # concura cu citirile și producea timeout-uri la pornire.
    # Restul se construiesc la cerere, în fundal.
    try:
        pick_ids = {str(p.get('match_id'))
                    for p in await asyncio.to_thread(
                        _saved_today_pick_matches)
                    if p.get('match_id') is not None}
        for mid in list(pick_ids)[:10]:
            job = _schedule_payload_build(
                f'analysis:{today.isoformat()}:{mid}',
                lambda mid=mid: _build_analysis_payload(mid))
            await asyncio.shield(job)
    except Exception:
        logger.warning('Precompute analysis failed')


def schedule_precompute(force=False):
    """Precalculare deduplicată; cel mult o dată la 15 minute fără force."""
    global _precomp_last_run
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return None
    now = datetime.now(timezone.utc).timestamp()
    job = _precomp_jobs.get('all')
    if job and not job.done():
        return job
    if not force and now - _precomp_last_run < 900:  # 6.11.24
        return None
    _precomp_last_run = now
    return _schedule_payload_build(
        'all', lambda: precompute_tabs(force=force))


def quota_key():
    return datetime.now(timezone.utc).date().isoformat()+':'+hashlib.sha256(AF_TOKEN.encode()).hexdigest()[:20]

def quota_take():
    with db() as con:
        row=con.execute("""INSERT INTO api_usage(usage_key,requests) VALUES(?,1)
            ON CONFLICT(usage_key) DO UPDATE SET requests=api_usage.requests+1
            WHERE api_usage.requests<? RETURNING requests""",(quota_key(),AF_DAILY_LIMIT)).fetchone()
        if row is None: raise HTTPException(429,'Limita locală zilnică API-Football a fost atinsă (95).')

def quota_status():
    with db() as con:
        row=con.execute("SELECT requests FROM api_usage WHERE usage_key=?",(quota_key(),)).fetchone()
    used=row['requests'] if row else 0
    return {'configured':bool(AF_TOKEN),'used':used,'limit':AF_DAILY_LIMIT,'remaining':max(0,AF_DAILY_LIMIT-used),'reset':'00:00 UTC'}

async def reserve_api_call():
    # Free football-data plan: at most 10 requests/minute per process.
    # 6.10.0: nu dormim ținând lock-ul (bloca toate taburile până la 61s);
    # așteptăm cel mult 2s în afara lock-ului, altfel degradăm clar.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 2.0
    while True:
        async with api_lock:
            now = loop.time()
            while api_calls and now - api_calls[0] >= 61:
                api_calls.popleft()
            if len(api_calls) < 10:
                api_calls.append(now)
                return
            wait = 61 - (now - api_calls[0])
        if loop.time() + min(wait, 0.5) > deadline:
            raise HTTPException(429, 'Limita locală football-data.org '
                                '(10/min) este atinsă; se folosesc datele salvate.')
        await asyncio.sleep(min(wait, 0.5))

async def original_fd_get(path, params=None, extra_headers=None):
    if not FD_TOKEN:
        raise HTTPException(503, "Lipsește FOOTBALL_DATA_TOKEN. Adaugă tokenul gratuit în variabilele de mediu.")
    await reserve_api_call()
    try:
        async with httpx.AsyncClient(timeout=EXTERNAL_TIMEOUT) as client:
            r = await client.get(FD_BASE + path, params=params,
                                 headers={"X-Auth-Token": FD_TOKEN, **(extra_headers or {})})
    except httpx.HTTPError:
        raise HTTPException(503, 'football-data.org nu a răspuns la timp; '
                            'se folosesc datele salvate.')
    if r.status_code == 429:
        raise HTTPException(429, "Limită API atinsă. Datele existente au fost păstrate.")
    if r.status_code == 403:
        raise HTTPException(403, "Competiția sau informația nu este inclusă în planul API.")
    r.raise_for_status()
    return r.json()


# API-Football: ID-uri proprii, păstrate separat de football-data.org în SQLite.
# Lista este o selecție de competiții masculine importante, nu o promisiune de acces.
AF_NATIONAL = {1, 4, 5, 6, 7, 9, 10, 22, 29, 30, 31, 32, 33, 34, 36, 37, 38}
AF_LEAGUES = {39, 40, 140, 135, 78, 61, 94, 88, 144, 203, 179, 283, 218, 197, 207, 106, 119, 113, 103, 172, 235, 71, 128, 253, 262, 307, 98, 292, 169, 188, 180, 203, 345}
# ID-uri suplimentare de cupe importante, verificate prin denumire la furnizor.
AF_FD_CODES = {2:'CL', 3:'EL', 848:'ECL', 39:'PL', 40:'ELC', 140:'PD', 135:'SA', 78:'BL1', 61:'FL1', 94:'PPL', 88:'DED', 71:'BSA', 1:'WC', 4:'EC', 45:'FAC', 48:'FLC', 143:'CDR', 81:'DFB', 137:'CIT', 66:'CDF', 5:'UNL'}
AF_COUNTRY_CUPS = {'england','spain','germany','italy','france','portugal','netherlands','belgium','turkey','scotland','romania','austria','switzerland','greece','brazil','argentina','usa','mexico'}
AF_CUP_NAMES = {'fa cup','league cup','efl cup','carabao cup','community shield','copa del rey','super cup','supercopa','dfb pokal','dfb-pokal','coppa italia','supercoppa','coupe de france','trophée des champions','taca de portugal','taça de portugal','taça da liga','taca da liga','knvb beker','cup','cupa româniei','cupa romaniei','copa do brasil','copa argentina','scottish cup','supercupa','supercopa de españa','supercoppa italiana','supertaça','supertaça cândido de oliveira'}
AF_WORLD_NAMES = ('champions league','europa league','conference league','nations league','world cup','euro championship','european championship','copa america','copa américa','africa cup of nations','african cup of nations','asian cup','gold cup','libertadores','sudamericana','recopa','uefa super cup','intercontinental cup','finalissima','friendlies','afc champions league','caf champions league','concacaf champions')
af_lock = asyncio.Lock()
af_calls = deque()
af_cache = {}
af_error_cache = {}
fd_schedule_cache = {}
fd_history_cache = {}

def af_is_national(league):
    n = str(league.get('name') or '').casefold()
    return (league.get('id') in AF_NATIONAL or any(x in n for x in ('world cup','nations league','euro championship','european championship','copa america','copa américa','africa cup of nations','african cup of nations','asian cup','gold cup','friendlies','finalissima'))) and not any(x in n for x in ('club','intercontinental','women','u17','u19','u20','u21','u23','u-17','u-19','u-20','u-21','u-23'))

def af_selected(league):
    n = str(league.get('name') or '').casefold()
    country = str(league.get('country') or '').casefold()
    if any(x in n for x in ('women','femin',' u17',' u19',' u20',' u21',' u23','u-17','u-19','u-20','u-21','u-23','youth','reserve','junior')):
        return False
    if league.get('id') in AF_LEAGUES or af_is_national(league):
        return True
    if country in ('world','europe','south america','africa','asia','north america'):
        return any(x in n for x in AF_WORLD_NAMES)
    return country in AF_COUNTRY_CUPS and (n in AF_CUP_NAMES or any(x in n for x in ('super cup','supercup','national cup','cupa rom','copa del rey','copa do brasil','copa argentina','coupe de france','coppa italia','pokal','beker','taça de portugal','taca de portugal','supercoppa','supercopa','taca da liga','taça da liga','scottish league cup','beker van belgie','croky cup','turkish cup','turkiye kupasi','türkiye kupası')))

af_inflight = {}

async def _af_fetch(path, params, ttl, key, disk_key):
    """Un singur apel HTTP per cheie; lock-ul nu e ținut pe rețea (6.10.0)."""
    clock = asyncio.get_running_loop().time
    async with af_lock:
        now = clock()
        for k, (expiry, _) in list(af_cache.items()):
            if expiry <= now: af_cache.pop(k, None)
        if key in af_cache: return af_cache[key][1]
        for k, (expiry, _, _) in list(af_error_cache.items()):
            if expiry <= now: af_error_cache.pop(k, None)
        if key in af_error_cache:
            _, status, message = af_error_cache[key]
            raise HTTPException(status, message)
        while af_calls and clock() - af_calls[0] >= 61: af_calls.popleft()
        if len(af_calls) >= 10:
            raise HTTPException(429, 'Limita locală API-Football (10/min) '
                                'este atinsă; se folosesc datele salvate.')
        af_calls.append(clock())
    cached = await asyncio.to_thread(cache_read, disk_key)
    if cached is not None:
        async with af_lock:
            af_cache[key] = (clock() + ttl, cached)
        return cached
    await asyncio.to_thread(quota_take)
    try:
        async with httpx.AsyncClient(timeout=EXTERNAL_TIMEOUT) as client:
            r = await client.get(AF_BASE + path, params=params,
                                 headers={'x-apisports-key': AF_TOKEN})
    except httpx.HTTPError:
        raise HTTPException(503, 'API-Football nu a răspuns la timp; '
                            'se folosesc datele salvate.')
    if r.status_code in (429, 401, 403):
        status = 429 if r.status_code == 429 else 403
        message = ('Limita API-Football a fost atinsă.' if status == 429
                   else 'Cheia sau abonamentul API-Football nu permite accesul.')
        async with af_lock:
            af_error_cache[key] = (clock() + 900, status, message)
        raise HTTPException(status, message)
    r.raise_for_status()
    data = r.json()
    if data.get('errors'):
        error_keys = {str(k).casefold() for k in data['errors']} if isinstance(data['errors'], dict) else set()
        status = 403
        if error_keys.intersection({'requests', 'ratelimit', 'rate_limit', 'limit', 'quota'}):
            message = 'API-Football: limita de cereri a fost atinsă.'; status = 429
        elif error_keys.intersection({'plan', 'subscription', 'season'}):
            message = 'API-Football: sezonul sau informația nu este permisă de abonament.'
        elif error_keys.intersection({'token', 'key', 'auth', 'authentication'}):
            message = 'API-Football: cheia API nu este acceptată.'
        else:
            message = 'API-Football: cererea a fost respinsă; verifică accesul la endpoint în dashboardul furnizorului.'
        async with af_lock:
            af_error_cache[key] = (clock() + 900, status, message)
        raise HTTPException(status, message)
    if (data.get('paging') or {}).get('total', 1) > 1 and not (path == '/odds' and 'page' in params):
        raise HTTPException(502, 'API-Football: răspuns paginat incomplet; datele nu sunt utilizate.')
    rows = data.get('response')
    if not isinstance(rows, list):
        raise HTTPException(502, 'API-Football: răspuns invalid.')
    async with af_lock:
        af_cache[key] = (clock() + ttl, rows)
    await asyncio.to_thread(cache_write, disk_key, rows, ttl)
    return rows

async def af_get(path, params, ttl=900):
    if not AF_TOKEN:
        raise HTTPException(503, 'Configurează API_FOOTBALL_KEY pentru această competiție.')
    key = (path, tuple(sorted((k, str(v)) for k, v in params.items())))
    async with af_lock:
        now = asyncio.get_running_loop().time()
        hit = af_cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
        job = af_inflight.get(key)
        if job is None or job.done():
            disk_key = cache_key('af:' + hashlib.sha256(AF_TOKEN.encode()).hexdigest() + path, params)
            job = asyncio.create_task(_af_fetch(path, params, ttl, key, disk_key))
            af_inflight[key] = job
            job.add_done_callback(
                lambda _j, k=key: af_inflight.pop(k, None))
    return await asyncio.wait_for(asyncio.shield(job),
                                  timeout=EXTERNAL_TIMEOUT + 4)

def af_match(raw):
    f=raw.get('fixture') or {}; league=raw.get('league') or {}; teams=raw.get('teams') or {}; status=f.get('status') or {}
    mid=f.get('id'); lid=league.get('id'); season=league.get('season')
    if not all(type(v) is int and v>0 for v in (mid,lid,season)): return None
    short=status.get('short'); state={'NS':'TIMED','1H':'IN_PLAY','2H':'IN_PLAY','ET':'IN_PLAY','P':'IN_PLAY','HT':'PAUSED','BT':'PAUSED','LIVE':'IN_PLAY','FT':'FINISHED','AET':'FINISHED','PEN':'FINISHED','PST':'POSTPONED','CANC':'CANCELLED','SUSP':'SUSPENDED','INT':'SUSPENDED','ABD':'SUSPENDED','AWD':'AWARDED','WO':'AWARDED','TBD':'TBD'}.get(short,short)
    def team(side):
        t=teams.get(side) or {}; tid=t.get('id')
        return {'id':-tid if type(tid) is int and tid>0 else None,'name':t.get('name'),
                'crest':_crest_url(t.get('logo'))}
    score=raw.get('score') or {}; goals=raw.get('goals') or {}
    return {'id':-mid,'utcDate':f.get('date'),'status':state,'minute':status.get('elapsed'),
            'homeTeam':team('home'),'awayTeam':team('away'),'venue':(f.get('venue') or {}).get('name'),
            'competition':{'id':-lid,'code':f'AF_{lid}_{season}','name':league.get('name'),'area':{'name':league.get('country')},'national':af_is_national(league),'type':league.get('type') or ('League' if lid in AF_LEAGUES else None)},
            'score':{'duration':{'AET':'EXTRA_TIME','PEN':'PENALTY_SHOOTOUT'}.get(short,'REGULAR'),
                     'regularTime':score.get('fulltime') or {},'fullTime':goals if state!='FINISHED' or short in ('AET','PEN') else score.get('fulltime') or goals}}

def af_rows(rows):
    return [m for r in rows if (m:=af_match(r)) is not None]

def af_code(code):
    _, league, season = str(code).split('_')
    return int(league),int(season)

async def fd_get(path, params=None, extra_headers=None):
    # Interfață comună pentru funcțiile existente de istoric, clasament și live.
    params=params or {}
    if path=='/matches' and 'ids' in params:
        ids=[int(x) for x in str(params['ids']).split(',')]; rows=[]; errors=[]
        for positive in (True,False):
            # ID-urile sintetice Highlightly (<-10^12) nu sunt AF;
            # se evaluează prin Highlightly, nu consumă cota AF.
            group=[i for i in ids if (i>0)==positive
                   and i > -1_000_000_000_000]
            if not group: continue
            try:
                if positive:
                    rows.extend((await original_fd_get(path,{'ids':','.join(map(str,group))})).get('matches',[]))
                else:
                    for i in range(0,len(group),20):
                        rows.extend(af_rows(await af_get('/fixtures',{'ids':'-'.join(str(-x) for x in group[i:i+20]),'timezone':'UTC'},ttl=300)))
            except Exception as exc:
                errors.append(exc)
        if errors and not rows: raise errors[0]
        return {'matches':rows}
    match=re.fullmatch(r'/matches/(-\d+)/head2head',path)
    if match:
        mid=int(match.group(1)); rows=(await fd_get('/matches',{'ids':str(mid)}))['matches']
        if not rows: raise HTTPException(404,'Meci indisponibil.')
        m=rows[0]; h,a=team_id(m,'home'),team_id(m,'away')
        if not h or not a: raise HTTPException(404,'Echipe indisponibile.')
        return {'matches':af_rows(await af_get('/fixtures/headtohead',{'h2h':f'{-h}-{-a}','last':20},ttl=3600))}
    match=re.fullmatch(r'/competitions/(AF_\d+_\d+)/(matches|standings)',path)
    if match:
        lid,season=af_code(match.group(1)); kind=match.group(2)
        if kind=='matches':
            q={'league':lid,'season':season,'timezone':'UTC'}
            if params.get('dateFrom'): q['from']=params['dateFrom']
            if params.get('dateTo'): q['to']=params['dateTo']
            return {'matches':af_rows(await af_get('/fixtures',q,ttl=1800))}
        raw=await af_get('/standings',{'league':lid,'season':season},ttl=1800)
        tables=[]
        for block in raw:
            for group in (block.get('league') or {}).get('standings') or []:
                table=[]
                for r in group:
                    t=r.get('team') or {}; all_=r.get('all') or {}; goals=all_.get('goals') or {}
                    if not t.get('id'): continue
                    table.append({'team':{'id':-t['id'],'name':t.get('name'),'crest':_crest_url(t.get('logo'))},'position':r.get('rank'),'playedGames':all_.get('played'),'won':all_.get('win'),'draw':all_.get('draw'),'lost':all_.get('lose'),'goalsFor':goals.get('for'),'goalsAgainst':goals.get('against'),'goalDifference':r.get('goalsDiff'),'points':r.get('points')})
                tables.append({'type':'TOTAL','group':group[0].get('group') if group else None,'table':table})
        return {'standings':tables}
    return await original_fd_get(path,params,extra_headers)

def remember_matches(matches):
    """Keep verified provider fixtures/results independently of transient API caches."""
    stamp = datetime.now(timezone.utc).isoformat()
    with db() as con:
        for m in matches:
            kickoff = utc(m.get('utcDate'))
            if not kickoff or type(m.get('id')) is not int:
                continue
            finished = int(m.get('status') == 'FINISHED' and regulation_score(m) is not None)
            con.execute("""INSERT INTO saved_matches(match_id,local_date,updated_at,finished,payload)
                VALUES(?,?,?,?,?) ON CONFLICT(match_id) DO UPDATE SET
                local_date=excluded.local_date,updated_at=excluded.updated_at,
                finished=excluded.finished,payload=excluded.payload
                WHERE saved_matches.finished<=excluded.finished
                AND saved_matches.updated_at<=excluded.updated_at""",
                (m['id'], kickoff.astimezone(LOCAL_TZ).date().isoformat(), stamp, finished,
                 json.dumps(m,ensure_ascii=False)))


def remembered_matches(day):
    with db() as con:
        return [json.loads(r['payload']) for r in con.execute(
            'SELECT payload FROM saved_matches WHERE local_date=? ORDER BY match_id', (day.isoformat(),))]


def european_cup_code(competition):
    code=str(competition.get('code') or '')
    if re.fullmatch(r'AF_\d+_\d+',code):
        code=AF_FD_CODES.get(int(code.split('_')[1]), '')
    if code in ('CL','EL','ECL'): return code
    name=pitch.words(competition.get('name'))
    for key in ('CL','EL','ECL'):
        if name in pitch.COMP_CODES[key][1]: return key
    return None


def pitch_schedule_match(raw):
    if not isinstance(raw,dict): return None
    mid=raw.get('id'); league=raw.get('league') or {}
    if not isinstance(mid,str) or not re.fullmatch(r'm_[A-Za-z0-9_-]{1,80}',mid): return None
    if not isinstance(league,dict) or not european_cup_code(league): return None
    kickoff=utc(raw.get('time_utc'))
    if not kickoff: return None
    home=raw.get('home_team') or {}; away=raw.get('away_team') or {}
    if not isinstance(home,dict) or not isinstance(away,dict) or not home.get('name') or not away.get('name'): return None
    state={'not_started':'TIMED','upcoming':'TIMED','scheduled':'TIMED','finished':'FINISHED','live':'IN_PLAY','in_play':'IN_PLAY','halftime':'PAUSED','postponed':'POSTPONED','cancelled':'CANCELLED','canceled':'CANCELLED'}.get(str(raw.get('status') or '').lower(),'UNKNOWN')
    h,a=raw.get('score_home'),raw.get('score_away')
    score={'home':h,'away':a} if all(type(x) is int and x>=0 for x in (h,a)) else {}
    return {'id':mid,'utcDate':kickoff.isoformat(),'status':state,'source':'PitchAPI',
            'homeTeam':{'name':home['name'],'id':home.get('id'),
                        'crest':_crest_url(home.get('crest') or home.get('logo') or home.get('badge'))},
            'awayTeam':{'name':away['name'],'id':away.get('id'),
                        'crest':_crest_url(away.get('crest') or away.get('logo') or away.get('badge'))},
            'pitch_league_id':league.get('id'),
            'competition':{'code':european_cup_code(league),'name':league.get('name'),'type':'CUP','area':{'name':'Europa'}},
            'score':{'fullTime':score},'context_only':True}


def remember_pitch_matches(rows):
    stamp=datetime.now(timezone.utc).isoformat()
    with db() as con:
        for m in rows:
            finished=int(m['status']=='FINISHED' and bool(m['score']['fullTime']))
            con.execute("""INSERT INTO saved_pitch_matches(match_id,local_date,updated_at,finished,payload)
                VALUES(?,?,?,?,?) ON CONFLICT(match_id) DO UPDATE SET local_date=excluded.local_date,
                updated_at=excluded.updated_at,finished=excluded.finished,payload=excluded.payload
                WHERE saved_pitch_matches.finished<=excluded.finished AND saved_pitch_matches.updated_at<=excluded.updated_at""",
                (m['id'],utc(m['utcDate']).astimezone(LOCAL_TZ).date().isoformat(),stamp,finished,json.dumps(m,ensure_ascii=False)))


def remembered_pitch_matches(day):
    with db() as con:
        return [json.loads(r['payload']) for r in con.execute('SELECT payload FROM saved_pitch_matches WHERE local_date=? ORDER BY match_id',(day.isoformat(),))]


def supplemental_matches(primary, extra):
    # Prefer the established provider for a cup it already supplies on this date.
    # Never merge opaque IDs or use PitchAPI scores to evaluate existing forecasts.
    covered={european_cup_code(m.get('competition') or {}) for m in primary}
    return [m for m in extra if european_cup_code(m.get('competition') or {}) not in covered]


def _synthetic_id(namespace, value):
    """ID negativ stabil, separat de football-data/API-Football/seed."""
    digest = hashlib.sha256(str(value).encode()).hexdigest()
    return -(namespace + int(digest[:12], 16) % 10**12)


def highlightly_schedule_match(row):
    """Meci de cupă importantă Highlightly în formatul programului.

    6.11.19: cupele naționale importante nu mai lipsesc când
    football-data.org gratuit nu are meciuri azi și API-Football e
    indisponibil. Scorul se păstrează doar la final regulamentar;
    prelungirile/penalty-urile nu evaluează piețele de 90 de minute."""
    if not isinstance(row, dict):
        return None
    info = row.get('cup') or free_sources.important_cup(
        row.get('league'), row.get('country'), row.get('country_code'))
    espn_league = row.get('espn_league')
    kickoff = utc(row.get('kickoff'))
    if not (info or espn_league) or not kickoff or not row.get('home_team') \
            or not row.get('away_team'):
        return None
    state = str(row.get('state') or '')
    status = {
        'Not started': 'TIMED', 'Scheduled': 'TIMED', 'Announced': 'TIMED',
        'First half': 'IN_PLAY', 'Second half': 'IN_PLAY',
        'Half time': 'PAUSED', 'Extra time': 'IN_PLAY',
        'Break time': 'PAUSED', 'Penalties': 'IN_PLAY',
        'In progress': 'IN_PLAY', 'Finished': 'FINISHED',
        'Finished after extra time': 'FINISHED',
        'Finished after penalties': 'FINISHED',
        'Postponed': 'POSTPONED', 'Cancelled': 'CANCELLED',
        'Canceled': 'CANCELLED', 'Suspended': 'SUSPENDED',
        'Interrupted': 'SUSPENDED', 'Abandoned': 'SUSPENDED',
        'Awarded': 'AWARDED',
    }.get(state, 'TIMED' if kickoff > datetime.now(timezone.utc)
          else 'UNKNOWN')
    score = row.get('score') if row.get('finished') else None
    full = ({'home': score[0], 'away': score[1]}
            if isinstance(score, (list, tuple)) and len(score) == 2
            and all(type(x) is int and x >= 0 for x in score) else {})
    source = row.get('source') or 'Highlightly'
    prefix = ('ESPN_' if espn_league else 'ESPN_CUP_') if source == 'ESPN' else 'HL_CUP_'
    league_id = row.get('league_id')
    code = (prefix + re.sub(r'[^A-Z0-9]+', '_',
                            str(league_id).upper()).strip('_')
            if league_id not in (None, '')
            else prefix + re.sub(r'[^A-Z0-9]+', '_',
                                 str(row.get('league') or 'CUP')
                                 .upper()).strip('_'))
    team_ns = 5_500_000_000_000 if source == 'ESPN' else 5_000_000_000_000
    match_ns = 4_500_000_000_000 if source == 'ESPN' else 4_000_000_000_000
    def team(side):
        provider_id = row.get(side + '_id')
        name = row.get(side + '_team')
        return {'id': _synthetic_id(
                    team_ns,
                    provider_id if type(provider_id) is int else
                    free_sources.team_key(sys.modules[__name__], name)),
                'name': name}
    match_id = _synthetic_id(
        match_ns,
        row.get('id') if type(row.get('id')) in (int, str) and row.get('id') else
        (row.get('kickoff'), row.get('home_team'), row.get('away_team'),
         row.get('league')))
    return {'id': match_id, 'utcDate': kickoff.isoformat(),
            'status': status, 'source': source,
            'highlightly_id': row.get('id'), 'round': row.get('round'),
            'homeTeam': team('home'), 'awayTeam': team('away'),
            'espn_league': espn_league, 'country': row.get('country'),
            'competition': {'id': _synthetic_id(6_000_000_000_000, code),
                            'code': code, 'name': row.get('league'),
                            'type': 'LEAGUE' if espn_league else 'CUP',
                            'national': False,
                            'area': {'name': row.get('country')}},
            'score': {'duration': ('EXTRA_TIME' if state ==
                                   'Finished after extra time' else
                                   'PENALTY_SHOOTOUT' if state ==
                                   'Finished after penalties' else
                                   'REGULAR'),
                      'fullTime': full}}


def important_cup_match(match):
    """Info cupă importantă pentru un meci din orice sursă sau None."""
    comp = (match or {}).get('competition') or {}
    if str(comp.get('type') or '').casefold() not in ('cup', 'cup competition'):
        # API-Football poate lăsa type gol la cupe selectate explicit.
        if not str(comp.get('code') or '').startswith(('HL_CUP_', 'ESPN_CUP_', 'AF_')):
            return None
    area = comp.get('area') or {}
    return free_sources.important_cup(
        comp.get('name'), area.get('name') if isinstance(area, dict) else None)


async def pitch_day_schedule(today,start,end):
    raw=[]; notices=[]; successes=0
    for day in sorted({start.date(),(end-timedelta(microseconds=1)).date()}):
        try:
            result=await pitch.fixtures(day)
            if not isinstance(result,list): raise HTTPException(502,'Format program invalid.')
            raw.extend(result); successes+=1
        except Exception as exc:
            notices.append('PitchAPI '+day.isoformat()+': '+(str(exc.detail) if isinstance(exc,HTTPException) else 'date indisponibile'))
    rows={m['id']:m for r in raw if (m:=pitch_schedule_match(r)) and in_day(m['utcDate'],start,end)}
    await asyncio.to_thread(remember_pitch_matches,list(rows.values()))
    return await asyncio.to_thread(remembered_pitch_matches,today),notices,successes,len(raw)


async def combined_schedule(today,start,end):
    """Programul zilei din surse paralele, fiecare cu deadline scurt.

    6.10.0: înainte sursele erau secvențiale (25s+25s+Pitch), deci un
    furnizor lent bloca tab-ul Program și refresh-ul. Acum fiecare sursă
    are maximum ~8s, în paralel, iar ce e salvat rămâne mereu disponibil.
    """
    notices=[]; sources=[]; source_counts={}

    async def fd_part():
        cached=fd_schedule_cache.get(today)
        if cached and cached[0]>datetime.now(timezone.utc):
            data=cached[1]
        else:
            data=await original_fd_get('/matches',day_api_params(start,end))
            for k,(expiry,_) in list(fd_schedule_cache.items()):
                if expiry<=datetime.now(timezone.utc): fd_schedule_cache.pop(k,None)
            if len(fd_schedule_cache)>=32: fd_schedule_cache.pop(next(iter(fd_schedule_cache)))
            fd_schedule_cache[today]=(datetime.now(timezone.utc)+timedelta(minutes=3),data)
        raw=data.get('matches') if isinstance(data,dict) else None
        if not isinstance(raw,list): raise HTTPException(502,'Format program nevalid.')
        rows=[m for m in raw if isinstance(m,dict) and in_day(m.get('utcDate'),start,end)]
        return rows,{'returned':len(raw),'in_day':len(rows)}

    async def af_part():
        raw=await af_get('/fixtures',{'date':today.isoformat(),'timezone':'Europe/Bucharest'},
                         ttl=300 if today>=day_bounds()[0]-timedelta(days=1) else 3600)
        return raw

    async def pitch_part():
        return await pitch_day_schedule(today,start,end)

    async def highlightly_cups_part():
        # Cupele importante prin Highlightly gratuit, chiar când
        # ligile football-data.org nu joacă azi / AF e suspendat.
        return await free_sources.highlightly_cup_matches(
            sys.modules[__name__], today)

    async def espn_leagues_part():
        # 6.11.26: ligile mari prin ESPN gratuit, fără cheie, implicit
        # activ — pe Vercel cheile din Render nu există, dar programul
        # și pronosticurile zilei trebuie să apară dimineața.
        return await free_sources.espn_league_matches(
            sys.modules[__name__], today)

    async def espn_cups_part():
        # 6.11.19: ESPN gratuit, fără cheie, pentru cupele importante
        # (Highlightly a respins cheia configurată cu HTTP 401).
        return await free_sources.espn_cup_matches(
            sys.modules[__name__], today)

    jobs={}
    if FD_TOKEN: jobs['fd']=asyncio.create_task(fd_part())
    if AF_TOKEN: jobs['af']=asyncio.create_task(af_part())
    if pitch.KEY: jobs['pitch']=asyncio.create_task(pitch_part())
    if HIGHLIGHTLY_API_KEY:
        jobs['highlightly_cups']=asyncio.create_task(highlightly_cups_part())
    jobs['espn_cups']=asyncio.create_task(espn_cups_part())
    jobs['espn_leagues']=asyncio.create_task(espn_leagues_part())
    results={}
    if jobs:
        done,pending=await asyncio.wait(jobs.values(),timeout=25)
        for name,task in jobs.items():
            if task in pending:
                task.cancel(); results[name]=('timeout',None)
            elif task.exception() is not None:
                results[name]=('error',task.exception())
            else:
                results[name]=('ok',task.result())
        if pending:
            await asyncio.gather(*pending,return_exceptions=True)

    rows=[]
    if 'fd' in results:
        state,value=results['fd']
        if state=='ok':
            rows,source_counts['football-data.org']=value
            sources.append('football-data.org')
        else:
            notices.append('football-data.org: date indisponibile')
            logger.warning('FD schedule: %s',state)
    if 'af' in results:
        state,raw=results['af']
        if state=='ok':
            fd_codes={(m.get('competition') or {}).get('code') for m in rows}
            if FD_TOKEN and 'football-data.org' not in sources:
                fd_codes.update({'CL','PL','ELC','PD','SA','BL1','FL1','PPL','DED','BSA','WC','EC'})
            extra=[r for r in raw if af_selected(r.get('league') or {}) and AF_FD_CODES.get((r.get('league') or {}).get('id')) not in fd_codes]
            added=[m for m in af_rows(extra) if in_day(m.get('utcDate'),start,end)]
            rows.extend(added)
            source_counts['API-Football']={'returned':len(raw),'in_day':len(added)}
            sources.append('API-Football')
        else:
            notices.append('API-Football: date indisponibile (verifică cheia, sezonul și limita)')
            logger.warning('AF schedule: %s',state)
    def merge_cup_rows(cup_rows, meta, label, counts_key):
        added=[]
        for row in cup_rows:
            match=highlightly_schedule_match(row)
            if not match or not in_day(match.get('utcDate'),start,end):
                continue
            # Nu dublăm un meci deja adus de altă sursă: aceleași
            # echipe + start apropiat = același meci.
            duplicate=False
            for existing in rows+added:
                if abs((utc(existing.get('utcDate'))-
                        utc(match['utcDate'])).total_seconds())>7200:
                    continue
                if all(free_sources.team_key(
                           sys.modules[__name__],
                           (existing.get(side+'Team') or {}).get('name')) ==
                       free_sources.team_key(
                           sys.modules[__name__],
                           (match.get(side+'Team') or {}).get('name'))
                       for side in ('home','away')):
                    duplicate=True; break
            if not duplicate:
                added.append(match)
        rows.extend(added)
        source_counts[counts_key]={
            'returned':meta.get('returned',0),
            'cups':len(cup_rows),'in_day':len(added),
            'complete':bool(meta.get('complete'))}
        if added or meta.get('complete'):
            sources.append(label)
        return added
    if 'espn_cups' in results:
        state,value=results['espn_cups']
        if state=='ok':
            cup_rows,meta=value
            merge_cup_rows(cup_rows,meta,
                           'ESPN (cupe importante)','ESPN cupe')
            if not meta.get('complete'):
                notices.append('ESPN: programul cupelor poate fi parțial.')
        else:
            notices.append('ESPN (cupe importante): date indisponibile')
            logger.warning('ESPN cups schedule: %s',state)
    if 'espn_leagues' in results:
        state,value=results['espn_leagues']
        if state=='ok':
            league_rows,meta=value
            merge_cup_rows(league_rows,meta,'ESPN (ligi)','ESPN ligi')
            if not meta.get('complete'):
                notices.append('ESPN: programul ligilor poate fi parțial.')
        else:
            notices.append('ESPN (ligi): date indisponibile')
            logger.warning('ESPN leagues schedule: %s',state)
    if 'highlightly_cups' in results:
        state,value=results['highlightly_cups']
        if state=='ok':
            cup_rows,meta=value
            merge_cup_rows(cup_rows,meta,
                           'Highlightly (cupe importante)',
                           'Highlightly cupe')
            if meta.get('http_status') in (401,403):
                source_counts['Highlightly cupe']['http_status']=meta['http_status']
                notices.append('Highlightly: cheia configurată este '
                               'respinsă (HTTP '+str(meta['http_status'])+
                               '); cupele vin gratuit de la ESPN.')
            elif not meta.get('complete'):
                notices.append('Highlightly: programul cupelor poate fi '
                               'parțial (buget gratuit/paginare).')
        else:
            detail = type(value).__name__ if value else state
            status_code = getattr(getattr(value, 'response', None),
                                  'status_code', None)
            if status_code:
                detail += f' HTTP {status_code}'
            notices.append('Highlightly (cupe importante): date '
                           f'indisponibile ({detail})')
            logger.warning('Highlightly cups schedule: %s %s',
                           state, detail)
    rows=list({m['id']:m for m in rows if type(m.get('id')) is int}.values())
    await asyncio.to_thread(remember_matches,rows)
    context=await asyncio.to_thread(remembered_pitch_matches,today)
    if 'pitch' in results:
        state,value=results['pitch']
        if state=='ok':
            context,pitch_notices,successes,returned=value
            notices.extend(pitch_notices)
            if successes:
                sources.append('PitchAPI')
                source_counts['PitchAPI']={'returned':returned,'in_day':len(supplemental_matches(rows,context))}
        else:
            notices.append('PitchAPI: date indisponibile')
    if FD_TOKEN and not AF_TOKEN and not pitch.KEY:
        notices.append('Europa League și Conference League nu sunt incluse în planul gratuit football-data.org. Configurează PITCHAPI_KEY sau API-Football cu acces la sezonul curent.')
    context=supplemental_matches(rows,context)
    if not sources:
        if not context and not rows:
            saved=await asyncio.to_thread(remembered_matches,today)
            if not saved:
                # 6.11.37: sursa căzută temporar nu mai e eroare vizibilă;
                # ziua rămâne goală cu notificare sinceră și se reîncearcă
                # automat la următoarea actualizare (5 min fără bilet).
                notices.append('Sursele de meciuri nu au răspuns momentan; se reîncearcă automat.')
                sources=['Reîncercare automată']
            else:
                rows=saved; sources=['Istoric salvat']
        else:
            sources=['Istoric salvat PitchAPI']
    return {'matches':rows,'context_matches':context,'sources':sources,'notices':notices,'source_counts':source_counts}

async def competition_history(code, today):
    path=f'/competitions/{code}/matches'
    params={'status':'FINISHED','dateFrom':(today-timedelta(days=HISTORY_DAYS)).isoformat(),'dateTo':today.isoformat()}
    key=cache_key('competition-history-v2:'+hashlib.sha256((FD_TOKEN+'|'+AF_TOKEN).encode()).hexdigest()+path,params)
    cached=await asyncio.to_thread(cache_read,key)
    if isinstance(cached,list): return cached
    try:
        data=await fd_get(path,params)
    except (HTTPException,httpx.HTTPStatusError) as exc:
        status=exc.status_code if isinstance(exc,HTTPException) else exc.response.status_code
        if status not in (400,403) or str(code).startswith('AF_'): raise
        # Some plans reject date filters. Current season is still filtered locally.
        data=await fd_get(path,{'status':'FINISHED'})
    rows=data.get('matches') if isinstance(data,dict) else None
    if not isinstance(rows,list): raise HTTPException(502,'Istoric competiție invalid.')
    rows=[m for m in rows if isinstance(m,dict)]
    await asyncio.to_thread(cache_write,key,rows,1800 if rows else 300)
    return rows


async def team_history(tid,today,national=False):
    days=730 if national else 365
    key=(tid,today,days); now=datetime.now(timezone.utc)
    for k,(expiry,_) in list(fd_history_cache.items()):
        if expiry<=now: fd_history_cache.pop(k,None)
    if key in fd_history_cache: return fd_history_cache[key][1]
    if tid<0:
        rows=af_rows(await af_get('/fixtures',{'team':-tid,'last':40 if national else 25,'timezone':'UTC'},ttl=3600))
        # ID-urile de echipă aparțin unui singur furnizor; niciodată nu amestecăm namespace-urile.
        rows=[m for m in rows if bool((m.get('competition') or {}).get('national'))==national]
    else:
        path=f'/teams/{tid}/matches'
        params={'status':'FINISHED','dateFrom':(today-timedelta(days=days)).isoformat(),'dateTo':today.isoformat(),'limit':40 if national else 25}
        disk_key=cache_key('fd:team:'+hashlib.sha256(FD_TOKEN.encode()).hexdigest()+path,params)
        rows=await asyncio.to_thread(cache_read,disk_key)
        if rows is None:
            try:
                rows=(await original_fd_get(path,params)).get('matches',[])
            except (HTTPException,httpx.HTTPStatusError) as exc:
                status=exc.status_code if isinstance(exc,HTTPException) else exc.response.status_code
                if status not in (400,403): raise
                # Unele planuri refuză intervalul explicit. Datele sunt filtrate local înainte de calcul.
                rows=(await original_fd_get(path,{'status':'FINISHED','limit':40 if national else 25})).get('matches',[])
            await asyncio.to_thread(cache_write,disk_key,rows,3600)
    fd_history_cache[key]=(now+timedelta(hours=1),rows)
    return rows


def utc(value):
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return t.astimezone(timezone.utc) if t.tzinfo else None
    except (AttributeError, ValueError, TypeError):
        return None


def day_bounds(now=None):
    """Intervalul [00:00, 00:00 următoare), în ora României, convertit în UTC."""
    local_day = (now or datetime.now(timezone.utc)).astimezone(LOCAL_TZ).date()
    start = datetime.combine(local_day, datetime.min.time(), tzinfo=LOCAL_TZ)
    end = datetime.combine(local_day + timedelta(days=1), datetime.min.time(), tzinfo=LOCAL_TZ)
    return local_day, start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def in_day(value, start, end):
    stamp = utc(value)
    return stamp is not None and start <= stamp < end


def day_api_params(start, end):
    # Cerem intervalul UTC suficient de larg, apoi filtrăm exact după ora României.
    return {"dateFrom": start.date().isoformat(),
            "dateTo": (end.date() + timedelta(days=1)).isoformat()}


def team_id(match, side):
    return (match.get(side + "Team") or {}).get("id")


def regulation_score(match):
    score = match.get("score") or {}
    result = (score.get("regularTime") if score.get("duration") in
              ("EXTRA_TIME", "PENALTY_SHOOTOUT") else score.get("fullTime")) or {}
    h, a = result.get("home"), result.get("away")
    if type(h) is int and type(a) is int and h >= 0 and a >= 0:
        return h, a
    return None


def historical_games(matches, cutoff, history_days=HISTORY_DAYS, half_life=HALF_LIFE_DAYS):
    games = []
    seen = set()
    for m in matches:
        t = utc(m.get("utcDate"))
        h, a = team_id(m, "home"), team_id(m, "away")
        score = regulation_score(m)
        mid = m.get("id")
        if (m.get("status") != "FINISHED" or not t or t >= cutoff
                or not h or not a or h == a or not score or mid is None or mid in seen):
            continue
        age = (cutoff - t).total_seconds() / 86400
        if age > history_days:
            continue
        seen.add(mid)
        games.append((t, h, a, *score, 2 ** (-age / half_life)))
    return sorted(games)


def fit_strengths(games):
    # Poisson multiplicativ regularizat, cu forțe atac/apărare ajustate după adversar.
    # Ponderile temporale oferă mai multă importanță formei recente.
    if len(games) < 25:
        return None
    teams = {g[1] for g in games} | {g[2] for g in games}
    w = sum(g[5] for g in games)
    base_h = (sum(g[3]*g[5] for g in games) + 1.4*10)/(w+10)
    base_a = (sum(g[4]*g[5] for g in games) + 1.1*10)/(w+10)
    attack, defence = dict.fromkeys(teams, 1.0), dict.fromkeys(teams, 1.0)
    prior = 6.0
    for _ in range(35):
        an, ad = dict.fromkeys(teams, prior), dict.fromkeys(teams, prior)
        dn, dd = dict.fromkeys(teams, prior), dict.fromkeys(teams, prior)
        for _, h, a, hg, ag, wt in games:
            an[h] += wt*hg; ad[h] += wt*base_h*defence[a]
            an[a] += wt*ag; ad[a] += wt*base_a*defence[h]
            dn[h] += wt*ag; dd[h] += wt*base_a*attack[a]
            dn[a] += wt*hg; dd[a] += wt*base_h*attack[h]
        attack = {t: 0.5*attack[t]+0.5*an[t]/ad[t] for t in teams}
        defence = {t: 0.5*defence[t]+0.5*dn[t]/dd[t] for t in teams}
    def rates(h, a):
        return (max(.15,min(4.5,base_h*attack.get(h,1.0)*defence.get(a,1.0))),
                max(.15,min(4.5,base_a*attack.get(a,1.0)*defence.get(h,1.0))))
    # Estimare regularizată a corecției Dixon–Coles pe scoruri observate.
    # Nu este o validare out-of-sample; parametrul rămâne deliberat conservator.
    observations = [(hg, ag, *rates(h,a), wt) for _,h,a,hg,ag,wt in games
                    if hg <= 1 and ag <= 1]
    candidates = [i/100 for i in range(-10, 11)]
    def objective(rho):
        factors = [(dc_factor(hg,ag,lh,la,rho),wt) for hg,ag,lh,la,wt in observations]
        if any(f <= 0 for f,_ in factors):
            return -math.inf
        return sum(wt*math.log(f) for f,wt in factors) - 25*rho*rho
    rho = max(candidates, key=objective)
    return rates, rho, teams


def dc_factor(i,j,lh,la,rho):
    if (i,j)==(0,0): return 1-lh*la*rho
    if (i,j)==(0,1): return 1+lh*rho
    if (i,j)==(1,0): return 1+la*rho
    if (i,j)==(1,1): return 1-rho
    return 1.0


def score_distribution(lh, la, rho):
    # Distribuția exactă discretizată; 0–20 goluri per echipă, apoi normalizare.
    # Se limitează rho pentru a garanta ponderi pozitive.
    rho = max(-0.99/max(lh,la), min(rho, .99/(lh*la), .99))
    def poisson(lam):
        p = [math.exp(-lam)]
        for k in range(1,21): p.append(p[-1]*lam/k)
        return p
    ph, pa = poisson(lh), poisson(la)
    scores = {(i,j): x*y*dc_factor(i,j,lh,la,rho)
              for i,x in enumerate(ph) for j,y in enumerate(pa)}
    total = sum(scores.values())
    return {k:v/total for k,v in scores.items()}


def probabilities(scores):
    p1 = sum(v for (i,j),v in scores.items() if i>j)
    px = sum(v for (i,j),v in scores.items() if i==j)
    p2 = sum(v for (i,j),v in scores.items() if i<j)
    o15 = sum(v for (i,j),v in scores.items() if i+j>=2)
    o25 = sum(v for (i,j),v in scores.items() if i+j>=3)
    btts = sum(v for (i,j),v in scores.items() if i>0 and j>0)
    return {"1":p1,"X":px,"2":p2,"1X":p1+px,"X2":px+p2,"12":p1+p2,
            "Over 1.5":o15,"Over 2.5":o25,"Under 2.5":1-o25,
            "BTTS Yes":btts,"BTTS No":1-btts}


def simulate(scores, seed):
    # Monte Carlo 10.000 de scoruri; procentele afișate provin din distribuția exactă,
    # nu din eșantionul aleatoriu. Simularea este un rezumat de scenarii.
    rng = random.Random(seed)
    keys, cdf, acc = list(scores), [], 0.0
    for v in scores.values():
        acc += v; cdf.append(acc)
    cdf[-1] = 1.0
    outcomes = defaultdict(int)
    for _ in range(10000): outcomes[keys[bisect_left(cdf,rng.random())]] += 1
    return max(outcomes, key=outcomes.get)


def team_form(games, tid):
    rows = [g for g in games if tid in g[1:3]]
    form = []
    for _,h,a,hg,ag,_ in rows[-5:]:
        gf,ga = (hg,ag) if tid==h else (ag,hg)
        form.append("V" if gf>ga else "E" if gf==ga else "Î")
    return rows, "".join(form) or "n/d"


def choose_picks(match, games, fit, weather_note="Meteo: indisponibilă", mixed=False, national=False, recent_fit=None, rejection=None, cup=False, history_label=None):
    def reject(reason):
        if rejection is not None: rejection.append(reason)
        return []
    # Selectivitate, nu promisiune de acuratețe. Fără cote sau ajustări inventate.
    # 6.11.18: cupele importante sunt admise doar explicit (cup=True),
    # cu istoric din liga internă a aceleiași țări, aceleași praguri.
    comp = match.get("competition") or {}
    comp_type = str(comp.get("type", "")).casefold()
    if mixed or national or match.get("neutralVenue") is True or (
            comp_type not in ("league", "league competition")
            and not (cup and comp_type in ("cup", "cup competition"))):
        return reject('competiție sau istoric mixt exclus')
    if not fit or len(games) < MIN_COMPETITION_MATCHES:
        return reject('istoric insuficient în competiție')
    h, a = team_id(match, "home"), team_id(match, "away")
    rates, rho, teams = fit
    if h not in teams or a not in teams:
        return reject('echipe fără rating')
    home_rows, hform = team_form(games, h)
    away_rows, aform = team_form(games, a)
    if min(len(home_rows), len(away_rows)) < MIN_TEAM_MATCHES:
        return reject('istoric insuficient per echipă')
    if min(sum(g[1] == h for g in home_rows), sum(g[2] == a for g in away_rows)) < MIN_VENUE_MATCHES:
        return reject('istoric insuficient acasă/deplasare')
    kickoff = utc(match.get("utcDate"))
    if not kickoff:
        return reject('ora meciului lipsește')
    rest = [(kickoff-r[-1][0]).total_seconds()/86400 for r in (home_rows, away_rows)]
    if min(rest) < 2 or max(rest) > MAX_RECENCY_DAYS:
        return reject('repaus sau vechime istoric')
    # A doua fereastră temporală este un test de sensibilitate, nu un model independent.
    if not recent_fit or h not in recent_fit[2] or a not in recent_fit[2]:
        return reject('model recent indisponibil')
    recent_games = [g for g in games if (kickoff-g[0]).total_seconds()/86400 <= 90]
    if min(len(team_form(recent_games,t)[0]) for t in (h,a)) < 8:
        return reject('istoric recent insuficient')
    lh, la = rates(h,a)
    rl, ra = recent_fit[0](h,a)
    probs = euro_model.extended_probabilities(sys.modules[__name__],score_distribution(lh,la,rho))
    recent_probs = euro_model.extended_probabilities(sys.modules[__name__],score_distribution(rl,ra,recent_fit[1]))
    # Variații deliberate ale ratelor de goluri: ±15%, inclusiv scenarii adverse.
    # Minimul scenariilor NU este un interval statistic de încredere.
    scenarios = [euro_model.extended_probabilities(sys.modules[__name__],score_distribution(lh*x,la*y,rho))
                 for x in (.85,1.,1.15) for y in (.85,1.,1.15)]
    markets = [("1X2",("1","2")),("Double chance",("1X","X2","12")),
               ("Over/Under",("Over 1.5","Over 2.5","Under 2.5","Under 3.5")),
               ("BTTS",("BTTS Yes","BTTS No")), ("Home goals",("Home Over 0.5",)), ("Away goals",("Away Over 0.5",))]
    candidates = []
    for market, selections in markets:
        for selection in selections:
            nominal = probs[selection]
            worst = min(recent_probs[selection], *(p[selection] for p in scenarios))
            if nominal < MIN_PROBABILITY or worst < MIN_STRESS_PROBABILITY:
                continue
            rationale = (f"Model 4.4.0 selectiv: Poisson + Dixon–Coles; estimare nominală {nominal:.1%}; "
                         f"fereastră recentă {recent_probs[selection]:.1%}; minim în scenariile testate {worst:.1%} "
                         f"(nu limită statistică). Goluri estimate {lh:.2f}–{la:.2f}; "
                         f"{len(games)} rezultate din {history_label or 'competiție'}; echipe {len(home_rows)}/{len(away_rows)}; "
                         f"formă {hform}/{aform}; repaus {rest[0]:.1f}/{rest[1]:.1f} zile. "
                         f"{weather_note}. Loturi, accidentări și xG nu sunt ajustări validate; probabilități experimentale."
                         + (" Cupă importantă: istoricul e din liga internă, rotația lotului rămâne un risc necuantificat."
                            if cup else ""))
            candidates.append((worst, nominal, dict(market=market,selection=selection,
                               probability=round(nominal,4),confidence="HIGH" if nominal>=0.85 else "MEDIUM",rationale=rationale)))
    if not candidates: return reject('probabilitate sub pragul selectiv')
    candidates.sort(key=lambda x:(x[1],x[0]),reverse=True)  # cele mai mari procente intai
    selected=[]; families=set()
    for _,_,pick in candidates:
        family=(pick['market'],pick['selection'].split()[0] if pick['market']=='Over/Under' else '')
        if family in families: continue
        families.add(family); selected.append(pick)
    return sorted(selected,key=lambda p:-p['probability'])[:MAX_PICKS]


async def weather_for_match(match):
    venue = match.get("venue")
    # Nu presupunem stadionul sau orașul dacă lipsesc coordonatele verificate.
    coords = VENUE_COORDS.get(venue) if isinstance(venue,str) else None
    if not isinstance(coords,(list,tuple)) or len(coords)!=2:
        return "Meteo: coordonate stadion indisponibile"
    try:
        lat,lon=map(float,coords)
        if not (-90<=lat<=90 and -180<=lon<=180): raise ValueError()
        kickoff=utc(match.get("utcDate"))
        hour=kickoff.replace(minute=0,second=0,microsecond=0).strftime("%Y-%m-%dT%H:%M")
        params=dict(latitude=lat,longitude=lon,timezone="GMT",forecast_days=3,
                    hourly="temperature_2m,precipitation,wind_speed_10m")
        async with httpx.AsyncClient(timeout=6) as client:
            r=await client.get("https://api.open-meteo.com/v1/forecast",params=params)
            r.raise_for_status()
        data=r.json()["hourly"]; i=data["time"].index(hour)
        temp,rain,wind=(data[k][i] for k in ("temperature_2m","precipitation","wind_speed_10m"))
        if any(x is None for x in (temp,rain,wind)): raise ValueError()
        return f"Meteo Open-Meteo: {temp}°C, precipitații {rain} mm, vânt {wind} km/h"
    except Exception:
        return "Meteo: prognoză indisponibilă"


@app.head("/")
@app.get("/")
def home():
    return FileResponse(APP_DIR / "static" / "index.html", headers={"Cache-Control":"no-cache, must-revalidate"})

@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return FileResponse(APP_DIR / "static" / "sw.js", media_type="application/javascript", headers={"Cache-Control":"no-cache"})

@app.get("/robots.txt", include_in_schema=False)
def robots():
    return Response("User-agent: *\nAllow: /\nDisallow: /api/\n", media_type="text/plain")


async def _saved_schedule_payload():
    today,start,end=day_bounds()
    saved=await asyncio.to_thread(remembered_matches,today)
    context=supplemental_matches(saved,await asyncio.to_thread(remembered_pitch_matches,today))
    return {'matches':saved+context,'context_matches':context,'count':len(saved)+len(context),
            'local_date':today.isoformat(),'source':'Istoric salvat',
            'notices':['Se afișează programul salvat; sursele se verifică în fundal.'],
            'updated_at':datetime.now(timezone.utc).isoformat()}

_health_cache = {'at': 0.0, 'payload': None}

@app.get("/api/health")
async def health():
    now = asyncio.get_running_loop().time()
    if _health_cache['payload'] and now - _health_cache['at'] < 10:
        out = dict(_health_cache['payload'])
        out['refresh_in_progress'] = refresh_lock.locked()
        out['now'] = datetime.now(timezone.utc).isoformat()
        return out
    def _counts():
        with db() as con:
            return (con.execute('SELECT COUNT(*) AS n FROM predictions').fetchone()['n'],
                    con.execute('SELECT COUNT(*) AS n FROM daily_tickets').fetchone()['n'],
                    con.execute('SELECT COUNT(*) AS n FROM euro_predictions').fetchone()['n'])
    counts, tickets, euro_count = await asyncio.to_thread(_counts)
    quota = await asyncio.to_thread(free_sources.quota, sys.modules[__name__])
    diagnostics = {
        'fdco_history': free_sources.fdco_status(sys.modules[__name__]),
        'crests_available': await asyncio.to_thread(_crest_count_sync),
        'payload_versions': await asyncio.to_thread(
            _payload_versions_sync),
    }
    out = {"ok":True,"version":APP_VERSION,"model_version":MODEL_VERSION,"football_data_configured":bool(FD_TOKEN), "api_football_configured":bool(AF_TOKEN), "odds_api_configured":bool(ODDS_API_KEY), "pitchapi_configured":bool(pitch.KEY), **free_sources.configured(sys.modules[__name__]), "free_sources_quota":quota,
            "last_settlement":last_settlement,"settle_interval_seconds":SETTLE_INTERVAL,
            "today_ticket": not today_ticket_missing(day_bounds()[0]), "saved_predictions":counts,"saved_euro_predictions":euro_count,"saved_tickets":tickets,"db": "postgresql" if DATABASE_URL else "sqlite", "db_fallback": bool(DB_FALLBACK_REASON), "db_fallback_reason": DB_FALLBACK_REASON, "storage_note": "PostgreSQL configurat" if DATABASE_URL else "SQLite: pe Render Free istoricul se poate pierde.", "now":datetime.now(timezone.utc).isoformat(),
            "local_date":day_bounds()[0].isoformat(), "refresh_in_progress":refresh_lock.locked(),
            "min_probability":MIN_PROBABILITY,"min_stress_probability":MIN_STRESS_PROBABILITY,"min_team_matches":MIN_TEAM_MATCHES,
            "admin_refresh_configured":bool(ADMIN_TOKEN),"public_refresh_interval_seconds":PUBLIC_REFRESH_INTERVAL,"diagnostics":diagnostics}
    _health_cache.update(at=now, payload=dict(out))
    return out

def _euro_predictions_sync(day: Optional[date]=None):
    selected=day or day_bounds()[0]
    last=latest_refresh(selected)
    detail=(last or {}).get('details',{}).get('euro',{})
    rows=euro_model.rows(sys.modules[__name__],selected)
    variants=[]
    for row in rows:
        for v in row.get('variants') or []:
            for k in ('match_id','kickoff','home_team','away_team','competition'):
                v.setdefault(k,row.get(k))
            variants.append(v)
    if variants:
        attach_cached_signals(variants)
    return {"day":selected.isoformat(),"predictions":rows,"model_version":euro_model.VERSION,"running":refresh_lock.locked(),"diagnostics":detail}


def _saved_count(sql,params=()):
    try:
        with db() as con:
            return con.execute(sql,params).fetchone()[0]
    except Exception:
        return 0

def _saved_today_pick_matches():
    today,start,end=day_bounds()
    picks=todays_standings_picks(start,end) if 'todays_standings_picks' in globals() else {}
    out=[dict(v) for v in picks.values()]
    try:
        for p in euro_context.picks(sys.modules[__name__],today).values():
            item={k:p[k] for k in ('home_team','away_team','kickoff','competition')}
            if item not in [{k:x.get(k) for k in item} for x in out]:
                out.append(item)
    except Exception:
        pass
    return out

@app.get("/api/euro/predictions")
async def euro_predictions(day: Optional[date]=None):
    # 6.10.5: citire instantă din payload precalculat; construcția
    # (interogări DB + decorare) rulează în fundal, nu la cerere.
    selected=day or day_bounds()[0]
    async def builder():
        payload=await asyncio.to_thread(_euro_predictions_sync,selected)
        await asyncio.to_thread(_payload_store_sync,
                                f'euro:{selected.isoformat()}',
                                payload,selected)
    return await precomputed_response(
        f'euro:{selected.isoformat()}', builder,
        {'day':selected.isoformat(),'predictions':[],
         'model_version':euro_model.VERSION,'running':True,
         'diagnostics':{}}, ttl=300)


async def _matches_producer(date_from: Optional[str]=None, date_to: Optional[str]=None):
    today, start, end = day_bounds()
    if date_from or date_to:
        # Păstrăm compatibilitatea endpointului istoric existent.
        if FD_TOKEN:
            data=await original_fd_get('/matches',{'dateFrom':date_from or today.isoformat(),'dateTo':date_to or (today+timedelta(days=1)).isoformat()})
            return {'matches':data.get('matches',[]),'count':len(data.get('matches',[])),'source':'football-data.org','local_date':today.isoformat()}
        raise HTTPException(400,'Intervalele personalizate necesită football-data.org.')
    try:
        data=await combined_schedule(today,start,end)
    except HTTPException:
        saved=remembered_matches(today)
        if not saved and not remembered_pitch_matches(today): raise
        data={'matches':saved,'context_matches':supplemental_matches(saved,remembered_pitch_matches(today)),'sources':['Istoric salvat'],'notices':['Furnizor indisponibil; programul salvat poate fi neactualizat.']}
    if data['notices']:
        live_ids={m['id'] for m in data['matches']}
        missing=[m for m in remembered_matches(today) if m['id'] not in live_ids]
        if missing:
            data['matches']+=missing
            data['notices'].append('Au fost păstrate și meciurile deja salvate; unele stări pot fi neactualizate.')
    context=supplemental_matches(data['matches'],data.get('context_matches',[]))
    return {**data,'matches':data['matches']+context,'count':len(data['matches'])+len(context),'local_date':today.isoformat(),'source':' + '.join(data['sources']),'updated_at':datetime.now(timezone.utc).isoformat()}



@app.get("/api/matches")
async def matches(date_from: Optional[str]=None, date_to: Optional[str]=None):
    today=day_bounds()[0]
    if not date_from and not date_to:
        state = await ensure_today_data()
        if state == 'refreshed':
            saved = await _saved_schedule_payload()
            await asyncio.to_thread(_payload_store_sync,
                                    f'matches:{today.isoformat()}',
                                    saved, today)
            return await _attach_profiles(_tab_decorate(
                saved, datetime.now(timezone.utc).isoformat(), True, False))
    if date_from or date_to:
        return await tab_response('matches',
            {'day':today.isoformat(),'from':date_from or '',
             'to':date_to or ''},120,
            lambda: _matches_producer(date_from,date_to),
            _saved_schedule_payload)
    return await precomputed_response(
        f'matches:{today.isoformat()}', _build_matches_payload,
        {'matches':[],'context_matches':[],'count':0,
         'local_date':today.isoformat(),'source':'Date salvate',
         'notices':['Programul salvat se construiește în fundal.'],
         'updated_at':datetime.now(timezone.utc).isoformat()}, ttl=300)


async def _news_producer(team: str):
    # Păstrează endpointul individual compatibil cu integrările existente.
    if not team.strip() or len(team) > 160:
        raise HTTPException(400, "Numele echipei nu este valid.")
    try:
        async with httpx.AsyncClient(timeout=6, follow_redirects=True,
                headers={"User-Agent": "FootballIntelligenceAI/4.3 (RSS reader)",
                         "Accept-Language": "ro-RO,ro;q=0.9"}) as client:
            items = await fetch_team_headlines(client, team.strip(), datetime.now(timezone.utc), limit=10)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Sursa de știri în limba română este indisponibilă.")
    return {"team": team, "items": items, "language": "ro",
            "note": "Articole din presa în limba română. Verifică sursa originală; nu sunt confirmări automate de accidentări."}


@app.get("/api/news")
async def news(team: str):
    return await tab_response('news-team',{'team':team.strip().casefold()},900,
        lambda: _news_producer(team),
        {'team':team,'items':[],'language':'ro'})

def news_team_names(team):
    # Football-data often includes a legal suffix that headlines omit.
    words = team.split()
    suffixes = {"fc", "cf", "afc", "sc", "ac", "sad", "sfc", "f.c.", "c.f."}
    short = words[:]
    while len(short) > 1 and short[-1].casefold() in suffixes:
        short.pop()
    while len(short) > 1 and short[0].casefold() in {"fc", "cf", "afc", "sc", "ac"}:
        short.pop(0)
    return list(dict.fromkeys([team, " ".join(short)]))


def news_normalize(text):
    plain = unicodedata.normalize("NFKD", text.casefold())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(re.findall(r"[^\W_]+", plain, flags=re.UNICODE))


def news_title_matches(title, aliases):
    normalized = " " + news_normalize(title) + " "
    return any(alias and (" " + alias + " ") in normalized
               for alias in (news_normalize(name) for name in aliases))


def todays_news_teams(today_start, today_end):
    # Only current-model forecasts from today's matches, including settled picks.
    # Multiple selections for a match must not create duplicate teams.
    with db() as con:
        rows = con.execute("""SELECT match_id, kickoff, home_team, away_team, competition,
                   MAX(probability) AS max_probability FROM predictions
            WHERE julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
              AND (model_version<>? OR (probability>=? AND confidence IN ('HIGH','MEDIUM')))
              AND status IN ('PENDING','WON','LOST')
            GROUP BY match_id,kickoff,home_team,away_team,competition
            ORDER BY max_probability DESC, kickoff, match_id""",
            (today_start.isoformat(), today_end.isoformat(), MODEL_VERSION, MIN_PROBABILITY)).fetchall()
    teams = {}
    for row in rows:
        fixture = {"home_team": row["home_team"], "away_team": row["away_team"],
                   "kickoff": row["kickoff"], "competition": row["competition"]}
        for name in (row["home_team"], row["away_team"]):
            if not name or not name.strip():
                continue
            teams.setdefault(name, []).append(fixture)
    for p in euro_context.picks(sys.modules[__name__],today_start.astimezone(LOCAL_TZ).date()).values():
        fixture={k:p[k] for k in ("home_team","away_team","kickoff","competition")}
        for name in (p["home_team"],p["away_team"]):
            if fixture not in teams.setdefault(name,[]): teams[name].append(fixture)
    return teams


def romanian_news_source(entry):
    # RSS oferă URL-ul publicației separat de URL-ul Google al articolului.
    try:
        publisher = urlsplit(str((entry.get("source") or {}).get("href") or ""))
        host = (publisher.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if publisher.scheme not in ("http", "https") or not host or publisher.username:
        return False
    return any(host == domain or host.endswith("." + domain) for domain in RO_NEWS_DOMAINS)


def romanian_news_title(headline):
    # Filtru conservator pentru titlurile RSS: dacă limba este incertă, omitem articolul.
    # Nu necesită o bibliotecă nouă și nu traduce titlurile străine.
    words = set(news_normalize(headline).split())
    ro_words = set("""si cu pentru dupa despre dintre dinspre impotriva inainte
        echipa echipe echipei echipelor meci meciul meciuri meciului partida partide
        fotbal fotbalist fotbalistul fotbalisti jucator jucatorul jucatori antrenor
        antrenorul antrenorului accidentat accidentare accidentari suspendat suspendare
        accidentati accidentata suspendati suspendari indisponibil indisponibili indisponibila
        absenta absent absenti absentele absenteaza lipseste lipsesc lipsa leziune leziuni
        recuperare recuperat operat entorsa medical medicale rateaza forfait incert incerti
        titular titulari lotul lotului absente absentii convocat convocati clasament
        clasamentul campionat campionatul etapa etape victorie victorii infrangere
        egal remiza goluri golul marcheaza marcat castigat castiga pierde pierdut
        invins invinge scorul rezultat rezultate urmeaza joaca jocul incepe inceput
        finalul declaratii declarat spune spus anunt anuntat anunta oficiala oficial
        pleaca vine revenire revine transferuri transferul mutare decizie decizia
        schimbari schimbarea veste vestea stire stiri astazi maine aseara ieri
        astazi cine cand unde cum cat cati care fost este sunt eram vor poate
        putea trebuie sau fara fata locul pozitia puncte punctul incredibil
        surpriza duelul confruntarea deplasare gazdele oaspetii terenul primul
        ultimele ultimul noul noua buna mari cel cea cele cei lui
        intrat iesit transmisiune urmarire vedeta vedetele stadionul
        derbyul derbiul meciurile calificare calificat eliminat pregateste
        pregatiri spera vrea doreste reactioneaza reactie reactia jucat
        sezonul sezonului clasice portarul fundasul atacantul mijlocasul
        lovitura lovituri penaltyuri arbitru arbitrul arbitraj""".split())
    en_words = set("""the with against after before will from have has had their
        they this that these those about could would should what when where why
        who how injury injuries injured preview lineup lineups news match matches
        football soccer players player manager coach squad latest updates today
        tomorrow report reports confirmed prediction predictions odds betting
        live coverage highlights standings table goals win wins defeat beaten
        scores score ahead clash expected ruled out signs returns return""".split())
    ro_score = len(words & ro_words)
    en_score = len(words & en_words)
    diacritics = bool(re.search(r"[ăâîșşțţ]", headline, re.IGNORECASE))
    return (diacritics or ro_score >= 1) and not (en_score >= 2 and en_score > ro_score)


async def fetch_team_headlines(client, team, now, limit=NEWS_MAX_PER_TEAM):
    aliases = news_team_names(team)
    quoted = ['"' + name.replace('"', '') + '"' for name in aliases]
    phrase = quoted[0] if len(quoted) == 1 else '(' + ' OR '.join(quoted) + ')'
    params = {"q": f"{phrase} fotbal when:{NEWS_MAX_AGE_DAYS}d",
              "hl": "ro", "gl": "RO", "ceid": "RO:ro"}
    response = await client.get("https://news.google.com/rss/search", params=params)
    response.raise_for_status()
    feed = feedparser.parse(response.content)
    if not feed.entries and (getattr(feed, "bozo", False) or not getattr(feed, "version", "")):
        raise ValueError("Invalid RSS response")
    cutoff = now - timedelta(days=NEWS_MAX_AGE_DAYS)
    items, seen_urls, seen_titles = [], set(), set()
    for entry in feed.entries:
        title = str(entry.get("title") or "").strip()
        link = str(entry.get("link") or "").strip()
        source = str((entry.get("source") or {}).get("title") or "").strip()
        # Google RSS appends the publisher to the headline. Do not match on publisher alone.
        headline = title.removesuffix(" - " + source) if source else title
        # Nu afișăm articole străine sau titluri a căror limbă nu poate fi identificată.
        language = str(entry.get("language") or "").lower().replace("_", "-")
        if language and language.split("-")[0] not in ("ro", "ron", "rum"):
            continue
        if (not title or not news_title_matches(headline, aliases)
                or not romanian_news_source(entry) or not romanian_news_title(headline)):
            continue
        try:
            parsed_link = urlsplit(link)
            if parsed_link.scheme != "https" or not parsed_link.hostname or parsed_link.username:
                continue
            parsed_time = entry.get("published_parsed")
            if not parsed_time:
                continue
            published = datetime(*parsed_time[:6], tzinfo=timezone.utc)
        except (ValueError, TypeError, OverflowError):
            continue
        if not cutoff <= published <= now:
            continue
        key = news_normalize(headline)
        if link in seen_urls or key in seen_titles:
            continue
        seen_urls.add(link)
        seen_titles.add(key)
        items.append({"title": headline, "url": link, "source": source or "Google News",
                      "published": published.isoformat()})
    items.sort(key=lambda item: item["published"], reverse=True)
    return items[:limit]


async def _daily_news_producer():
    today, start, end = day_bounds()
    teams = await asyncio.to_thread(todays_news_teams, start, end)
    if not teams:
        return {"local_date": today.isoformat(), "teams": [], "source": "Google News RSS",
                "updated_at": datetime.now(timezone.utc).isoformat()}
    now = datetime.now(timezone.utc)
    # Expire old data and reuse the per-team results across browser sessions.
    for key in list(news_cache):
        if news_cache[key][0] <= now:
            del news_cache[key]
    missing = [name for name in teams if (today, name) not in news_cache]
    failures = set()
    if missing:
        sem = asyncio.Semaphore(6)
        async with httpx.AsyncClient(timeout=6, follow_redirects=True,
                headers={"User-Agent": "FootballIntelligenceAI/4.3 (RSS reader)",
                         "Accept-Language": "ro-RO,ro;q=0.9"}) as client:
            async def fetch_one(name):
                async with sem:
                    try:
                        items = await fetch_team_headlines(client, name, datetime.now(timezone.utc))
                        news_cache[(today, name)] = (datetime.now(timezone.utc) +
                            timedelta(seconds=NEWS_CACHE_SECONDS), items)
                    except Exception as exc:
                        failures.add(name)
                        logger.warning("News RSS %s: %s", name, exc)
            jobs={asyncio.create_task(fetch_one(name)):name for name in missing}
            done,pending=await asyncio.wait(jobs,timeout=8)
            for task in pending:
                failures.add(jobs[task]);task.cancel()
            if pending:await asyncio.gather(*pending,return_exceptions=True)
    groups = [{"team": name, "matches": fixtures,
               "items": news_cache.get((today, name), (None, []))[1],
               "error": name in failures} for name, fixtures in teams.items()]
    return {"local_date": today.isoformat(), "teams": groups, "source": "Google News RSS",
            "updated_at": datetime.now(timezone.utc).isoformat()}



@app.get("/api/news/today")
async def daily_news():
    today=day_bounds()[0]
    def _news_fallback():
        _,start,end=day_bounds()
        teams=todays_news_teams(start,end)
        return {'local_date':today.isoformat(),
                'teams':[{'team':n,'matches':f,'items':[],'error':True}
                         for n,f in teams.items()],
                'source':'Google News RSS',
                'updated_at':datetime.now(timezone.utc).isoformat()}
    return await tab_response('news-today',{'day':today.isoformat()},900,
        _daily_news_producer, lambda: asyncio.to_thread(_news_fallback),
        validate=lambda d:isinstance(d,dict) and isinstance(d.get('teams'),list)
            and 'updated_at' in d
            and (bool(d['teams']) or not _saved_today_pick_matches()))

def todays_standings_picks(start, end):
    # Aceleași criterii ca pentru știrile zilei; și pronosticurile deja evaluate.
    with db() as con:
        rows = con.execute("""SELECT match_id, kickoff, home_team, away_team, competition,
                   MAX(probability) AS max_probability FROM predictions
            WHERE julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
              AND (model_version<>? OR (probability>=? AND confidence IN ('HIGH','MEDIUM')))
              AND status IN ('PENDING','WON','LOST')
            GROUP BY match_id,kickoff,home_team,away_team,competition
            ORDER BY max_probability DESC,kickoff,match_id""",
            (start.isoformat(), end.isoformat(), MODEL_VERSION, MIN_PROBABILITY)).fetchall()
    return {r["match_id"]: dict(r) for r in rows}


def standings_error(exc):
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    if isinstance(exc, httpx.HTTPStatusError):
        if exc.response.status_code == 404:
            return "Competiția nu are clasament disponibil prin API."
        return f"Sursa clasamentelor a răspuns cu eroarea HTTP {exc.response.status_code}."
    return "Datele nu au putut fi preluate momentan. Încearcă din nou."


def standings_tables(data, target_ids):
    tables, found = [], set()
    for standing in data.get("standings", []):
        if standing.get("type") != "TOTAL":
            continue
        rows = []
        for entry in standing.get("table", []):
            team = entry.get("team") or {}
            tid = team.get("id")
            if tid is None:
                continue
            highlighted = tid in target_ids
            row = {key: entry.get(key) for key in (
                "position", "playedGames", "won", "draw", "lost", "goalsFor",
                "goalsAgainst", "goalDifference", "points")}
            rows.append({**row, "team_id": tid, "team": team.get("name") or team.get("shortName") or str(tid),
                         "crest": _crest_url(team.get("crest") or team.get("logo")),
                         "highlighted": highlighted})
        # În competițiile cu grupe, afișăm numai grupele echipelor cu pronosticuri.
        highlighted_ids = {r["team_id"] for r in rows if r["highlighted"]}
        if not highlighted_ids:
            continue
        found.update(highlighted_ids)
        rows.sort(key=lambda r: r["position"] if type(r["position"]) is int else 9999)
        tables.append({"group": standing.get("group"), "stage": standing.get("stage"), "rows": rows})
    return tables, found


async def _daily_standings_producer():
    today, start, end = day_bounds()
    picks = await asyncio.to_thread(todays_standings_picks, start, end)
    result = {"local_date": today.isoformat(), "source": "football-data.org / API-Football",
              "competitions": [], "unresolved_matches": [], "match_count": len(picks)}
    try:
        european=await asyncio.wait_for(
            euro_context.standings(sys.modules[__name__],today,start,end),timeout=10)
    except Exception:
        european=[]
    result["competitions"].extend(european)
    result["match_count"]+=sum(len(g["matches"]) for g in european)
    if not picks:
        return {**result, "updated_at": datetime.now(timezone.utc).isoformat()}
    now = datetime.now(timezone.utc)
    for cache in (standings_cache, standings_fixture_cache):
        for key, value in list(cache.items()):
            if key[0] != today or value[0] <= now:
                del cache[key]
    # Obținem ID-urile echipelor și competițiilor numai pentru meciurile selectate.
    missing = [mid for mid in picks if (today, mid) not in standings_fixture_cache]
    fixture_errors = {}
    for offset in range(0, len(missing), 25):
        batch = missing[offset:offset+25]
        try:
            data = await fd_get("/matches", {"ids": ",".join(map(str, batch))})
            for match in data.get("matches", []):
                if match.get("id") in batch and in_day(match.get("utcDate"), start, end):
                    standings_fixture_cache[(today, match["id"])] = (
                        datetime.now(timezone.utc) + timedelta(seconds=STANDINGS_CACHE_SECONDS), match)
        except Exception as exc:
            logger.warning("Standings match lookup: %s", exc)
            fixture_errors.update({mid: standings_error(exc) for mid in batch})
    groups = {}
    for mid, pick in picks.items():
        match = standings_fixture_cache.get((today, mid), (None, {}))[1]
        competition = match.get("competition") or {}
        cid = competition.get("id")
        home_id, away_id = team_id(match, "home"), team_id(match, "away")
        fixture = {k: pick[k] for k in ("home_team", "away_team", "kickoff", "competition")}
        if not cid or not home_id or not away_id:
            result["unresolved_matches"].append({**fixture, "error": fixture_errors.get(mid,
                "Meciul sau identificatorii echipelor nu sunt disponibili pentru ziua curentă.")})
            continue
        group = groups.setdefault(cid, {"name": competition.get("name") or pick["competition"],
            "code": competition.get("code"), "matches": [], "targets": {}})
        group["matches"].append(fixture)
        group["targets"].update({home_id: pick["home_team"], away_id: pick["away_team"]})
    async def _competition(cid, group):
        out = {"name": group["name"], "code": group["code"], "matches": group["matches"],
               "target_teams": list(group["targets"].values()), "tables": [], "missing_teams": []}
        try:
            key = (today, cid)
            cached = standings_cache.get(key)
            if not cached or cached[0] <= datetime.now(timezone.utc):
                data = await asyncio.wait_for(
                    fd_get(f"/competitions/{group['code'] if cid < 0 else cid}/standings"),
                    timeout=9)
                fetched = datetime.now(timezone.utc)
                cached = (fetched + timedelta(seconds=STANDINGS_CACHE_SECONDS), data, fetched)
                standings_cache[key] = cached
            data, fetched = cached[1], cached[2]
            out["tables"], found = standings_tables(data, set(group["targets"]))
            out["missing_teams"] = [name for tid, name in group["targets"].items() if tid not in found]
            out["fetched_at"] = fetched.isoformat()
            if not out["tables"]:
                out["error"] = "Nu există un clasament general disponibil pentru echipele selectate."
        except Exception as exc:
            logger.warning("Standings competition %s: %s", cid, exc)
            out["error"] = standings_error(exc)
        return out
    if groups:
        result["competitions"].extend(await asyncio.gather(
            *(_competition(cid, group) for cid, group in groups.items())))
    return {**result, "updated_at": datetime.now(timezone.utc).isoformat()}



@app.get("/api/standings/today")
async def daily_standings():
    today=day_bounds()[0]
    def _standings_fallback():
        # 6.10.2: fallback din meciurile salvate, nu placeholder gol.
        _,start,end=day_bounds()
        picks=todays_standings_picks(start,end)
        groups={}
        for pick in picks.values():
            fixture={k:pick[k] for k in
                     ('home_team','away_team','kickoff','competition')}
            group=groups.setdefault(pick['competition'] or 'Competiție',
                {'name':pick['competition'],'code':None,'matches':[],
                 'target_teams':[],'tables':[],
                 'error':'Clasamentul se încarcă în fundal; se afișează '
                         'meciurile salvate.'})
            group['matches'].append(fixture)
            for name in (pick['home_team'],pick['away_team']):
                if name not in group['target_teams']:
                    group['target_teams'].append(name)
        return {'local_date':today.isoformat(),
                'competitions':list(groups.values()),
                'unresolved_matches':[],'match_count':len(picks),
                'source':'Date salvate',
                'updated_at':datetime.now(timezone.utc).isoformat()}
    return await tab_response('standings',{'day':today.isoformat()},900,
        _daily_standings_producer,
        lambda: asyncio.to_thread(_standings_fallback),
        validate=lambda d:isinstance(d,dict)
            and isinstance(d.get('competitions'),list)
            and 'updated_at' in d
            and (bool(d['competitions']) or not _saved_today_pick_matches()))

async def _weather_producer(latitude: float, longitude: float, kickoff: Optional[str]=None):
    params={"latitude":latitude,"longitude":longitude,
            "hourly":"temperature_2m,precipitation_probability,precipitation,wind_speed_10m",
            "forecast_days":1,"timezone":"auto"}
    async with httpx.AsyncClient(timeout=6) as client:
        r=await client.get("https://api.open-meteo.com/v1/forecast",params=params)
        r.raise_for_status()
    data=r.json()
    # Caller should match the kickoff hour to hourly.time; return forecast series, not a guessed match value.
    return {"source":"Open-Meteo","latitude":latitude,"longitude":longitude,
            "hourly":data.get("hourly",{}),"timezone":data.get("timezone"),
            "attribution":"Weather data by Open-Meteo (CC BY 4.0)."}


@app.get("/api/weather")
async def weather(latitude: float, longitude: float, kickoff: Optional[str]=None):
    return await tab_response('weather',
        {'lat':round(latitude,3),'lon':round(longitude,3),'kickoff':kickoff or ''},1800,
        lambda: _weather_producer(latitude,longitude,kickoff),
        {'source':'Open-Meteo','hourly':{}})

def save_forecast(match, picks):
    # Odată publicat, pronosticul nu se retrage și nu se rescrie.
    now = datetime.now(timezone.utc)
    kickoff = utc(match.get("utcDate"))
    if not picks or not kickoff or kickoff <= now or match.get("status") not in ("SCHEDULED","TIMED"):
        return 0
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        existing={(r["market"],r["selection"]) for r in con.execute(
            "SELECT market,selection FROM predictions WHERE match_id=?",(match["id"],))}
        if len(existing)>=MAX_PICKS:
            return 0
        now = datetime.now(timezone.utc)
        if kickoff <= now: return 0
        stamp = now.isoformat()
        added=0
        for pick in sorted(picks,key=lambda x:-x["probability"]):
            if added+len(existing)>=MAX_PICKS: break
            if (pick["market"],pick["selection"]) in existing: continue
            added+=1
            con.execute("""INSERT INTO predictions
                (match_id,kickoff,home_team,away_team,competition,market,selection,
                 probability,confidence,rationale,source_updated,created_at,model_version)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (match["id"],match["utcDate"],match["homeTeam"]["name"],match["awayTeam"]["name"],
                 (match.get("competition") or {}).get("name"),pick["market"],pick["selection"],
                 pick["probability"],pick["confidence"],pick["rationale"],stamp,stamp,MODEL_VERSION))
    return added


def _fit_competition(history,now):
    games=historical_games(history,now)
    return games,fit_strengths(games),fit_strengths(historical_games(history,now,90,35))

def _fit_mixed(history,now,national):
    games=historical_games(history,now,730 if national else 365,180 if national else 100)
    return games,fit_strengths(games)

def _cup_team_id(name):
    return _synthetic_id(
        7_000_000_000_000,
        free_sources.team_key(sys.modules[__name__], name))

def _cup_history(match, info, now):
    """Istoric gratuit pentru o cupă importantă (6.11.19).

    Folosim piramida ligilor interne din aceeași țară
    (football-data.co.uk: prima ligă + divizii inferioare unde există),
    ca echipele mici din cupe să aibă istoric real. Forțele sunt
    estimate în interiorul diviziilor; diferența de nivel ajustează
    conservator ratele de goluri (factor 1,25/divizie, plafonat).
    Fără ligă mapată sau fără echipe în istoric nu inventăm rating:
    meciul rămâne în program, fără pronostic. Întoarce
    (meci_pentru_model, games, fit, recent_fit, etichetă_istoric)."""
    league = (info or {}).get('fdco_league')
    if not league:
        return None, [], None, None, None
    country = (info or {}).get('country')
    pyramid = dict(free_sources.FDCO_PYRAMID.get(country) or
                   [(league, 1)])
    kickoff = utc(match.get('utcDate')) or now
    games = []
    team_level = {}
    for row in free_sources.fdco_results(sys.modules[__name__]):
        level = pyramid.get(row.get('competition'))
        if level is None:
            continue
        try:
            day = datetime.fromisoformat(str(row.get('date'))).replace(
                tzinfo=timezone.utc)
            hg, ag = int(row['home_goals']), int(row['away_goals'])
        except (KeyError, TypeError, ValueError):
            continue
        if day >= kickoff or (kickoff - day).days > 365:
            continue
        home, away = row.get('home'), row.get('away')
        if not home or not away or hg < 0 or ag < 0:
            continue
        age = (kickoff - day).total_seconds() / 86400
        hid, aid = _cup_team_id(home), _cup_team_id(away)
        games.append((day, hid, aid, hg, ag,
                      2 ** (-age / HALF_LIFE_DAYS)))
        # Nivelul curent = divizia celui mai recent meci cunoscut.
        for tid in (hid, aid):
            if tid not in team_level or day > team_level[tid][0]:
                team_level[tid] = (day, level)
    games.sort()
    recent = [(*g[:5], 2 ** (-((kickoff - g[0]).total_seconds() / 86400)
                              / 35))
              for g in games if (kickoff - g[0]).days <= 90]
    levels = {tid: level for tid, (_, level) in team_level.items()}

    def adjusted(fit):
        if not fit:
            return fit
        rates, rho, teams = fit

        def cup_rates(h, a):
            lh, la = rates(h, a)
            diff = levels.get(a, 1) - levels.get(h, 1)
            factor = 1.25 ** max(-3, min(3, diff))
            return (max(.15, min(4.5, lh * factor)),
                    max(.15, min(4.5, la / factor)))

        return cup_rates, rho, teams

    model_match = {**match,
                   'homeTeam': {**(match.get('homeTeam') or {}),
                                'id': _cup_team_id(
                                    (match.get('homeTeam') or {})
                                    .get('name'))},
                   'awayTeam': {**(match.get('awayTeam') or {}),
                                'id': _cup_team_id(
                                    (match.get('awayTeam') or {})
                                    .get('name'))}}
    leagues_label = ' + '.join(pyramid)
    return (model_match, games, adjusted(fit_strengths(games)),
            adjusted(fit_strengths(recent)),
            f'ligile interne {leagues_label} (football-data.co.uk)')

async def refresh(x_admin_token=None):
    # 6.11.26: ESPN + football-data.co.uk sunt gratuiți, fără cheie,
    # implicit activi; actualizarea nu mai cere furnizor configurat.
    if refresh_lock.locked():
        raise HTTPException(409,"O actualizare este deja în curs.")
    try:
        async with refresh_lock:
            return await asyncio.wait_for(_refresh_once(),
                                          timeout=REFRESH_DEADLINE_SECONDS)
    except (asyncio.TimeoutError, TimeoutError):
        # 6.10.3: niciun pas opțional nu omoară actualizarea. Dacă
        # pronosticurile + biletul zilei există deja, deadline-ul în
        # etapa estimărilor înseamnă amânare, nu eșec.
        try:
            today, day_start, day_end = day_bounds()
            published, _att, euro_saved, ticket_saved = await asyncio.to_thread(
                _refresh_state_sync, today, day_start, day_end)
        except Exception:
            published, euro_saved, ticket_saved = set(), 0, False
        if published and ticket_saved:
            return {'ok': True, 'partial': True,
                    'deferred_note': 'Estimările suplimentare au fost amânate '
                    'pentru următoarea actualizare (server gratuit lent); '
                    'pronosticurile și biletul zilei sunt deja publicate.',
                    'new_predictions': 0, 'settled': 0,
                    'already_published_matches': len(published),
                    'already_attempted_matches': 0, 'deferred_matches': None,
                    'below_threshold_matches': 0, 'skipped_matches': 0,
                    'schedule_total': 0, 'context_only_matches': 0,
                    'euro': {'new': 0, 'insufficient': 0,
                             'already_saved': euro_saved},
                    'competition_errors': [],
                    'local_date': today.isoformat(),
                    'updated_at': datetime.now(timezone.utc).isoformat(),
                    'note': 'Actualizare încheiată cu amânări; datele '
                            'esențiale ale zilei sunt proaspete.'}
        raise HTTPException(503, 'Actualizarea a depășit timpul maxim ('
                            + str(int(REFRESH_DEADLINE_SECONDS))
                            + ' secunde) și a fost oprită. Datele salvate sunt păstrate; poți reîncerca.')
    finally:
        _tab_expire_all()

def _refresh_attempted_key(today):
    return cache_key('refresh-attempted-v61119',
                     {'day': today.isoformat(), 'model': MODEL_VERSION})

def _refresh_state_sync(today, day_start, day_end):
    """Ce e deja făcut azi: meciuri publicate + meciuri deja analizate.

    6.10.2: înainte, fiecare apăsare Actualizează reanaliza toate
    meciurile nepublicate (istoric competiție + fit + vreme per meci),
    deci depășea 6 minute pe serverul gratuit. Acum repetarea sare
    munca deja făcută și rămâne verificare ușoară + decontare.
    """
    with db() as con:
        # 6.11.12: meciurile cu <5 pronosticuri se reanalizeaza pentru
        # completare (maxim 5/meci); cele complete raman neatinse.
        published = {r['match_id'] for r in con.execute(
            "SELECT match_id FROM predictions "
            "WHERE julianday(kickoff)>=julianday(?) "
            "AND julianday(kickoff)<julianday(?) "
            "GROUP BY match_id HAVING COUNT(*)>=?",
            (day_start.isoformat(), day_end.isoformat(), MAX_PICKS))}
        euro_saved = con.execute(
            'SELECT COUNT(*) AS n FROM euro_predictions WHERE local_date=?',
            (today.isoformat(),)).fetchone()['n']
        ticket = con.execute(
            'SELECT local_date FROM daily_tickets WHERE local_date=?',
            (today.isoformat(),)).fetchone()
    attempted = set()
    try:
        marker = cache_read(_refresh_attempted_key(today))
        if isinstance(marker, dict):
            attempted = {int(x) for x in marker.get('ids') or []}
    except Exception:
        attempted = set()
    return published, attempted, euro_saved, bool(ticket)

async def _refresh_once():
    loop = asyncio.get_running_loop()
    started = loop.time()
    # Rezervăm timp pentru jurnal + cote + bilet la final.
    budget_end = started + max(30.0, REFRESH_DEADLINE_SECONDS - 25)
    def remaining():
        return budget_end - loop.time()
    now = datetime.now(timezone.utc)
    today, day_start, day_end = day_bounds(now)
    data = await combined_schedule(today, day_start, day_end)
    settled = await asyncio.to_thread(settle_from_results, data['matches'])
    fixtures = [m for m in data['matches']
                if m.get('status') in ('TIMED', 'SCHEDULED')
                and utc(m.get('utcDate')) and utc(m['utcDate']) > now]
    context = data.get('context_matches', [])
    status_counts = defaultdict(int)
    for m in data['matches'] + context:
        status_counts[str(m.get('status') or 'NECUNOSCUT')] += 1
    published, attempted, euro_saved, ticket_saved = await asyncio.to_thread(
        _refresh_state_sync, today, day_start, day_end)
    essential_ready = bool(published and ticket_saved)
    if essential_ready:
        # Estimările suplimentare sunt opționale: buget strict, restul
        # se amână și actualizarea se încheie cu succes.
        budget_end = min(budget_end,
                         loop.time() + REFRESH_ESSENTIAL_BUDGET_SECONDS)
    already_published = sum(1 for m in fixtures if m.get('id') in published)
    already_attempted = sum(1 for m in fixtures
                            if m.get('id') in attempted
                            and m.get('id') not in published)
    groups = defaultdict(list)
    for m in fixtures:
        if m.get('id') in published or m.get('id') in attempted:
            continue  # deja publicat/analizat azi: fără recalculare
        comp = m.get('competition') or {}
        code = comp.get('code') or comp.get('id')
        if code:
            groups[code].append(m)
    # Cupele importante întâi (6.11.18), apoi startul cel mai apropiat;
    # plafon de siguranță pentru serverul slab, restul se amână clar.
    ordered = sorted(
        groups.items(),
        key=lambda kv: (0 if any(important_cup_match(m) for m in kv[1])
                        else 1,
                        min(str(m.get('utcDate') or '') for m in kv[1])))
    deferred = 0
    max_competitions = (REFRESH_ESSENTIAL_MAX_COMPETITIONS if essential_ready
                        else REFRESH_MAX_COMPETITIONS)
    max_matches = (REFRESH_ESSENTIAL_MAX_MATCHES if essential_ready
                   else REFRESH_MAX_MATCHES)
    if len(ordered) > max_competitions:
        deferred += sum(len(ms) for _, ms in ordered[max_competitions:])
        ordered = ordered[:max_competitions]
    updated = 0; errors = list(data['notices']); below_threshold = 0
    mixed_matches = 0; rejection_counts = defaultdict(int)
    skipped = len(fixtures) - already_published - already_attempted \
        - sum(len(ms) for _, ms in groups.items())
    newly_attempted = set()
    euro = {'new': 0, 'insufficient': 0, 'notices': [],
            'already_saved': euro_saved}
    try:
        pitch_matches = await asyncio.to_thread(remembered_pitch_matches, today)
        await asyncio.to_thread(euro_model.settle, sys.modules[__name__],
                                pitch_matches)
        if euro_saved and ticket_saved:
            # Generarea europeană de azi e deja făcută; nu descărcăm din
            # nou istoricele PitchAPI la fiecare apăsare.
            euro['skipped'] = 'deja generat azi'
        elif remaining() > 20:
            euro = await asyncio.wait_for(
                euro_model.generate(sys.modules[__name__], pitch_matches,
                                    today, datetime.now(timezone.utc)),
                timeout=min(25.0 if essential_ready else 40.0,
                            max(5.0, remaining() - 10)))
            errors.extend(euro['notices'])
        else:
            euro['notices'].append(
                'Pronosticuri europene amânate: timp insuficient în '
                'această actualizare.')
    except Exception:
        logger.exception('European forecasts')
        errors.append('Pronosticuri europene: calcul indisponibil.')
        euro['notices'].append('Calcul indisponibil; verifică logurile Render.')
    # Istoricul gratuit al ligilor interne e necesar modelului de cupă;
    # îl asigurăm o dată, cu deadline, fără să blocăm refresh-ul.
    if any(important_cup_match(m) or m.get('espn_league') for m in fixtures) and remaining() > 15:
        try:
            await asyncio.wait_for(
                free_sources.ensure_fdco_results_async(
                    sys.modules[__name__], force=True),
                timeout=max(5.0, min(60.0, remaining() - 15)))
        except Exception:
            logger.warning('FDCO history for cups unavailable; '
                           'cup matches stay listed without picks.')
    processed = 0
    weather_cache = {}
    for code, matches in ordered:
        await asyncio.sleep(0)  # nu blocăm health/istoric/bilet
        if remaining() < 8 or processed >= max_matches:
            deferred += len(matches)
            continue
        matches = matches[:max_matches - processed]
        # 6.11.18: cupele importante intră în model cu istoricul ligii
        # interne (aceeași țară) și aceleași praguri stricte. Celelalte
        # cupe/naționale rămân excluse; europenele CL/EL/ECL au modelul
        # european separat și nu primesc pronosticuri duplicate aici.
        cup_infos = [important_cup_match(m) or (
            {'fdco_league': m.get('espn_league'),
             'country': m.get('country'), 'espn_league': True}
            if m.get('espn_league') else None) for m in matches]
        if any(cup_infos) and all(
                info and (info.get('espn_league') or str(
                    (m.get('competition') or {}).get('type') or '')
                    .casefold() not in ('league', 'league competition'))
                for m, info in zip(matches, cup_infos)):
            for m, info in zip(matches, cup_infos):
                if remaining() < 5:
                    deferred += 1
                    continue
                processed += 1
                if not info:
                    below_threshold += 1
                    rejection_counts['competiție exclusă de model'] += 1
                    if type(m.get('id')) is int:
                        newly_attempted.add(m['id'])
                    continue
                if european_cup_code(m.get('competition') or {}):
                    # CL/EL/ECL: estimări europene separate, deja în bilet.
                    if type(m.get('id')) is int:
                        newly_attempted.add(m['id'])
                    continue
                try:
                    model_match, games, fit, recent_fit, label = \
                        await asyncio.wait_for(
                            asyncio.to_thread(_cup_history, m, info, now),
                            timeout=max(3.0, min(30.0, remaining())))
                except Exception:
                    deferred += 1
                    continue  # nemarcat: reîncercăm la următorul refresh
                if not model_match or not games:
                    # Fără istoric gratuit verificabil nu inventăm rating.
                    below_threshold += 1
                    rejection_counts[
                        'cupă fără istoric gratuit al ligii interne'] += 1
                    if (games or not info.get('fdco_league')) \
                            and type(m.get('id')) is int:
                        newly_attempted.add(m['id'])
                    continue
                reasons = []
                try:
                    picks = await asyncio.wait_for(
                        asyncio.to_thread(
                            choose_picks, model_match, games, fit,
                            'Meteo: coordonate stadion indisponibile',
                            recent_fit=recent_fit, rejection=reasons,
                            cup=not info.get('espn_league'),
                            history_label=label),
                        timeout=max(2.0, min(4.0 if essential_ready
                                             else 25.0, remaining())))
                except Exception:
                    deferred += 1
                    continue
                if not picks:
                    below_threshold += 1
                    for reason in reasons:
                        rejection_counts[reason] += 1
                updated += await asyncio.to_thread(save_forecast, m, picks)
                if type(m.get('id')) is int:
                    newly_attempted.add(m['id'])
            continue
        if all(str((m.get('competition') or {}).get('type') or '').casefold()
               not in ('league', 'league competition') for m in matches):
            below_threshold += len(matches)
            rejection_counts['competiție exclusă de model'] += len(matches)
            newly_attempted.update(m['id'] for m in matches
                                   if type(m.get('id')) is int)
            processed += len(matches)
            continue
        history = []; history_failed = False
        try:
            history = await asyncio.wait_for(
                competition_history(code, today),
                timeout=max(2.0, min(4.0 if essential_ready else 8.0, remaining())))
        except Exception as exc:
            history_failed = True
            logger.warning('History %s: %s', code, type(exc).__name__)
            errors.append(str(code) + ': istoric competiție indisponibil')
        try:
            games, fit, recent_fit = await asyncio.wait_for(
                asyncio.to_thread(_fit_competition, history, now),
                timeout=max(3.0, min(10.0, remaining())))
        except Exception:
            deferred += len(matches)
            errors.append(str(code) + ': calcul amânat (timp)')
            continue
        for m in matches:
            if remaining() < 5:
                deferred += 1
                continue
            processed += 1
            try:
                h, a = team_id(m, 'home'), team_id(m, 'away')
                comp = m.get('competition') or {}
                n = str(comp.get('name') or '').casefold()
                national = bool(comp.get('national')) or str(code) in {'WC', 'EC', 'UNL', 'CA'} or any(x in n for x in ('nations league', 'european championship', 'world cup qualification', 'world cup qualifiers', 'copa america', 'africa cup of nations'))
                if 'club' in n:
                    national = False
                selected_games, selected_fit = games, fit; mixed = False
                if not h or not a or not (m.get('homeTeam') or {}).get('name') or not (m.get('awayTeam') or {}).get('name'):
                    skipped += 1; continue
                if national or not fit or any(len(team_form(games, t)[0]) < MIN_TEAM_MATCHES for t in (h, a)):
                    try:
                        hh, aa = await asyncio.wait_for(
                            asyncio.gather(team_history(h, today, national),
                                           team_history(a, today, national)),
                            timeout=max(2.0, min(4.0 if essential_ready else 8.0, remaining())))
                        selected_games, selected_fit = await asyncio.to_thread(
                            _fit_mixed, history + hh + aa, now, national)
                        mixed = True
                    except Exception:
                        # Istoricul vechi nu este șters la o eroare temporară.
                        if not fit or any(len(team_form(games, t)[0]) < MIN_TEAM_MATCHES for t in (h, a)):
                            skipped += 1
                            msg = str(code) + ': istoric echipe indisponibil'
                            if msg not in errors:
                                errors.append(msg)
                            continue  # nemarcat: se reîncearcă la următoarea apăsare
                try:
                    await asyncio.to_thread(save_analysis, m, selected_games,
                                            mixed, national, now)
                except Exception as exc:
                    logger.warning('Analysis snapshot: %s', type(exc).__name__)
                if not selected_fit or any(len(team_form(selected_games, t)[0]) < MIN_TEAM_MATCHES for t in (h, a)):
                    skipped += 1
                    if not history_failed and type(m.get('id')) is int:
                        newly_attempted.add(m['id'])
                    continue
                venue = m.get('venue')
                if venue in weather_cache:
                    weather_note = weather_cache[venue]
                elif venue in VENUE_COORDS and remaining() > 25:
                    weather_note = await asyncio.wait_for(
                        weather_for_match(m), timeout=5)
                    weather_cache[venue] = weather_note
                else:
                    weather_note = 'Meteo: coordonate stadion indisponibile'
                reasons = []
                try:
                    picks = await asyncio.wait_for(
                        asyncio.to_thread(
                            choose_picks, m, selected_games, selected_fit,
                            weather_note, mixed=mixed, national=national,
                            recent_fit=recent_fit, rejection=reasons),
                        timeout=max(2.0, min(4.0 if essential_ready else 8.0, remaining())))
                except Exception:
                    deferred += 1
                    if type(m.get('id')) is int:
                        newly_attempted.add(m['id'])
                    continue
                if mixed:
                    mixed_matches += 1
                if not picks:
                    below_threshold += 1
                    for reason in reasons:
                        rejection_counts[reason] += 1
                saved = await asyncio.to_thread(save_forecast, m, picks)
                updated += saved
                if type(m.get('id')) is int:
                    newly_attempted.add(m['id'])
            except Exception:
                skipped += 1
                msg = str(code) + ': eroare la analiza unui meci'
                if msg not in errors:
                    errors.append(msg)
                logger.exception('Refresh match %s', m.get('id'))
    if deferred:
        errors.append(f'{deferred} meciuri amânate pentru următoarea '
                      'actualizare (plafon de timp pe serverul gratuit).')
    if newly_attempted:
        try:
            await asyncio.to_thread(
                cache_write, _refresh_attempted_key(today),
                {'ids': sorted(attempted | newly_attempted),
                 'at': datetime.now(timezone.utc).isoformat()},
                REFRESH_ATTEMPT_TTL)
        except Exception:
            pass
    stamp = datetime.now(timezone.utc).isoformat()
    details = {"euro": euro, "settled": settled, "fixtures": len(fixtures),
               "schedule_total": len(data["matches"]) + len(context),
               "context_only_matches": len(context),
               "schedule_statuses": dict(status_counts),
               "source_counts": data.get("source_counts", {}),
               "new_predictions": updated, "skipped_matches": skipped,
               "competition_errors": errors,
               "below_threshold_matches": below_threshold,
               "mixed_history_matches": mixed_matches,
               "rejection_reasons": dict(rejection_counts),
               "already_published_matches": already_published,
               "already_attempted_matches": already_attempted,
               "deferred_matches": deferred,
               "essential_ready": essential_ready,
               "partial": bool(deferred and essential_ready),
               "deferred_note": ('Estimări suplimentare amânate pentru '
                                 'următoarea actualizare; pronosticurile și '
                                 'biletul zilei sunt deja publicate.'
                                 if deferred and essential_ready else None),
               "light_repeat": bool(already_published or already_attempted)
                               and not ordered,
               "duration_seconds": round(loop.time() - started, 1),
               "sources": data["sources"],
               "min_probability": MIN_PROBABILITY,
               "min_stress_probability": MIN_STRESS_PROBABILITY,
               "min_team_matches": MIN_TEAM_MATCHES,
               "model": MODEL_VERSION, "app_version": APP_VERSION,
               "local_date": today.isoformat()}
    def _log_refresh():
        with db() as con:
            con.execute(
                "INSERT INTO refresh_log(refreshed_at,status,details) "
                "VALUES(?,?,?)",
                (stamp, "PARTIAL" if skipped or errors or euro.get("insufficient")
                 else "EMPTY" if not fixtures and not euro.get("new")
                 and not euro.get("already_saved") else "OK",
                 json.dumps(details)))
    await asyncio.to_thread(_log_refresh)
    try:
        await asyncio.wait_for(asyncio.to_thread(publish_daily_ticket),
                               timeout=10)
    except Exception:
        logger.exception("Daily ticket publication failed")
    try:
        await asyncio.wait_for(ticket_odds.collect(sys.modules[__name__]),
                               timeout=8)
        await asyncio.wait_for(asyncio.to_thread(publish_daily_ticket),
                               timeout=5)
    except Exception:
        logger.warning("Ticket odds enrichment deferred; ticket kept")
    return {"ok": True, **details, "updated_at": stamp,
            "note": "Maximum cinci selecții per meci, cele mai mari procente întâi; 70% nominal, 62% în scenariile testate, minimum 14 meciuri per echipă. Pronosticurile publicate rămân neschimbate."}

def require_admin(token):
    if not ADMIN_TOKEN or not compare_digest((token or "").encode(), ADMIN_TOKEN.encode()):
        raise HTTPException(403, "Configurează ADMIN_TOKEN pe server și introdu tokenul de administrator.")

@app.post("/api/refresh")
async def refresh_endpoint(x_admin_token: Optional[str]=Header(default=None)):
    require_admin(x_admin_token)
    return await refresh()

manual_refresh_task = None
manual_refresh_result = None

def _set_refresh_state(state,message,result=None,error=None,retry_after=0):
    global refresh_state
    now_iso=datetime.now(timezone.utc).isoformat()
    refresh_state={**refresh_state,'state':state,'running':state=='running',
                   'message':message,'result':result,'error':error,
                   'retry_after':retry_after,
                   'finished_at':None if state=='running' else now_iso}
    return dict(refresh_state)

def _refresh_state_payload():
    payload=dict(refresh_state)
    payload['running']=bool(payload.get('running') or refresh_lock.locked()
                            or (manual_refresh_task and not manual_refresh_task.done()))
    if payload['running'] and payload.get('state')!='running':
        payload['state']='running'
        payload['message']='Actualizare în curs pe server.'
    return payload

async def run_manual_refresh():
    global manual_refresh_result
    _set_refresh_state('running','Actualizare în curs. Datele salvate rămân vizibile.')
    succeeded = False
    try:
        manual_refresh_result = await refresh()
        try:
            if not settle_lock.locked():
                settlement = await asyncio.wait_for(settle_pending(), timeout=12)
                manual_refresh_result['settled'] = manual_refresh_result.get('settled',0) + settlement['settled']
        except Exception:
            logger.warning('Manual settlement incomplete; automatic settlement will retry.')
        succeeded = True
        _set_refresh_state('done','Actualizare finalizată.',result=manual_refresh_result)
    except HTTPException as exc:
        log_refresh_failure(exc)
        manual_refresh_result = {'ok':False,'error':str(exc.detail),'updated_at':datetime.now(timezone.utc).isoformat()}
        _set_refresh_state('error','Actualizare nereușită: '+str(exc.detail),result=manual_refresh_result,error=str(exc.detail))
    except Exception as exc:
        logger.exception('Manual refresh failed')
        log_refresh_failure(exc)
        manual_refresh_result = {'ok':False,'error':'Actualizare nereușită. Verifică logurile Render.','updated_at':datetime.now(timezone.utc).isoformat()}
        _set_refresh_state('error','Actualizare nereușită. Datele salvate sunt păstrate; poți reîncerca.',result=manual_refresh_result,error=manual_refresh_result['error'])
    finally:
        # 6.10.2: la succes cotele+biletul sunt deja făcute în refresh;
        # recuperarea rulează doar după eroare/timeout, cu termene scurte.
        if not succeeded:
            try:
                await asyncio.wait_for(ticket_odds.collect(sys.modules[__name__]),timeout=8)
                await asyncio.wait_for(asyncio.to_thread(publish_daily_ticket),timeout=10)
            except Exception:
                logger.exception('Ticket recovery after manual refresh failed')
        if refresh_state.get('state')=='running':
            _set_refresh_state('error','Actualizarea s-a încheiat fără rezultat; datele salvate sunt păstrate.',result=manual_refresh_result,error='Fără rezultat de la actualizare.')
        _tab_expire_all()
        _finished_cache.update(at=0.0, rows=None)
        schedule_precompute(force=True)

def claim_public_refresh(now=None):
    # Limită globală persistentă, inclusiv după restart; rezervare atomică.
    # O rezervare din 6.1.3 mai lungă decât limita nouă este înlocuită.
    now = int(datetime.now(timezone.utc).timestamp()) if now is None else int(now)
    with db() as con:
        cur = con.execute("""INSERT INTO public_refresh_limit(id,next_allowed) VALUES(1,?)
            ON CONFLICT(id) DO UPDATE SET next_allowed=excluded.next_allowed
            WHERE public_refresh_limit.next_allowed<=? OR public_refresh_limit.next_allowed>?""", (now+PUBLIC_REFRESH_INTERVAL, now, now+PUBLIC_REFRESH_INTERVAL))
        if cur.rowcount == 1:
            return 0
        row = con.execute("SELECT next_allowed FROM public_refresh_limit WHERE id=1").fetchone()
        return max(1, row['next_allowed']-now)


def _today_counts_sync():
    today, start, end = day_bounds()
    with db() as con:
        pred = con.execute(
            "SELECT COUNT(*) AS n FROM predictions WHERE "
            "julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)",
            (start.isoformat(), end.isoformat())).fetchone()['n']
        matches = con.execute(
            "SELECT COUNT(*) AS n FROM saved_matches WHERE local_date=?",
            (today.isoformat(),)).fetchone()['n']
    return pred, matches

async def ensure_today_data():
    """6.11.38: pe Vercel SQLite e efemer per instanță; o instanță nouă
    arăta 0 meciuri/pronosticuri/bilet deși refresh-ul manual reușise pe
    altă instanță, iar taskurile de fundal sunt înghețate după răspuns.
    Citirile esențiale (meciuri/pronosticuri/bilet) rulează refresh-ul
    inline, în aceeași cerere, dacă ziua e goală, sau așteaptă refresh-ul
    deja pornit pe aceeași instanță. Returnează 'present'/'refreshed'/
    'empty'; 'empty' după un refresh complet recent = sincer fără
    selecții eligibile, fără reîncercări grele la fiecare citire."""
    async def _wait_for_data(seconds=48):
        waited = 0.0
        while waited < seconds:
            await asyncio.sleep(2); waited += 2
            pred, _m = await asyncio.to_thread(_today_counts_sync)
            if pred: return True
            if not refresh_lock.locked() and waited >= 6:
                return False
        return False
    for _attempt in range(2):
        pred, _m = await asyncio.to_thread(_today_counts_sync)
        if pred: return 'present'
        last = await asyncio.to_thread(latest_refresh)
        if last and last['status'] != 'ERROR':
            stamp = utc(last['updated_at'])
            if stamp and (datetime.now(timezone.utc) - stamp).total_seconds() < 900:
                return 'empty'
        if refresh_lock.locked():
            if await _wait_for_data(): return 'refreshed'
            continue
        retry_after = await asyncio.to_thread(claim_public_refresh)
        if retry_after:
            if await _wait_for_data(): return 'refreshed'
            pred, _m = await asyncio.to_thread(_today_counts_sync)
            return 'refreshed' if pred else 'empty'
        try:
            await refresh()
        except Exception:
            logger.warning('Inline today refresh failed; saved data served')
        pred, _m = await asyncio.to_thread(_today_counts_sync)
        return 'refreshed' if pred else 'empty'
    pred, _m = await asyncio.to_thread(_today_counts_sync)
    return 'refreshed' if pred else 'empty'

@app.post('/api/refresh/start')
async def start_manual_refresh(x_admin_token: Optional[str]=Header(default=None)):
    """6.9.0: răspunde imediat; apăsările repetate întorc aceeași stare."""
    global manual_refresh_task, manual_refresh_result, _refresh_job_counter
    if x_admin_token is not None:
        require_admin(x_admin_token)
    async with refresh_start_lock:
        if refresh_lock.locked() or (manual_refresh_task and not manual_refresh_task.done()):
            return _refresh_state_payload()
        retry_after=0 if x_admin_token is not None else await asyncio.to_thread(claim_public_refresh)
        if retry_after:
            return _set_refresh_state('cached',
                'Datele sunt deja proaspete; recalcularea poate fi pornită din nou în '
                +str(max(1,round(retry_after/60)))+' minute. Se afișează datele salvate.',
                result=manual_refresh_result,retry_after=retry_after)
        manual_refresh_result=None
        _refresh_job_counter+=1
        refresh_state.update({'job_id':_refresh_job_counter,
                              'started_at':datetime.now(timezone.utc).isoformat()})
        _set_refresh_state('running','Actualizare pornită. Datele salvate rămân vizibile.')
        # 6.11.37: pe Vercel taskul de fundal e înghețat/ucis după
        # răspuns (maxDuration 60s) și actualizarea nu se termina.
        # Rulăm inline, în aceeași cerere, cu deadline 50s.
        manual_refresh_task=asyncio.create_task(run_manual_refresh())
        try:
            await asyncio.wait_for(asyncio.shield(manual_refresh_task),
                                   timeout=55)
        except Exception:
            pass
        return _refresh_state_payload()

@app.get('/api/refresh/status')
async def manual_refresh_status():
    # Starea din memorie e instantă; DB doar ca rezervă după restart.
    if refresh_state.get('state')!='idle' or refresh_lock.locked():
        return _refresh_state_payload()
    last=await asyncio.to_thread(latest_refresh)
    if last:
        result={'ok':last['status']!='ERROR',**last['details'],'status':last['status'],'updated_at':last['updated_at']}
        return {'state':'done' if result['ok'] else 'error','running':False,
                'message':'Ultima actualizare înregistrată.','result':result,
                'error':None if result['ok'] else (result.get('error') or 'Ultima actualizare a eșuat.'),
                'retry_after':0,'job_id':None,'started_at':None,'finished_at':last['updated_at']}
    return _refresh_state_payload()

def _predictions_saved_sync(status: Optional[str]=None):
    today, start, end = day_bounds()
    bounds = (start.isoformat(), end.isoformat(), MODEL_VERSION, MIN_PROBABILITY)
    with db() as con:
        if status == "TODAY":
            rows=con.execute("""SELECT * FROM predictions WHERE
                julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
                ORDER BY probability DESC,kickoff DESC,id""",bounds[:2]).fetchall()
        elif status == "PENDING":
            rows=con.execute("""SELECT * FROM predictions WHERE status='PENDING'
                AND julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
                AND (model_version<>? OR (probability>=? AND confidence IN ('HIGH','MEDIUM')))
                ORDER BY probability DESC,kickoff DESC,id""",bounds).fetchall()
        elif status:
            rows=con.execute("SELECT * FROM predictions WHERE status=? ORDER BY probability DESC,kickoff DESC,id",(status,)).fetchall()
        else:
            rows=con.execute("""SELECT * FROM predictions WHERE status!='PENDING'
                OR (julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
                    AND (model_version<>? OR (probability>=? AND confidence IN ('HIGH','MEDIUM'))))
                ORDER BY probability DESC,kickoff DESC,id LIMIT 300""",bounds).fetchall()
    result=[]; counts=defaultdict(int)
    for row in rows:
        if row["status"]=="PENDING":
            if status != "TODAY" and row["model_version"]==MODEL_VERSION and counts[row["match_id"]]>=MAX_PICKS: continue
            counts[row["match_id"]]+=1
        result.append(dict(row))
    # 6.11.5: factorii se calculează din datele salvate pentru toate
    # pronosticurile afișate, inclusiv meciurile începute (contextul
    # folosește strict rezultate dinainte de start).
    return attach_cached_signals(result)

def _attach_analysis_snapshots(result):
    mids = list({p['match_id'] for p in result})
    snapshots = {}
    with db() as con:
        for i in range(0, len(mids), 200):
            batch = mids[i:i+200]
            for table in ('match_analysis', 'match_analysis_extra'):
                for r in con.execute(
                        'SELECT match_id,payload FROM ' + table +
                        ' WHERE match_id IN (' +
                        ','.join('?' for _ in batch) + ')', batch):
                    if table == 'match_analysis_extra' and \
                            analysis_complete(snapshots.get(r['match_id'])):
                        continue
                    try:
                        context = json.loads(r['payload'])
                    except (ValueError, TypeError):
                        continue
                    if isinstance(context, dict) and isinstance(
                            context.get('teams'), list) and all(
                            isinstance(x, dict)
                            for x in context['teams']):
                        snapshots[r['match_id']] = context
    for p in result:
        p['analysis_context'] = snapshots.get(p['match_id'])
    return result


async def _predictions_producer(status: Optional[str]=None):
    today=day_bounds()[0]
    result=await asyncio.to_thread(_predictions_saved_sync,status)
    if status in ("PENDING", "TODAY") and result:
        # 6.11.5: citirile DB sincrone nu mai rulează pe bucla de
        # evenimente (blocau toate taburile pe Postgres lent).
        await asyncio.to_thread(_attach_analysis_snapshots, result)
    if status in ("PENDING", "TODAY") and result:
        # 6.7.0: risc din echipele de start, doar în fereastra de 90 min,
        # în bugetul Highlightly existent; selecțiile nu se schimbă.
        try:
            await asyncio.wait_for(free_sources.annotate_lineup_risk(sys.modules[__name__], result),timeout=10)
        except Exception:
            logger.warning('Lineup risk annotation failed; predictions unchanged.')
        try:
            await asyncio.wait_for(annotate_today_signals(result),timeout=10)
        except Exception:
            logger.warning('Today signals annotation timed out; predictions unchanged.')
    refresh_info = await asyncio.to_thread(latest_refresh, today) \
        if status == "TODAY" else None
    return {"predictions":result, "local_date":today.isoformat(), "refresh":refresh_info, "refresh_in_progress":refresh_lock.locked()}


# --- 6.3.0: valoare vs cotă reală, mișcarea cotelor, variante de bilet ---

@app.get("/api/predictions")
async def predictions(status: Optional[str]=None):
    today = day_bounds()[0]
    if status in ("TODAY", "PENDING", None):
        state = await ensure_today_data()
        if state == 'refreshed':
            await _build_predictions_payload(status)
            entry = _precomp_mem.get(
                f'predictions:{today.isoformat()}:{status or "ALL"}')
            if entry:
                return await _attach_profiles(_tab_decorate(
                    entry[1], entry[0].isoformat(), True, False))
        # 6.11.5: payload precalculat servit instant (chiar vechi,
        # cu reconstrucție în fundal); niciodată producător greu sau
        # fallback greu pe calea citirii.
        key_status = status or "ALL"
        return await precomputed_response(
            f'predictions:{today.isoformat()}:{key_status}',
            lambda: _build_predictions_payload(status),
            {'predictions': [], 'local_date': today.isoformat(),
             'refresh': None, 'refresh_in_progress': True}, ttl=120)
    def _fallback():
        rows = _predictions_saved_sync(status)
        return {'predictions': rows, 'local_date': today.isoformat(),
                'refresh': None,
                'refresh_in_progress': refresh_lock.locked()}
    return await tab_response('predictions',
        {'day': today.isoformat(), 'status': status or ''}, 60,
        lambda: _predictions_producer(status),
        lambda: asyncio.to_thread(_fallback))


def decorate_selection_value(p):
    """Adaugă calibrare + fair_odds/edge/mișcare fără cote inventate.

    fair_odds și edge folosesc probabilitatea calibrată (6.6.0), nu pe
    cea nominală supraestimată în intervalele sub 85%.
    """
    calibration.decorate(p)
    prob = p.get('calibrated_probability')
    if prob and 0 < prob <= 1:
        p['fair_odds'] = round(1/prob, 2)
    odds = p.get('odds')
    try:
        odds = float(odds) if odds is not None else None
    except (TypeError, ValueError):
        odds = None
    if odds and odds > 1 and prob:
        edge = prob*odds - 1
        p['odds'] = odds
        p['last_odds'] = odds
        p.setdefault('first_odds', odds)
        p.setdefault('first_odds_at', p.get('odds_updated_at'))
        p['edge'] = round(edge, 4)
        p['edge_percent'] = round(edge*100, 1)
        p['value_label'] = ('Valoare pozitivă estimată față de cota reală' if edge > 0
                            else 'Fără valoare estimată față de cota reală')
        first = p.get('first_odds')
        try:
            first = float(first) if first is not None else None
        except (TypeError, ValueError):
            first = None
        if first and first > 1 and abs(first-odds) > 1e-9:
            p['odds_movement'] = round(odds-first, 2)
            p['odds_movement_percent'] = round((odds/first-1)*100, 1)
        else:
            p['odds_movement'] = 0.0
            p['odds_movement_percent'] = 0.0
    else:
        p['edge'] = None
        p['edge_percent'] = None
        p['value_label'] = 'Estimativ, fără cotă reală confirmată'
        p.setdefault('first_odds', None)
        p.setdefault('first_odds_at', None)
        p.setdefault('last_odds', None)
        p['odds_movement'] = None
        p['odds_movement_percent'] = None
    decorate_clv(p)
    return p


def _valid_odds(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and 1 < value <= 100 else None


def decorate_clv(p, now=None):
    """Cotă de închidere + CLV (6.7.0), doar din cote reale.

    CLV = cota de la publicare / cota de închidere - 1. Pozitiv înseamnă
    că am prins o cotă mai bună decât cea de la start (am bătut piața).
    Cota de închidere este ultima cotă reală observată înainte de start;
    după start nu se mai actualizează. Fără cotă reală (estimativ) nu
    există CLV — nu se inventează din cota teoretică.
    """
    now = now or datetime.now(timezone.utc)
    kickoff = utc(p.get('kickoff'))
    first = _valid_odds(p.get('first_odds')) or _valid_odds(p.get('odds'))
    closing = _valid_odds(p.get('closing_odds'))
    closing_at = p.get('closing_odds_at')
    updated = utc(p.get('odds_updated_at'))
    last = _valid_odds(p.get('last_odds')) or _valid_odds(p.get('odds'))
    started = bool(kickoff and kickoff <= now)
    if closing is None and last and updated and kickoff and updated < kickoff:
        if started:
            closing, closing_at = last, p.get('odds_updated_at')
        else:
            p['closing_odds_provisional'] = last
            p['closing_odds_provisional_at'] = p.get('odds_updated_at')
    p['closing_odds'] = closing
    p['closing_odds_at'] = closing_at if closing else None
    if first and closing:
        clv = first / closing - 1
        p['clv'] = round(clv, 4)
        p['clv_percent'] = round(clv * 100, 2)
        p['beat_closing'] = clv > 0
        p['clv_label'] = ('A bătut cota de închidere' if clv > 0 else
                          'Cotă de închidere egală cu cea de la publicare' if clv == 0
                          else 'Sub cota de închidere')
    elif first and not started and _valid_odds(p.get('closing_odds_provisional')):
        prov = _valid_odds(p.get('closing_odds_provisional'))
        p['clv'] = None
        p['clv_percent'] = None
        p['beat_closing'] = None
        p['clv_provisional_percent'] = round((first / prov - 1) * 100, 2)
        p['clv_label'] = 'CLV provizoriu, cota de închidere se fixează la start'
    else:
        p['clv'] = None
        p['clv_percent'] = None
        p['beat_closing'] = None
        p['clv_label'] = ('Fără CLV: selecție estimativă, fără cotă reală'
                          if not first else
                          'Fără CLV: nu există cotă reală verificată înainte de start')
    return p


def clv_summary(selections, now=None):
    """Agregat CLV doar pe selecții cu cotă reală de închidere fixată."""
    now = now or datetime.now(timezone.utc)
    rows = []
    estimative = 0
    for p in selections or []:
        item = decorate_clv(dict(p), now)
        if item.get('clv') is not None:
            rows.append(item)
        elif not _valid_odds(item.get('first_odds')) and not _valid_odds(item.get('odds')):
            estimative += 1
    values = sorted(r['clv_percent'] for r in rows)
    median = None
    if values:
        mid = len(values) // 2
        median = values[mid] if len(values) % 2 else round((values[mid-1] + values[mid]) / 2, 2)
    return {
        'count': len(rows),
        'beat_closing': sum(1 for r in rows if r['clv'] > 0),
        'equal_closing': sum(1 for r in rows if r['clv'] == 0),
        'below_closing': sum(1 for r in rows if r['clv'] < 0),
        'beat_rate': round(sum(1 for r in rows if r['clv'] > 0) / len(rows), 4) if rows else None,
        'average_clv_percent': round(sum(values) / len(values), 2) if values else None,
        'median_clv_percent': median,
        'estimative_excluded': estimative,
        'note': ('CLV compară cota reală de la publicare cu ultima cotă reală '
                 'înainte de start. Selecțiile estimative, fără cotă reală, '
                 'sunt excluse — nu se inventează CLV din cota teoretică.'),
    }



async def annotate_today_signals(items):
    """6.8.0: vreme + oboseală pentru selecțiile de azi neîncepute.

    Se calculează la deschidere/actualizare, fără rescrierea selecțiilor
    și fără atingerea istoricului; meciurile începute nu primesc semnale
    noi. Revizuirea biletului rămâne regula 6.6.0.
    """
    now=datetime.now(timezone.utc)
    items=list(items or [])
    pending=[p for p in items if utc(p.get('kickoff')) and utc(p['kickoff'])>now]
    try:
        # 6.11.5: factorii din date salvate și pentru meciurile
        # începute; vremea nouă doar pentru cele neîncepute.
        attach_cached_signals(items)
    except Exception:
        logger.warning('Fatigue signal attach failed; selections unchanged.')
    try:
        await free_sources.annotate_weather(sys.modules[__name__],pending,VENUE_COORDS)
    except Exception:
        logger.warning('Weather annotation failed; selections unchanged.')
    for p in items:
        decorate_selection_value(p) if 'probability' in p else calibration.decorate(p)
    return items

def ticket_variant(name, label, selections, note):
    selections = [decorate_selection_value(dict(x)) for x in selections]
    prob = calibration.combined_probability(selections) or 0.0
    real = [float(x['odds']) for x in selections if x.get('odds')]
    fair = [float(x['fair_odds']) for x in selections if x.get('fair_odds')]
    odds_product = 1.0
    for x in real:
        odds_product *= x
    fair_product = 1.0
    for x in fair:
        fair_product *= x
    return {
        'name': name, 'label': label, 'note': note,
        'selections': selections,
        'probability_product': prob if selections else None,
        'calibrated_probability_product': prob if selections else None,
        'odds_product': round(odds_product, 2) if selections and len(real) == len(selections) else None,
        'theoretical_product': round(fair_product, 2) if selections and len(fair) == len(selections) else None,
        'odds_status': 'REAL' if selections and len(real) == len(selections) else 'ESTIMATIV_FARA_COTA_REALA',
    }


def ticket_variants(pool):
    """Variante transparente: subseturi distincte, ordonate după probabilitate.

    Nu inventează selecții: folosește doar biletul publicat sau candidații
    eligibili deja calculați. Sigur=2, Echilibrat=3, Cotă mare=5 selecții
    (sau mai puține dacă pool-ul este mai mic).
    """
    ranked = sorted((calibration.decorate(dict(x)) for x in (pool or [])), key=lambda x: (-(x.get('calibrated_probability') or 0),-(x.get('calibrated_stress') or 0),-(x.get('probability') or 0),str(x.get('kickoff') or '')))
    distinct, used, pairs = [], set(), set()
    for x in ranked:
        pair = tuple(sorted(canonical_team(x.get(k)) for k in ('home_team', 'away_team')))
        if x.get('match_id') in used or (all(pair) and pair in pairs):
            continue
        used.add(x.get('match_id')); pairs.add(pair); distinct.append(x)
        if len(distinct) >= DAILY_TICKET_MAX:
            break
    if not distinct:
        return [], 'Nu există selecții eligibile astăzi pentru variante de bilet.'
    specs = [('sigur', 'Sigur', 2, 'Cele mai probabile selecții, risc mai mic, cotă totală mai mică.'),
             ('echilibrat', 'Echilibrat', 3, 'Compromis între probabilitate totală și cota totală.'),
             ('cota_mare', 'Cotă mare', 5, 'Mai multe selecții: cotă totală mai mare, probabilitate totală mai mică.')]
    variants, seen_sizes = [], set()
    for name, label, size, note in specs:
        take = min(size, len(distinct))
        if take in seen_sizes:
            continue
        seen_sizes.add(take)
        variants.append(ticket_variant(name, label, distinct[:take], note))
    return variants, 'Variante derivate din selecțiile existente, ordonate după probabilitatea calibrată și scenariul advers; nu sunt bilete publicate separat și nu garantează câștigul. Pierderile nu pot fi eliminate.'


# --- 6.3.0: alerte Telegram opționale (dezactivate implicit) ---
telegram_task = None

def telegram_configured():
    return bool(os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
                and os.getenv('TELEGRAM_CHAT_ID', '').strip())


async def send_telegram(text):
    token = os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
    chat_id = os.getenv('TELEGRAM_CHAT_ID', '').strip()
    if not token or not chat_id:
        return False
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(f'https://api.telegram.org/bot{token}/sendMessage',
                                  json={'chat_id': chat_id, 'text': text,
                                        'disable_web_page_preview': True})
            return r.status_code == 200
    except Exception:
        logger.warning('Telegram notification failed')
        return False


def _claim_notification(event_key):
    with db() as con:
        return con.execute(
            'INSERT INTO notification_log(event_key,sent_at) VALUES(?,?) '
            'ON CONFLICT(event_key) DO NOTHING',
            (event_key, datetime.now(timezone.utc).isoformat())).rowcount == 1


def _release_notification(event_key):
    with db() as con:
        con.execute('DELETE FROM notification_log WHERE event_key=?', (event_key,))


def _ticket_message(ticket, heading):
    lines = [heading, f"Data: {ticket['local_date']} · Stare: {ticket['status']}"]
    for x in ticket['selections']:
        odds = (f"cotă reală {float(x['odds']):.2f} ({x.get('bookmaker')})"
                if x.get('odds') else 'estimativ, fără cotă reală')
        lines.append(f"- {x.get('home_team')} — {x.get('away_team')}: "
                     f"{x.get('market')} {x.get('selection')} · "
                     f"{float(x.get('probability') or 0):.1%} · {odds}")
    lines.append('Estimări statistice, fără garanție de câștig.')
    return '\n'.join(lines)


async def check_ticket_notifications(sender=None):
    """Trimite o singură dată per eveniment, marcat în notification_log.

    Publicarea se anunță doar pentru biletul de azi (nu retroactiv la
    activare); închiderea se anunță pentru biletele din ultimele 3 zile.
    Dacă trimiterea eșuează, marcajul se șterge pentru reîncercare; în cazul
    rar în care Telegram a primit mesajul dar răspunsul s-a pierdut, poate
    apărea un duplicat la reîncercare.
    """
    if not telegram_configured():
        return 0
    sender = sender or send_telegram
    today = day_bounds()[0]
    sent = 0
    with db() as con:
        rows = con.execute('SELECT * FROM daily_tickets WHERE local_date>=? AND local_date<=? '
                           'ORDER BY local_date', ((today-timedelta(days=3)).isoformat(),
                                                    today.isoformat())).fetchall()
        tickets = ticket_views(con, rows)
    for ticket in tickets:
        events = []
        if ticket['local_date'] == today.isoformat():
            events.append((f"ticket-published:{ticket['local_date']}",
                           '🎫 Biletul zilei a fost publicat'))
        if ticket['status'] in ('WON', 'LOST'):
            events.append((f"ticket-closed:{ticket['local_date']}:{ticket['status']}",
                           '✅ Bilet câștigat' if ticket['status'] == 'WON' else '❌ Bilet pierdut'))
        for key, heading in events:
            if not _claim_notification(key):
                continue
            if await sender(_ticket_message(ticket, heading)):
                sent += 1
            else:
                _release_notification(key)
    return sent


def schedule_ticket_notifications():
    global telegram_task
    if not telegram_configured():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if telegram_task is None or telegram_task.done():
        telegram_task = loop.create_task(check_ticket_notifications())


def _standings_rows_by_team():
    """Rânduri de clasament din cache (fără rețea).

    6.11.5: cheia tabului conține versiunea aplicației, deci după un
    deploy cache-ul din DB al versiunii vechi nu mai e găsit și
    motivația apărea „fără date” deși tabul Clasament avea datele.
    Citim și payload-urile din memorie și cache-ul brut de clasamente.
    """
    rows = {}
    def absorb(payload):
        for comp in (payload or {}).get('competitions') or []:
            for table in comp.get('tables') or []:
                table_rows = table.get('rows') or []
                for row in table_rows:
                    key = free_sources.team_key(sys.modules[__name__],
                                                row.get('team'))
                    if key:
                        rows[key] = {**row, 'table_size': len(table_rows),
                                     'competition': comp.get('name')}
    try:
        today = day_bounds()[0]
        for back in range(0, 3):
            day = (today - timedelta(days=back)).isoformat()
            wrapper = cache_read_stale(_tab_key('standings', {'day': day}))
            absorb((wrapper or {}).get('payload') or {})
            if rows:
                break
        if not rows:
            for _fetched, payload in list(_tab_mem.values()):
                if isinstance(payload, dict) and payload.get('competitions'):
                    absorb(payload)
        if not rows:
            for _key, cached in list(standings_cache.items()):
                data = cached[1] if isinstance(cached, tuple) and len(cached) > 1 else None
                for standing in (data or {}).get('standings', []):
                    if standing.get('type') != 'TOTAL':
                        continue
                    table = standing.get('table') or []
                    for entry in table:
                        team = entry.get('team') or {}
                        name = team.get('name') or team.get('shortName')
                        key = free_sources.team_key(sys.modules[__name__], name)
                        if key:
                            rows[key] = {
                                **{k: entry.get(k) for k in (
                                    'position', 'playedGames', 'points')},
                                'team': name, 'table_size': len(table)}
    except Exception:
        return rows
    return rows


def _factor_context_has_data(ctx):
    if not isinstance(ctx, dict) or not ctx:
        return False
    if any(isinstance(x, (int, float)) and x > 0
           for x in (ctx.get('sample') or [])):
        return True
    return bool(ctx.get('h2h') or ctx.get('motivation')
                or ctx.get('schedule') or ctx.get('referee'))


def _fatigue_from_finished(p, finished, index):
    """Oboseală din rezultate salvate: repaus + meciuri în 7 zile,
    strict înainte de start (fără scurgere de rezultate ulterioare)."""
    cutoff = utc(p.get('kickoff'))
    if not cutoff:
        return None
    out = {}
    for side, name in (('home', p.get('home_team')),
                       ('away', p.get('away_team'))):
        games = _saved_team_games(finished, name, cutoff, 10, index)
        if not games:
            continue
        last = utc(games[0].get('date'))
        if not last:
            continue
        out[side] = {
            'team': name,
            'rest_days': round((cutoff - last).total_seconds() / 86400, 1),
            'games_7d': sum(1 for g in games
                            if utc(g.get('date'))
                            and cutoff - timedelta(days=7) <= utc(g['date']) < cutoff),
            'games_14d': sum(1 for g in games
                             if utc(g.get('date'))
                             and cutoff - timedelta(days=14) <= utc(g['date']) < cutoff),
        }
    return out or None


def _motivation_score(row):
    """Miză 0..1 din clasament: luptă la titlu/top 4/retrogradare,
    prudent. Fără rând de clasament = None (neutru, fără date)."""
    if not row:
        return None, None
    pos, size = row.get('position'), row.get('table_size') or 20
    pts, played = row.get('points'), row.get('playedGames')
    if not isinstance(pos, int) or size < 6:
        return None, None
    if pos <= 4:
        stake, label = 0.9, f'locul {pos}, luptă pentru titlu/Europa'
    elif pos >= size - 2:
        stake, label = 0.9, f'locul {pos}, luptă pentru salvare'
    elif pos <= 7:
        stake, label = 0.6, f'locul {pos}, aproape de locurile europene'
    elif pos >= size - 5:
        stake, label = 0.6, f'locul {pos}, aproape de zona retrogradării'
    else:
        stake, label = 0.3, f'locul {pos}, mijlocul clasamentului'
    # Final de sezon (multe meciuri jucate) crește miza ușor.
    if isinstance(played, int) and played >= 28:
        stake = min(1.0, stake + 0.1)
    return stake, label


def _factor_context(p, finished, index, standings, future_matches):
    """Contextul factorilor 6.11.0 din date gratuite reale."""
    cutoff = utc(p.get('kickoff')) or datetime.now(timezone.utc)
    home_games = _saved_team_games(finished, p.get('home_team'), cutoff, 10, index)
    away_games = _saved_team_games(finished, p.get('away_team'), cutoff, 10, index)
    hk = free_sources.team_key(sys.modules[__name__], p.get('home_team'))
    ak = free_sources.team_key(sys.modules[__name__], p.get('away_team'))
    direct = []
    for m, m_hk, m_ak in index.get(hk, []):
        t = utc(m.get('utcDate'))
        if not t or t >= cutoff or {m_hk, m_ak} != {hk, ak}:
            continue
        hg, ag = regulation_score(m)
        # Normalizăm la orientarea meciului de azi.
        if m_hk == hk:
            direct.append({'date': m.get('utcDate'), 'home_goals': hg,
                           'away_goals': ag})
        else:
            direct.append({'date': m.get('utcDate'), 'home_goals': ag,
                           'away_goals': hg})
    direct.sort(key=lambda g: g['date'] or '', reverse=True)
    def block(games):
        if not games:
            return {'n': 0}
        n = len(games)
        return {'n': n,
                'avg_gf': round(sum(g['gf'] for g in games) / n, 2),
                'avg_ga': round(sum(g['ga'] for g in games) / n, 2)}
    mh, lh = _motivation_score(standings.get(hk))
    ma, la = _motivation_score(standings.get(ak))
    schedule = {}
    for side, key in (('home', hk), ('away', ak)):
        nxt = None
        for m in future_matches:
            t = utc(m.get('utcDate'))
            if not t or t <= cutoff:
                continue
            keys = {free_sources.team_key(
                        sys.modules[__name__],
                        (m.get(s + 'Team') or {}).get('name'))
                    for s in ('home', 'away')}
            if key in keys and (nxt is None or t < nxt):
                nxt = t
        if nxt:
            schedule[side] = {
                'days_to_next': round((nxt - cutoff).total_seconds() / 86400, 1)}
    referee = p.get('referee')
    if not referee and type(p.get('match_id')) is int:
        try:
            analysis = stored_analysis(p['match_id'])
            referee = (analysis or {}).get('referee')
        except Exception:
            referee = None
    return {
        'home_venue_games': [g for g in home_games if g['venue'] == 'Acasă'],
        'away_venue_games': [g for g in away_games if g['venue'] == 'Deplasare'],
        'results_source': 'Rezultate salvate + football-data.co.uk',
        'attack_defence': {'home': block(home_games),
                           'away': block(away_games),
                           'source': 'Rezultate salvate + football-data.co.uk'},
        'h2h': direct[:10],
        'h2h_source': 'Istoric football-data.co.uk + rezultate salvate',
        'motivation': ({'home': mh, 'away': ma,
                        'source': 'Clasament (football-data.org)',
                        'detail': f"gazde: {lh}; oaspeți: {la}"}
                       if mh is not None and ma is not None else {}),
        'schedule': {**schedule, 'source': 'Program salvat'},
        'referee': referee,
        'referee_source': 'Analiză salvată / Highlightly' if referee else None,
        'sample': [len(home_games), len(away_games)],
    }



_factor_res_mem = {'at': 0.0, 'value': None}


def _factor_resources():
    now_ts = datetime.now(timezone.utc).timestamp()
    if _factor_res_mem['value'] is not None and \
            now_ts - _factor_res_mem['at'] < 120:
        return _factor_res_mem['value']
    try:
        finished = _all_finished_matches()
        index = _finished_index(finished)
    except Exception:
        finished, index = [], {}
    standings = _standings_rows_by_team()
    future = []
    try:
        today = day_bounds()[0]
        with db() as con:
            future = [json.loads(r['payload']) for r in con.execute(
                'SELECT payload FROM saved_matches WHERE local_date>=? '
                'AND local_date<=? ORDER BY local_date',
                (today.isoformat(),
                 (today + timedelta(days=14)).isoformat()))]
    except Exception:
        future = []
    ratings = {}
    try:
        for back in range(-1, 8):
            snap = cache_read_stale(cache_key('clubelo-v1', {
                'day': (datetime.now(timezone.utc).date()
                        - timedelta(days=back)).isoformat()}))
            if snap and snap.get('ratings'):
                ratings = snap['ratings']; break
    except Exception:
        ratings = {}
    value = (finished, index, standings, future, ratings)
    _factor_res_mem.update(at=now_ts, value=value)
    return value


def attach_cached_signals(candidates):
    """ClubElo din cache-ul zilnic (fără apeluri noi la publicare).

    Dacă snapshotul nu e în cache, selecțiile rămân fără ajustare Elo;
    nu inventăm diferențe. Highlightly intră doar dacă payload-ul
    candidatului conține deja accidentări/echipe de start.
    """
    # 6.11.5: resursele factorilor (istoric, clasament, program,
    # ClubElo) se încarcă o dată și se refolosesc 2 minute; înainte
    # fiecare atașare deschidea multe conexiuni DB noi.
    (_finished_for_factors, _index_for_factors,
     _standings_for_factors, _future_for_factors,
     ratings) = _factor_resources()
    # 6.8.0: oboseală din analiza salvată + vreme din cache (fără apeluri
    # noi la publicare; vremea se calculează la deschidere/actualizare și
    # rămâne în cache pentru selecțiile următoare).
    fatigue_by_match={}
    try:
        mids=list({p.get('match_id') for p in candidates if p.get('match_id') is not None})
        if mids:
            with db() as con:
                for table in ('match_analysis','match_analysis_extra'):
                    for i in range(0,len(mids),200):
                        batch=mids[i:i+200]
                        for r in con.execute('SELECT match_id,payload FROM '+table+' WHERE match_id IN ('+','.join('?' for _ in batch)+')',batch):
                            if r['match_id'] in fatigue_by_match: continue
                            try:
                                teams=json.loads(r['payload']).get('teams') or []
                            except (ValueError,TypeError,AttributeError):
                                continue
                            if len(teams)==2:
                                fatigue_by_match[r['match_id']]={
                                    side:{'team':t.get('name'),'rest_days':t.get('rest_days'),
                                          'games_7d':t.get('games_7d'),'games_14d':t.get('games_14d')}
                                    for side,t in zip(('home','away'),teams)}
    except Exception:
        fatigue_by_match={}
    _context_cache = {}
    for p in candidates:
        if not p.get('fatigue') and fatigue_by_match.get(p.get('match_id')):
            p['fatigue']=fatigue_by_match[p['match_id']]
        if not p.get('fatigue'):
            try:
                p['fatigue'] = _fatigue_from_finished(
                    p, _finished_for_factors, _index_for_factors)
            except Exception:
                pass
        if not p.get('weather'):
            try:
                kickoff=utc(p.get('kickoff'))
                if kickoff:
                    cached_weather=cache_read(cache_key('weather-match-v1',{
                        'home':free_sources.team_key(sys.modules[__name__],p.get('home_team')),
                        'away':free_sources.team_key(sys.modules[__name__],p.get('away_team')),
                        'kickoff':kickoff.isoformat()}))
                    if cached_weather and cached_weather.get('weather'):
                        p['weather']=cached_weather['weather']
                        p['weather_risk']=free_sources.weather_risk(p.get('selection'),p['weather'])
            except Exception:
                pass
        # 6.11.5: contextul gol/vechi se recalculează din datele
        # salvate; înainte, pronosticurile salvate erau decorate fără
        # context și toți factorii apăreau „fără date (neutru)”.
        if not _factor_context_has_data(p.get('factor_context')):
            cache_id = (str(p.get('match_id')), p.get('home_team'),
                        p.get('away_team'), str(p.get('kickoff')))
            if cache_id not in _context_cache:
                try:
                    _context_cache[cache_id] = _factor_context(
                        p, _finished_for_factors, _index_for_factors,
                        _standings_for_factors, _future_for_factors)
                except Exception:
                    _context_cache[cache_id] = {}
            p['factor_context'] = _context_cache[cache_id]
        if ratings and p.get('clubelo_difference') is None:
            h = ratings.get(free_sources.team_key(sys.modules[__name__], p.get('home_team')))
            v = ratings.get(free_sources.team_key(sys.modules[__name__], p.get('away_team')))
            if h and v:
                p['clubelo_difference'] = h['elo'] - v['elo']
                p['clubelo_home'] = h['elo']; p['clubelo_away'] = v['elo']
        calibration.decorate(p)
    return candidates


def ticket_eligible(p):
    """Praguri stricte pe probabilitate + stress calibrate (6.6.0)."""
    cal = p.get('calibrated_probability')
    if cal is None:
        cal, _, _ = calibration.adjusted_probability(p)
    stress = calibration.calibrated_probability(p.get('scenario_min'))
    return bool(cal is not None and cal >= TICKET_MIN_PROBABILITY
                and stress is not None and stress >= TICKET_MIN_STRESS)


def european_ticket_candidates(con,day,now):
    candidates=[]
    for row in con.execute("SELECT * FROM euro_predictions WHERE local_date=? AND status='PENDING'",(day.isoformat(),)):
        p=json.loads(row['payload']); kickoff=utc(row['kickoff']); stamp=utc(row['created_at'])
        if not kickoff or not stamp or not stamp<=now<kickoff: continue
        sample=p.get('sample') or [0,0]
        for v in euro_model.options(sys.modules[__name__],p):
            if prediction_won(v['market'],v['selection'],0,0) is None: continue
            eligible=(p.get('data_quality')=='STANDARD' and len(sample)==2 and min(sample)>=8 and
                      p.get('pool_size',0)>=100 and ticket_eligible(v) and
                      (p.get('model_version')!='EURO-1.2' or p.get('recent_check') is True))
            candidates.append({**{k:p[k] for k in ('match_id','kickoff','home_team','away_team','competition','model_version')},**v,
                'id':'euro:'+p['match_id']+':'+v['selection'],'source':'PitchAPI','eligible':eligible})
    return attach_cached_signals(candidates)


def regular_ticket_candidates(con,day,start,end,now):
    rows = con.execute("""SELECT * FROM predictions WHERE status='PENDING'
        AND model_version=? AND probability>=? AND probability<=1
        AND julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
        AND julianday(kickoff)>julianday(?)
        AND julianday(created_at)<=julianday(?) AND julianday(source_updated)<=julianday(?)
        AND julianday(created_at)<julianday(kickoff) AND julianday(source_updated)<julianday(kickoff)
        ORDER BY probability DESC, julianday(kickoff), id""",
        (MODEL_VERSION, 0.80, start.isoformat(), end.isoformat(), now.isoformat(), now.isoformat(), now.isoformat())).fetchall()
    candidates=[]
    for row in rows:
        if prediction_won(row['market'],row['selection'],0,0) is None: continue
        candidate={k:row[k] for k in ('id','match_id','kickoff','home_team','away_team','competition','market','selection','probability','model_version')}
        found=re.search(r'minim în scenariile testate (\d+(?:\.\d+)?)%',row['rationale'] or '')
        candidate['scenario_min']=float(found.group(1))/100 if found else None
        candidate['eligible']=ticket_eligible(candidate)
        candidates.append(candidate)
    return attach_cached_signals(candidates)


def _ticket_selection_set(items):
    """Cele mai sigure selecții ale zilei (6.11.16).

    Clasare strict după procentele mari: probabilitate calibrată
    descrescător, apoi minimul calibrat în scenariile adverse, apoi
    probabilitatea nominală. Cota, competiția sau familia de piață nu
    mai pot împinge o selecție mai slabă înaintea uneia mai sigure.
    Meciuri și perechi de echipe distincte, maximum cinci selecții;
    nu se completează biletul cu selecții sub pragurile stricte.
    """
    pool=[dict(p) for p in items]
    for p in pool: calibration.decorate(p)
    pool.sort(key=lambda p:(-(p.get('calibrated_probability') or 0),
                            -(p.get('calibrated_stress') or 0),
                            -(p.get('probability') or 0),
                            -(p.get('selection_score') or 0),
                            str(p.get('kickoff') or ''),
                            str(p.get('match_id'))))
    selections=[];used=set();team_pairs=set()
    for chosen in pool:
        if len(selections)>=DAILY_TICKET_MAX: break
        pair=tuple(sorted(canonical_team(chosen[k]) for k in ('home_team','away_team')))
        if chosen['match_id'] in used or (all(pair) and pair in team_pairs): continue
        used.add(chosen['match_id']);team_pairs.add(pair);selections.append(chosen)
    return selections

def _enrich_ticket_odds(con, day, now):
    """Add real same-bookmaker odds to today's saved ticket, before kickoff.

    Selections never change; only the price snapshot is completed when real
    odds become available after an estimative ticket was already saved.
    """
    row=con.execute("SELECT selections FROM daily_tickets WHERE local_date=?", (day.isoformat(),)).fetchone()
    if not row: return False
    selections=json.loads(row['selections'])
    if not selections: return False
    prices=ticket_odds.read(sys.modules[__name__],day)
    # Biletul este deja publicat: cota reală se atașează chiar dacă e sub
    # pragul de publicare (ex. „marchează” ~1,10), ca utilizatorul să vadă
    # prețul real și valoarea estimată. Pragul TICKET_MIN_ODDS rămâne la
    # alegerea inițială a unui bilet cu cote reale.
    minimum=1.01
    # 6.7.0: per selecție. Meciurile începute își îngheață cota de
    # închidere (ultima cotă reală dinainte de start); cele neîncepute
    # continuă să primească cote reale chiar dacă altele au început.
    quotes=[ticket_odds.for_candidate(prices,p,now,minimum)
            if utc(p.get('kickoff')) and utc(p['kickoff'])>now else []
            for p in selections]
    frozen=False
    for p in selections:
        kickoff=utc(p.get('kickoff'))
        updated=utc(p.get('odds_updated_at'))
        last=_valid_odds(p.get('last_odds')) or _valid_odds(p.get('odds'))
        if (kickoff and kickoff<=now and not _valid_odds(p.get('closing_odds'))
                and last and updated and updated<kickoff):
            p['closing_odds']=last; p['closing_odds_at']=p.get('odds_updated_at')
            decorate_selection_value(p); frozen=True
    if not any(quotes):
        if frozen:
            con.execute("UPDATE daily_tickets SET selections=? WHERE local_date=?",
                        (json.dumps(selections,ensure_ascii=False),day.isoformat()))
        return frozen
    # Preferăm același operator pentru tot biletul; dacă niciun operator nu
    # acoperă toate selecțiile (frecvent la piețele „marchează”), atașăm cea
    # mai bună cotă reală per selecție, cu operatorul afișat la fiecare, și
    # cotele reale parțiale unde există. Nimic nu se inventează.
    quoted=[qs for qs in quotes if qs]
    common=set.intersection(*({q['bookmaker_id'] for q in qs} for qs in quoted)) if quoted and len(quoted)==len([p for p in selections if utc(p.get('kickoff')) and utc(p['kickoff'])>now]) else set()
    def product(book):
        total=1.0
        for qs in quoted:
            total*=next(q['odds'] for q in qs if q['bookmaker_id']==book)
        return total
    existing_book=selections[0].get('bookmaker_id')
    book=None
    if common:
        book=existing_book if existing_book in common and all(p.get('bookmaker_id')==existing_book for p,q_ in zip(selections,quotes) if q_) else max(common,key=product)
    changed=frozen
    for p,qs in zip(selections,quotes):
        if not qs: continue
        q=dict(next(q for q in qs if q['bookmaker_id']==book)) if book else dict(max(qs,key=lambda x:x['odds']))
        q['odds_mixed_bookmakers']=book is None
        first_odds=p.get('first_odds') or p.get('odds') or q.get('first_odds') or q['odds']
        first_at=p.get('first_odds_at') or p.get('odds_updated_at') or q.get('first_odds_at') or q['odds_updated_at']
        if p.get('odds')!=q['odds'] or p.get('odds_updated_at')!=q['odds_updated_at'] or p.get('bookmaker_id')!=q['bookmaker_id']:
            changed=True
        p.update(q)
        p['first_odds']=first_odds; p['first_odds_at']=first_at
        p['last_odds']=q['odds']; p['odds_status']='REAL'
        decorate_selection_value(p)
    if not changed: return False
    con.execute("UPDATE daily_tickets SET selections=? WHERE local_date=?",
                (json.dumps(selections,ensure_ascii=False),day.isoformat()))
    return True


def maybe_revise_ticket(con, day, start, end, now):
    """Revizuire transparentă, o singură dată, înainte de primul start.

    Dacă modelul calibrat (6.6.0) găsește un set de 5 selecții cu
    probabilitate combinată calibrată mai mare cu cel puțin 1,5 pp decât
    biletul publicat azi, biletul se revizuiește o dată, cu selecțiile
    originale păstrate în coloana revision (audit). După începerea
    oricărui meci din biletul original sau după o revizuire, nu se mai
    schimbă nimic. Dacă selecțiile actuale rămân cele mai bune, nu se
    atinge biletul.
    """
    row=con.execute("SELECT selections,revision FROM daily_tickets WHERE local_date=?",
                    (day.isoformat(),)).fetchone()
    if not row or row['revision']:
        return False
    original=json.loads(row['selections'])
    if len(original)!=DAILY_TICKET_MAX:
        return False
    if any(not utc(p.get('kickoff')) or utc(p['kickoff'])<=now for p in original):
        return False
    candidates=[p for p in regular_ticket_candidates(con,day,start,end,now) if p['eligible']]
    candidates += [p for p in european_ticket_candidates(con,day,now) if p['eligible']]
    if len({p['match_id'] for p in candidates})<DAILY_TICKET_MAX:
        return False
    # Cote reale în scor, unde există deja în cache.
    prices=ticket_odds.read(sys.modules[__name__],day)
    for p in candidates:
        qs=ticket_odds.for_candidate(prices,p,now,1.01)
        if qs and not p.get('odds'):
            best=max(qs,key=lambda q:q['odds'])
            p.update({k:best.get(k) for k in ('odds','bookmaker','bookmaker_id','odds_updated_at','odds_source')})
        calibration.decorate(p)
    proposed=_ticket_selection_set(candidates)
    if len(proposed)!=DAILY_TICKET_MAX:
        return False
    if {str(p['match_id'])+':'+str(p['selection']) for p in proposed}=={str(p['match_id'])+':'+str(p['selection']) for p in original}:
        return False
    old_combined=calibration.combined_probability(original) or 0
    new_combined=calibration.combined_probability(proposed) or 0
    if new_combined < old_combined + 0.015:
        return False
    selections=[]
    for p in proposed:
        item=dict(p)
        if not item.get('odds'):
            item.update({'odds':None,'bookmaker':None,'bookmaker_id':None,
                         'odds_updated_at':None,'odds_status':'ESTIMATIV_FARA_COTA_REALA',
                         'first_odds':None,'first_odds_at':None,'last_odds':None})
        else:
            item['odds_status']='REAL'
            item.setdefault('first_odds',item['odds']);item.setdefault('last_odds',item['odds'])
            item.setdefault('first_odds_at',item.get('odds_updated_at'))
        decorate_selection_value(item);selections.append(item)
    selections.sort(key=lambda p:(-(p.get('calibrated_probability') or 0),-(p.get('calibrated_stress') or 0),-(p.get('probability') or 0)))
    revision={'original_selections':original,'revised_at':now.isoformat(),
              'reason':(f'Model calibrat 6.6.0: probabilitate combinată calibrată '
                        f'{old_combined:.1%} -> {new_combined:.1%} înainte de primul start; '
                        f'revizuire unică, selecțiile originale păstrate pentru audit.'),
              'old_combined_calibrated':old_combined,
              'new_combined_calibrated':new_combined}
    con.execute("UPDATE daily_tickets SET selections=?,revision=? WHERE local_date=? AND revision IS NULL",
                (json.dumps(selections,ensure_ascii=False),
                 json.dumps(revision,ensure_ascii=False),day.isoformat()))
    return True


def publish_daily_ticket(now=None):
    """Publish at most one immutable pre-match shortlist per Romanian day.

    Only forecasts already published before kickoff, with conservative
    eligibility, qualify. The ticket is saved to history even when no real
    bookmaker odds are available yet; it is then clearly marked estimative
    (fair odds are theoretical, never presented as a market price) and real
    odds are added later, before kickoff, without changing the selections.
    No retrospective tickets, no changes to predictions, no external API calls.
    """
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        fixed_now=now
        now = now or datetime.now(timezone.utc)
        day, start, end = day_bounds(now)
        existing=con.execute("SELECT selections FROM daily_tickets WHERE local_date=?", (day.isoformat(),)).fetchone()
        if existing:
            try:
                if maybe_revise_ticket(con,day,start,end,now):
                    return True
            except Exception:
                logger.exception('Ticket revision check failed; original kept')
            # Biletul zilei are 5 selecții: dacă un bilet publicat azi are mai
            # puține (ex. publicat înainte de creșterea limitei) și niciun meci
            # nu a început, completează cu următoarele selecții eligibile,
            # fără a schimba selecțiile existente sau ordinea lor.
            selections=json.loads(existing['selections'])
            if selections and len(selections)<DAILY_TICKET_MAX and all(utc(p.get('kickoff')) and utc(p['kickoff'])>now for p in selections):
                candidates=[p for p in regular_ticket_candidates(con,day,start,end,now) if p['eligible']]
                candidates += [p for p in european_ticket_candidates(con,day,now) if p['eligible']]
                used={p.get('match_id') for p in selections}
                pairs={tuple(sorted(canonical_team(p[k]) for k in ('home_team','away_team'))) for p in selections}
                ranked=sorted((calibration.decorate(dict(p)) for p in candidates),key=lambda p:(-(p.get('calibrated_probability') or 0),-(p.get('calibrated_stress') or 0),-(p.get('probability') or 0),p['kickoff'],str(p['match_id'])))
                added=False
                for p in ranked:
                    if len(selections)>=DAILY_TICKET_MAX: break
                    pair=tuple(sorted(canonical_team(p[k]) for k in ('home_team','away_team')))
                    if p['match_id'] in used or (all(pair) and pair in pairs): continue
                    selections.append({**p,'odds':None,'bookmaker':None,'bookmaker_id':None,'odds_updated_at':None,'odds_status':'ESTIMATIV_FARA_COTA_REALA','first_odds':None,'first_odds_at':None,'last_odds':None,'fair_odds':round(1/p['probability'],2) if p.get('probability') else None})
                    used.add(p['match_id']); pairs.add(pair); added=True
                if added:
                    for p in selections: decorate_selection_value(p)
                    selections.sort(key=lambda p:(-(p.get('calibrated_probability') or 0),-(p.get('calibrated_stress') or 0),-(p.get('probability') or 0)))
                    con.execute("UPDATE daily_tickets SET selections=? WHERE local_date=?",(json.dumps(selections,ensure_ascii=False),day.isoformat()))
                    return True
            return _enrich_ticket_odds(con,day,now)
        candidates=[p for p in regular_ticket_candidates(con,day,start,end,now) if p['eligible']]
        for p in european_ticket_candidates(con,day,now):
            if p['eligible']: candidates.append(p)
        if not candidates: return False
        # Cele mai sigure selecții eligibile, indiferent de cotă: o cotă
        # reală mică nu exclude o selecție cu procent mare. Cotele reale
        # disponibile se atașează după publicare, fără a schimba selecțiile.
        selections=[{**p,'odds':None,'bookmaker':None,'bookmaker_id':None,
                     'odds_updated_at':None,'odds_status':'ESTIMATIV_FARA_COTA_REALA','first_odds':None,'first_odds_at':None,'last_odds':None,
                     'fair_odds':round(1/p['probability'],2) if p.get('probability') else None}
                    for p in _ticket_selection_set(candidates)]
        if not selections: return False
        selections.sort(key=lambda p:(-(p.get('calibrated_probability') or 0),-(p.get('calibrated_stress') or 0),-(p.get('probability') or 0)))
        # Publication time is recorded before kickoff; never recreate a previously issued ticket.
        stamp=fixed_now or datetime.now(timezone.utc)
        if day_bounds(stamp)[0]!=day or any(utc(p["kickoff"])<=stamp for p in selections): return False
        for p in selections: decorate_selection_value(p)
        inserted=con.execute("INSERT INTO daily_tickets(local_date,created_at,selections) VALUES(?,?,?) ON CONFLICT(local_date) DO UPDATE SET selections=excluded.selections",
            (day.isoformat(),stamp.isoformat(),json.dumps(selections,ensure_ascii=False))).rowcount == 1
        if inserted:
            try: _enrich_ticket_odds(con,day,stamp)
            except Exception: logger.exception('Ticket odds enrichment failed; safest selections kept')
            schedule_ticket_notifications()
        return inserted


def ticket_views(con, rows):
    # Batch status lookup: avoid two database round trips per historical ticket.
    tickets=[]
    for r in rows:
        revision=None
        try:
            if r['revision']: revision=json.loads(r['revision'])
        except Exception:
            revision=None
        tickets.append({'local_date':r['local_date'],'created_at':r['created_at'],
                        'selections':json.loads(r['selections']),'revision':revision})
    ids=list({p['id'] for t in tickets for p in t['selections'] if p.get('source')!='PitchAPI'})
    results={}
    for i in range(0,len(ids),200):
        batch=ids[i:i+200]
        results.update({r['id']:r for r in con.execute('SELECT id,status,actual_result FROM predictions WHERE id IN ('+','.join('?' for _ in batch)+')',batch)})
    euro_ids=list({p['match_id'] for t in tickets for p in t['selections'] if p.get('source')=='PitchAPI'})
    euro_results={}
    for i in range(0,len(euro_ids),200):
        batch=euro_ids[i:i+200]
        euro_results.update({r['match_id']:r for r in con.execute('SELECT match_id,status,actual_result FROM euro_predictions WHERE match_id IN ('+','.join('?' for _ in batch)+')',batch)})
    verified={r['af_fixture_id']:r['actual_result'] for r in con.execute('SELECT af_fixture_id,actual_result FROM ticket_verified_scores')}
    for t in tickets:
        for p in t['selections']:
            if p.get('source')=='PitchAPI' and p.get('af_fixture_id'):
                p['status']='PENDING';p['actual_result']=verified.get(p['af_fixture_id'])
                if p['actual_result']:
                    h,k=map(int,p['actual_result'].split('-'));won=prediction_won(p['market'],p['selection'],h,k)
                    if won is not None:p['status']='WON' if won else 'LOST'
                continue
            if p.get('source')=='PitchAPI':
                actual=euro_results.get(p['match_id']); p['status']='PENDING';p['actual_result']=actual['actual_result'] if actual else None
                if actual and actual['status'] in ('WON','LOST') and actual['actual_result']:
                    try:
                        h,k=map(int,actual['actual_result'].split('-')); won=prediction_won(p['market'],p['selection'],h,k)
                        if won is not None: p['status']='WON' if won else 'LOST'
                    except (ValueError,TypeError): pass
                continue
            actual=results.get(p['id'])
            p['status']=actual['status'] if actual and actual['status'] in ('WON','LOST','PENDING') else 'PENDING'
            p['actual_result']=actual['actual_result'] if actual else None
        attach_cached_signals(t['selections'])
        for p in t['selections']:
            p['market_ro']=_market_ro(p.get('market'),p.get('selection'))
            decorate_selection_value(p)
        statuses=[p['status'] for p in t['selections']]
        t['status']='LOST' if 'LOST' in statuses else 'WON' if statuses and all(x=='WON' for x in statuses) else 'PENDING'
        t['calibrated_probability_product']=calibration.combined_probability(t['selections'])
        t['probability_product']=t['calibrated_probability_product']
        t['risk_note']='Probabilitate combinată calibrată; pierderile nu pot fi eliminate, chiar și la selecții aparent sigure.'
        # 6.10.1: starea revizuirii e mereu explicită, nu doar revision=null.
        if t.get('revision'):
            t['revision_status']=('Revizuit o singură dată înainte de primul start: '
                +(t['revision'].get('reason') or 'set mai sigur după calibrare.'))
        elif t['local_date']==day_bounds()[0].isoformat():
            started=any(not utc(x.get('kickoff')) or utc(x['kickoff'])<=datetime.now(timezone.utc)
                        for x in t['selections'])
            t['revision_status']=('Nerevizuit: meciurile din bilet au început, selecțiile rămân cele publicate.'
                if started else
                'Nerevizuit până acum: selecțiile actuale rămân cele mai bune după calibrare; '
                'revizuirea unică ar avea loc doar pentru un set clar mai bun (+1,5 pp) înainte de primul start.')
        else:
            t['revision_status']='Nerevizuit: selecțiile publicate au rămas cele mai bune după calibrare.'
    return tickets


def _daily_tickets_sync(offset=0, limit=30):
    # 6.11.5: tot corpul sincron (DB, candidați, factori) rulează
    # într-un thread; înainte bloca bucla de evenimente și toate
    # taburile primeau timeout/502 în timpul construcției.
    # Opening the ticket/history also retries settlement (throttled), so a
    # sleeping free-tier service does not leave yesterday pending forever.
    try:
        publish_daily_ticket()
    except Exception:
        logger.exception('Daily ticket publication on view failed')
    offset=max(0,offset); limit=max(1,min(90,limit))
    day,start,end=day_bounds();today=day.isoformat()
    with db() as con:
        # Read-only endpoint. Outcome follows the original, verified 90-minute settlement.
        tickets=ticket_views(con,con.execute('SELECT * FROM daily_tickets WHERE local_date<=? ORDER BY local_date DESC',(today,)).fetchall())
        current=next((t for t in tickets if t['local_date']==today),None)
        rows=[t for t in tickets if t['local_date']<today]
        now=datetime.now(timezone.utc)
        candidates=regular_ticket_candidates(con,day,start,end,now)+european_ticket_candidates(con,day,now) if not current else []
    price_info=ticket_odds.read(sys.modules[__name__],day)
    for p in candidates:
        p['model_eligible']=bool(p['eligible'])
        qs=ticket_odds.for_candidate(price_info,p,now,1.01)
        qualified=[q for q in qs if q['odds']>=TICKET_MIN_ODDS]
        if qs: p.update(max(qualified or qs,key=lambda q:(q['odds_updated_at'],q['odds'])))
        p['eligible']=bool(p['model_eligible'])  # cota nu exclude selecțiile sigure
        decorate_selection_value(p)
    # Preview is not an immutable ticket: never invent prices or count it in history.
    ranked=sorted(candidates,key=lambda p:(-int(p['model_eligible']),-(p.get('calibrated_probability') or 0),-(p.get('calibrated_stress') or 0),-(p.get('probability') or 0),str(p['match_id'])))
    alternatives=[];seen=set();pairs=set()
    for p in ranked:
        pair=tuple(sorted(canonical_team(p[k]) for k in ('home_team','away_team')))
        if p['match_id'] in seen or pair in pairs: continue
        seen.add(p['match_id']);pairs.add(pair);alternatives.append(p)
        if len(alternatives)>=DAILY_TICKET_MAX: break
    preview=[p for p in alternatives if p['model_eligible']]
    alternatives=[p for p in alternatives if not p['model_eligible']] if preview else alternatives
    summary={k:sum(r['status']==k for r in rows+([current] if current else [])) for k in ('WON','LOST','PENDING')}
    variants,variants_note=ticket_variants(current['selections'] if current else preview)
    return {'local_date':today,'today':current,'alternatives':alternatives,'preview':preview,'ticket_max_matches':DAILY_TICKET_MAX,'ticket_min_probability':TICKET_MIN_PROBABILITY,'ticket_min_stress':TICKET_MIN_STRESS,'odds_notice':price_info['notice'],'variants':variants,'variants_note':variants_note,'min_odds':TICKET_MIN_ODDS,'history':rows[offset:offset+limit], 'total':len(rows),'offset':offset,'limit':limit,'summary':summary,'refresh_in_progress':refresh_lock.locked(),'refresh':latest_refresh()}

async def _daily_tickets_producer(offset:int=0, limit:int=30):
    schedule_settlement()
    data = await asyncio.to_thread(_daily_tickets_sync, offset, limit)
    current = data.get('today')
    items = (current['selections'] if current else []) + \
        data.get('preview', []) + data.get('alternatives', [])
    try:
        await asyncio.wait_for(free_sources.annotate_lineup_risk(
            sys.modules[__name__], items), timeout=4)
    except Exception:
        logger.warning('Lineup risk annotation failed; ticket unchanged.')
    try:
        await asyncio.wait_for(annotate_today_signals(items), timeout=4)
    except Exception:
        logger.warning('Today signals annotation timed out; ticket unchanged.')
    schedule_ticket_notifications()
    return data


def _tickets_shape_ok(payload):
    if not (isinstance(payload,dict)
            and isinstance(payload.get('summary'),dict)
            and all(k in payload['summary'] for k in ('WON','LOST','PENDING'))
            and isinstance(payload.get('history'),list)
            and bool(payload.get('local_date'))):
        return False
    if payload.get('today') is None and _saved_count(
            'SELECT COUNT(*) FROM daily_tickets WHERE local_date=?',
            (payload['local_date'],)):
        return False
    return True

def _tickets_fallback_sync(offset=0,limit=30):
    # 6.10.1: fallback-ul citește biletul salvat din DB, în forma completă;
    # biletul publicat se afișează mereu, chiar dacă producătorul e lent.
    offset=max(0,offset); limit=max(1,min(90,limit))
    day=day_bounds()[0]; today=day.isoformat()
    with db() as con:
        tickets=ticket_views(con,con.execute(
            'SELECT * FROM daily_tickets WHERE local_date<=? ORDER BY local_date DESC',
            (today,)).fetchall())
    current=next((t for t in tickets if t['local_date']==today),None)
    rows=[t for t in tickets if t['local_date']<today]
    summary={k:sum(r['status']==k for r in rows+([current] if current else []))
             for k in ('WON','LOST','PENDING')}
    variants,variants_note=ticket_variants(current['selections'] if current else [])
    return {'local_date':today,'today':current,'alternatives':[],'preview':[],
            'ticket_max_matches':DAILY_TICKET_MAX,
            'ticket_min_probability':TICKET_MIN_PROBABILITY,
            'ticket_min_stress':TICKET_MIN_STRESS,
            'odds_notice':'Se afișează biletul salvat; verificarea cotelor rulează în fundal.',
            'variants':variants,'variants_note':variants_note,
            'min_odds':TICKET_MIN_ODDS,'history':rows[offset:offset+limit],
            'total':len(rows),'offset':offset,'limit':limit,'summary':summary,
            'refresh_in_progress':refresh_lock.locked(),'refresh':latest_refresh()}

@app.get('/api/tickets')
async def daily_tickets(offset:int=0, limit:int=30):
    today = day_bounds()[0]
    offset = max(0, offset); limit = max(1, min(90, limit))
    state = await ensure_today_data()
    if state == 'refreshed':
        await _build_tickets_payload(offset, limit)
        entry = _precomp_mem.get(
            f'tickets:{today.isoformat()}:{offset}:{limit}')
        if entry:
            return await _attach_profiles(_tab_decorate(
                entry[1], entry[0].isoformat(), True, False))
    # 6.11.5: biletul salvat se servește instant din payload
    # precalculat; reconstrucția rulează în fundal.
    return await precomputed_response(
        f'tickets:{today.isoformat()}:{offset}:{limit}',
        lambda: _build_tickets_payload(offset, limit),
        {'local_date': today.isoformat(), 'today': None,
         'alternatives': [], 'preview': [], 'history': [], 'total': 0,
         'offset': offset, 'limit': limit,
         'summary': {'WON': 0, 'LOST': 0, 'PENDING': 0},
         'ticket_max_matches': DAILY_TICKET_MAX,
         'ticket_min_probability': TICKET_MIN_PROBABILITY,
         'ticket_min_stress': TICKET_MIN_STRESS,
         'min_odds': TICKET_MIN_ODDS, 'variants': [],
         'variants_note': '', 'odds_notice': '',
         'refresh_in_progress': True, 'refresh': None}, ttl=120)


def prediction_won(market, selection, hg, ag):
    actual = "1" if hg > ag else ("X" if hg == ag else "2")
    if market == "1X2" and selection in ("1", "X", "2"):
        return selection == actual
    if market == "Double chance" and selection in ("1X", "X2", "12"):
        return actual in selection
    if market == "Over/Under":
        rules = {"Over 1.5": hg + ag >= 2, "Over 2.5": hg + ag >= 3,
                 "Under 2.5": hg + ag <= 2, "Under 3.5": hg + ag <= 3}
        return rules.get(selection)
    if market == "Home goals" and selection == "Home Over 0.5": return hg>0
    if market == "Away goals" and selection == "Away Over 0.5": return ag>0
    if market == "BTTS" and selection in ("BTTS Yes", "BTTS No"):
        return (hg > 0 and ag > 0) == (selection == "BTTS Yes")
    return None

def settle_from_results(matches):
    """Only evaluate genuinely pre-match saved selections against regulation scores."""
    changed = 0
    with db() as con:
        for m in matches:
            if m.get("status") != "FINISHED" or not (score := regulation_score(m)):
                continue
            hg, ag = score
            rows = con.execute("""SELECT id,market,selection FROM predictions
                WHERE match_id=? AND status='PENDING'
                AND julianday(source_updated)<julianday(kickoff)
                AND julianday(created_at)<julianday(kickoff)""", (m.get("id"),)).fetchall()
            for row in rows:
                won = prediction_won(row["market"], row["selection"], hg, ag)
                if won is not None:
                    changed += con.execute("""UPDATE predictions SET status=?,actual_result=?
                        WHERE id=? AND status='PENDING'""", ("WON" if won else "LOST", f"{hg}-{ag}",row["id"])).rowcount
    return changed


async def _history_results_producer(day: Optional[date]=None, saved_only: bool=False):
    """6.9.0: istoricul salvat răspunde imediat; sursele externe și
    evaluarea rulează în fundal și nu pot bloca sau goli pagina."""
    today = day_bounds()[0]
    # 6.11.1: Istoricul afișează doar de ieri încoace (datele vechi rămân
    # în baza de date, doar afișarea e limitată).
    selected = max(day or today-timedelta(days=1), today-timedelta(days=1))
    if selected > today:
        raise HTTPException(400, "Alege ziua curentă sau o zi anterioară.")
    _, start, end = day_bounds(datetime.combine(selected, datetime.min.time(), tzinfo=LOCAL_TZ))
    notices=[]; sources=['Istoric salvat']
    running=False
    if not saved_only:
        if selected >= today-timedelta(days=365):
            running=schedule_history_background(selected,start,end)
            notices.append('Se verifică sursele de rezultate în fundal; datele salvate sunt afișate imediat.')
        else:
            notices.append('Pentru date mai vechi de 365 de zile se afișează arhiva locală.')
    payload=await asyncio.to_thread(_history_saved_payload,selected,start,end,sources,notices)
    payload['settlement_running']=running
    payload['refresh_in_progress']=refresh_lock.locked()
    return payload


@app.get("/api/history/results")
async def history_results(day: Optional[date]=None, saved_only: bool=False):
    # 6.10.5: istoric ieri/azi din payload precalculat, citire instantă;
    # decontarea și sursele externe rulează în fundal, nu blochează.
    today=day_bounds()[0]
    # 6.11.1: doar de ieri încoace în interfață; datele vechi nu se șterg.
    selected=max(day or today-timedelta(days=1), today-timedelta(days=1))
    if selected>today:
        raise HTTPException(400,'Alege ziua curentă sau o zi anterioară.')
    key=f'history:{selected.isoformat()}'
    _entry=await asyncio.to_thread(_payload_read_sync,key)
    if _entry and _payload_needs_rebuild(key,_entry[1]):
        # 6.11.8: nu servi counts vechi (0) după upgrade; reconstrucție
        # din date salvate e rapidă, îmbogățirea externă rămâne în fundal.
        await _build_history_payload(selected, enrich=False)
        _schedule_payload_build(key,lambda: _build_history_payload(selected))
        entry=await asyncio.to_thread(_payload_read_sync,key)
        if entry:
            return await _attach_profiles(_tab_decorate(
                entry[1], entry[0].isoformat(), True, True))
    if not _entry:
        # Prima citire: istoric salvat imediat, verificarea în fundal.
        await _build_history_payload(selected, enrich=False)
        _schedule_payload_build(key,lambda: _build_history_payload(selected))
        entry=await asyncio.to_thread(_payload_read_sync,key)
        if entry:
            return await _attach_profiles(_tab_decorate(
                entry[1], entry[0].isoformat(), False, True))
    skeleton={'day':selected.isoformat(),'matches':[],
              'summary':{'matches':0,'predictions_total':0,'won':0,
                         'lost':0,'pending':0,'ticket':None,
                         'ticket_status':None,
                         'ticket_selections_won':0,
                         'ticket_selections_lost':0,
                         'ticket_selections_pending':0},
              'sources':['Istoric salvat'],'notices':[],
              'storage':'postgresql' if DATABASE_URL else 'sqlite',
              'updated_at':datetime.now(timezone.utc).isoformat(),
              'settlement_running':True,
              'refresh_in_progress':refresh_lock.locked()}
    return await precomputed_response(
        f'history:{selected.isoformat()}',
        lambda: _build_history_payload(selected), skeleton, ttl=300)


def schedule_history_background(selected,start,end):
    key=selected.isoformat()
    if key in history_background_days:
        return True
    history_background_days.add(key)
    async def job():
        try:
            try:
                data=await asyncio.wait_for(combined_schedule(selected,start,end),timeout=30)
                await asyncio.to_thread(settle_from_results,data.get('matches',[]))
            except Exception:
                logger.warning('History background sources unavailable; saved history kept.')
            await _settle_history_once(selected)
        finally:
            history_background_days.discard(key)
    task=asyncio.create_task(job()); background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    return True

def _history_saved_payload(selected,start,end,sources,notices):
    matches=remembered_matches(selected)
    context=supplemental_matches(matches,remembered_pitch_matches(selected))
    settle_from_results(matches)
    with db() as con:
        predictions=[dict(r) for r in con.execute("""SELECT * FROM predictions
            WHERE julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
            AND julianday(source_updated)<julianday(kickoff)
            AND julianday(created_at)<julianday(kickoff)
            ORDER BY kickoff,match_id,probability DESC""", (start.isoformat(),end.isoformat()))]
    attach_cached_signals(predictions)
    grouped=defaultdict(list)
    for p in predictions:
        p['market_ro']=_market_ro(p.get('market'),p.get('selection'))
        grouped[p["match_id"]].append(p)
    results=[]; seen=set()
    for m in matches:
        mid=m["id"]; seen.add(mid)
        score=m.get("score") or {}; full=score.get("fullTime") or {}
        final=(full.get("home"),full.get("away"))
        final_text=f"{final[0]}-{final[1]}" if m.get("status")=="FINISHED" and all(type(x) is int and x>=0 for x in final) else None
        reg=regulation_score(m) if m.get("status")=="FINISHED" else None
        saved_score=next((p["actual_result"] for p in grouped.get(mid,[]) if p["actual_result"]),None)
        results.append({"match_id":mid,"kickoff":m.get("utcDate"),"home_team":(m.get("homeTeam") or {}).get("name"),"away_team":(m.get("awayTeam") or {}).get("name"),"competition":(m.get("competition") or {}).get("name"),"status":"FINISHED" if saved_score else m.get("status"),"final_score":final_text,"regulation_score":f"{reg[0]}-{reg[1]}" if reg else saved_score,"duration":score.get("duration"),"predictions":grouped.get(mid,[]),"source":m.get("source") or ("API-Football" if isinstance(mid,int) and mid<0 else "football-data.org")})
    for mid, picks in grouped.items():
        if mid in seen: continue
        p=picks[0]; saved=next((x["actual_result"] for x in picks if x["actual_result"]),None)
        results.append({**{k:p[k] for k in ("match_id","kickoff","home_team","away_team","competition")},"status":"FINISHED" if saved else "UNKNOWN","final_score":None,"regulation_score":saved,"predictions":picks,"source":"Istoric salvat"})
    all_pitch=remembered_pitch_matches(selected)
    euro_model.settle(sys.modules[__name__],all_pitch)
    euro_rows={p['match_id']:p for p in euro_model.rows(sys.modules[__name__],selected)}
    for m in all_pitch:
        if m not in context and m['id'] not in euro_rows: continue
        score=m['score']['fullTime']; final=None
        if m['status']=='FINISHED' and score: final=f"{score['home']}-{score['away']}"
        results.append({'match_id':m['id'],'kickoff':m['utcDate'],'home_team':m['homeTeam']['name'],
            'away_team':m['awayTeam']['name'],'competition':m['competition']['name'],'status':m['status'],
            'final_score':final,'regulation_score':None,'duration':None,'predictions':[euro_rows[m['id']]] if m['id'] in euro_rows else [],'source':'PitchAPI'})
    seen_euro={m['id'] for m in all_pitch}
    for mid,p in euro_rows.items():
        if mid not in seen_euro:
            results.append({**{k:p[k] for k in ('match_id','kickoff','home_team','away_team','competition')},'status':'FINISHED' if p.get('actual_result') else 'UNKNOWN','final_score':p.get('actual_result'),'regulation_score':None,'duration':None,'predictions':[p],'source':'Istoric PitchAPI salvat'})
    results.sort(key=lambda x:(x.get("kickoff") or "",str(x["match_id"])))
    counted=[p.get('status') for p in predictions]
    for p in euro_rows.values():
        variants=p.get('variants') or []
        counted.extend(v.get('status') for v in variants) if variants else counted.append(p.get('status'))
    with db() as con:
        ticket_row=con.execute('SELECT * FROM daily_tickets WHERE local_date=?',(selected.isoformat(),)).fetchone()
        day_ticket=ticket_views(con,[ticket_row])[0] if ticket_row else None
    summary={'matches':len(results),'predictions_total':len(counted),
             'won':counted.count('WON'),'lost':counted.count('LOST'),
             'pending':sum(1 for s in counted if s not in ('WON','LOST')),
             'ticket':day_ticket,
             'ticket_status':day_ticket['status'] if day_ticket else None,
             'ticket_selections_won':sum(1 for p in day_ticket['selections'] if p['status']=='WON') if day_ticket else 0,
             'ticket_selections_lost':sum(1 for p in day_ticket['selections'] if p['status']=='LOST') if day_ticket else 0,
             'ticket_selections_pending':sum(1 for p in day_ticket['selections'] if p['status'] not in ('WON','LOST')) if day_ticket else 0}
    return {"day":selected.isoformat(),"matches":results,"summary":summary,"sources":sources,"notices":notices,"storage":"postgresql" if DATABASE_URL else "sqlite","updated_at":datetime.now(timezone.utc).isoformat()}


def schedule_settlement(day=None):
    """Pornește evaluarea în fundal (dedupe + throttle), fără a bloca citirea."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    if settle_lock.locked():
        return True
    task=asyncio.create_task(_settle_history_once(day))
    background_tasks.add(task); task.add_done_callback(background_tasks.discard)
    return True

async def maybe_settle_history(day=None):
    return schedule_settlement(day)

async def _settle_history_once(day=None):
    """Retry settlement at most every 5 min; rulează doar în fundal."""
    global last_history_settle_attempt
    if settle_lock.locked():
        return
    now_ts=datetime.now(timezone.utc).timestamp()
    if now_ts-last_history_settle_attempt < SETTLE_INTERVAL:
        return
    def pending_count():
        with db() as con:
            n=con.execute("""SELECT COUNT(*) AS n FROM predictions
                WHERE status='PENDING' AND julianday(kickoff) <= julianday('now')""").fetchone()['n']
            n+=con.execute("""SELECT COUNT(*) AS n FROM euro_predictions
                WHERE status='PENDING' AND julianday(kickoff) <= julianday('now')""").fetchone()['n']
        return n
    if not await asyncio.to_thread(pending_count):
        return
    last_history_settle_attempt=now_ts
    try:
        await asyncio.wait_for(settle_pending(day), timeout=25)
    except Exception:
        logger.warning('History settlement retry incomplete; automatic settlement will retry.')

async def settle_pending(day=None):
    global last_settlement
    async with settle_lock:
        # Do not query future matches. Keep DB transactions out of network awaits.
        with db() as con:
            if day is None:
                pending = con.execute("""SELECT DISTINCT match_id FROM predictions
                    WHERE status='PENDING' AND julianday(kickoff) <= julianday('now')
                    ORDER BY match_id""").fetchall()
            else:
                _, start, end = day_bounds(datetime.combine(day, datetime.min.time(), tzinfo=LOCAL_TZ))
                pending = con.execute("""SELECT DISTINCT match_id FROM predictions
                    WHERE status='PENDING' AND julianday(kickoff) <= julianday('now')
                    AND julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
                    ORDER BY match_id""", (start.isoformat(), end.isoformat())).fetchall()
        ids = [row["match_id"] for row in pending]
        changed = 0
        errors = 0
        # football-data v4 supports retrieving multiple match IDs at once.
        for start in range(0, len(ids), 25):
            batch = ids[start:start+25]
            try:
                data = await fd_get("/matches", {"ids": ",".join(map(str, batch))})
            except Exception as exc:
                errors += 1
                logger.warning("Settlement: API error: %s", exc)
                if isinstance(exc, HTTPException) and exc.status_code == 429:
                    break
                continue
            seen = set()
            remember_matches([m for m in data.get("matches", []) if m.get("id") in batch])
            for m in data.get("matches", []):
                match_id = m.get("id")
                if match_id not in batch:
                    continue
                seen.add(match_id)
                if m.get("status") != "FINISHED":
                    continue
                changed += settle_from_results([m])
            if set(batch) - seen:
                errors += 1
                logger.warning("Settlement: API omitted match IDs: %s", sorted(set(batch)-seen))
        euro_changed=await asyncio.wait_for(euro_model.settle_pending(sys.modules[__name__]),timeout=30)
        await asyncio.wait_for(ticket_odds.settle_quoted_europe(sys.modules[__name__]),timeout=20)
        try:
            highlightly_changed=await asyncio.wait_for(free_sources.highlightly_settle(sys.modules[__name__]),timeout=20)
        except Exception:
            highlightly_changed=0
            logger.warning('Highlightly settlement fallback incomplete.')
        try:
            espn_changed=await asyncio.wait_for(free_sources.espn_settle(sys.modules[__name__]),timeout=40)
        except Exception:
            espn_changed=0
            logger.warning('ESPN settlement fallback incomplete.')
        last_settlement = datetime.now(timezone.utc).isoformat()
        return {"euro_settled":euro_changed,"highlightly_settled":highlightly_changed,"espn_settled":espn_changed,"ok": errors == 0, "settled": changed, "matches_checked": len(ids),
                "errors": errors, "checked_at": last_settlement}

@app.post("/api/settle")
async def settle(x_admin_token: Optional[str]=Header(default=None)):
    require_admin(x_admin_token)
    return await settle_pending()

async def automatic_settlement():
    await asyncio.sleep(45)  # 6.11.5: citirile/precalcularea întâi
    while True:
        try:
            result = await asyncio.wait_for(settle_pending(),timeout=90)
            logger.info("Settlement automatic: %s", result)
        except Exception:
            logger.exception("Settlement automatic failed")
        schedule_ticket_notifications()
        await asyncio.sleep(SETTLE_INTERVAL)

def latest_refresh(today=None):
    today=today or day_bounds()[0]
    with db() as con:
        rows=con.execute('SELECT refreshed_at,status,details FROM refresh_log ORDER BY id DESC LIMIT 100').fetchall()
    for row in rows:
        try:
            info=json.loads(row['details'] or '{}')
            if isinstance(info,dict) and info.get('local_date')==today.isoformat() and info.get('model')==MODEL_VERSION:
                return {'status':row['status'],'updated_at':row['refreshed_at'],'details':info}
        except (ValueError,TypeError):
            continue
    return None


def today_ticket_missing(today):
    # 6.11.21: auto-vindecare zilnică. Baza SQLite de pe Render Free se
    # pierde la restart/redeploy; biletul zilei trebuie regenerat singur,
    # fără intervenție manuală, indiferent de jurnalul de refresh.
    try:
        with db() as con:
            row=con.execute('SELECT selections FROM daily_tickets WHERE local_date=?',(today.isoformat(),)).fetchone()
        return not row or not json.loads(row['selections'] or '[]')
    except Exception:
        return True


def refresh_due(today, now=None):
    now=now or datetime.now(timezone.utc)
    last=latest_refresh(today)
    if not last: return True
    if today_ticket_missing(today):
        stamp=utc(last['updated_at'])
        if not stamp: return True
        # Fără bilet azi: reîncearcă la 5 min (date lipsă/eroare) sau
        # 15 min (refresh OK dar nicio selecție eligibilă încă), nu la
        # 30/60 min ca înainte — altfel biletul lipsește ore întregi.
        wait=900  # 6.11.24: fără bilet azi reîncercăm la 15 min (5 min = refresh greu repetat, OOM/502)
        return (now-stamp).total_seconds()>=wait
    if pitch.KEY and last['details'].get('app_version') != APP_VERSION and last['status'] != 'ERROR': return True
    stamp=utc(last['updated_at'])
    if not stamp: return True
    # Retry failures/partial data; recheck an empty or completed schedule periodically
    # for newly listed fixtures. Published forecasts are immutable.
    interval=(EMPTY_REFRESH_INTERVAL if last['status']=='EMPTY' or (last['status']=='OK' and last['details'].get('fixtures')==0)
              else AUTO_RETRY_SECONDS if last['status']!='OK' else AUTO_RECHECK_SECONDS)
    return (now-stamp).total_seconds()>=interval


def refreshed_today(today):
    return not refresh_due(today)


def log_refresh_failure(exc):
    now=datetime.now(timezone.utc)
    detail=exc.detail if isinstance(exc,HTTPException) else 'Actualizare nereușită; verifică logurile serverului.'
    info={'local_date':day_bounds(now)[0].isoformat(),'model':MODEL_VERSION,'error':str(detail)}
    with db() as con:
        con.execute('INSERT INTO refresh_log(refreshed_at,status,details) VALUES(?,?,?)',(now.isoformat(),'ERROR',json.dumps(info,ensure_ascii=False)))


async def automatic_daily_refresh():
    await asyncio.sleep(5)  # 6.11.21: la pornire (restart/redeploy cu DB temporar pierdut) regenerăm biletul zilei imediat
    while True:
        try:
            if not refresh_lock.locked():
                # When a refresh is due, compare the whole available pool before publication.
                if refresh_due(day_bounds()[0]):
                    try:
                        result=await asyncio.wait_for(refresh(),timeout=REFRESH_DEADLINE_SECONDS+30)
                        logger.info('Daily refresh: %s',result)
                    except Exception as exc:
                        logger.exception('Daily refresh failed')
                        log_refresh_failure(exc)
                    finally:
                        await asyncio.wait_for(ticket_odds.collect(sys.modules[__name__]),timeout=8)
                        await asyncio.wait_for(asyncio.to_thread(publish_daily_ticket),timeout=20)
                else:
                    await asyncio.wait_for(ticket_odds.collect(sys.modules[__name__]),timeout=8)
                    await asyncio.wait_for(asyncio.to_thread(publish_daily_ticket),timeout=20)
        except Exception:
            logger.exception('Automatic refresh/ticket maintenance failed')
        schedule_ticket_notifications()
        schedule_precompute()
        gc.collect()
        await asyncio.sleep(300)  # 6.11.24: mentenanță la 5 min, nu 1 min (OOM/502 pe Render Free)


def evaluation_summary(rows):
    n = len(rows)
    wins = sum(r["status"] == "WON" for r in rows)
    matches = len({r["match_id"] for r in rows})
    return {"settled": n, "won": wins, "lost": n-wins, "matches": matches,
            "hit_rate": round(wins/n,4) if n else None,
            "mean_probability": round(sum(r["probability"] for r in rows)/n,4) if n else None,
            "brier_score": round(sum((r["probability"]-(r["status"]=="WON"))**2 for r in rows)/n,4) if n else None}


def calibration_summary(rows):
    # Observație prospectivă: numai predicțiile versiunii curente, salvate pre-meci.
    # Bins fixe, fără reantrenare sau ajustarea procentelor pe aceleași rezultate.
    bins = []
    for lo, hi in [(0.75,0.80),(0.80,0.85),(0.85,0.90),(0.90,0.95),(0.95,1.0)]:
        subset = [r for r in rows if lo <= r["probability"] and
                  (r["probability"] < hi or (hi == 1.0 and r["probability"] == hi))]
        summary = evaluation_summary(subset)
        bins.append({"label":f"{lo:.0%}–{hi:.0%}", **summary,
                     "gap": round(summary["hit_rate"]-summary["mean_probability"],4) if subset else None})
    overall = evaluation_summary(rows)
    return {"model_version":MODEL_VERSION, **overall, "bins":bins,
            "enough_volume":overall["matches"] >= MIN_CALIBRATION_MATCHES,
            "min_matches_for_review":MIN_CALIBRATION_MATCHES,
            "warning":"Comparație descriptivă, nu certificare a calibrării. Selecțiile din același meci sunt corelate; nu se ajustează automat procentele."}



# --- 6.3.0: statistici performanță 7/30/90, calibrare, export CSV ---
def _local_date_of(value):
    stamp = utc(value)
    return stamp.astimezone(LOCAL_TZ).date() if stamp else None


def unified_prediction_rows(con):
    """Rânduri comparabile: selecții selective + variante europene afișate."""
    rows = []
    for r in con.execute("SELECT * FROM predictions"):
        rows.append({
            'local_date': _local_date_of(r['kickoff']), 'kickoff': r['kickoff'],
            'competition': r['competition'] or 'Competiție nespecificată',
            'home_team': r['home_team'], 'away_team': r['away_team'],
            'market': r['market'], 'selection': r['selection'],
            'probability': r['probability'], 'status': r['status'],
            'actual_result': r['actual_result'], 'model_version': r['model_version'],
            'source': 'Model selectiv',
        })
    for r in con.execute("SELECT * FROM euro_predictions"):
        payload = json.loads(r['payload'])
        decorated = euro_model.decorate(sys.modules[__name__],
                                       {**payload, 'status': r['status'],
                                        'actual_result': r['actual_result']})
        variants = decorated.get('variants') or []
        items = variants if variants else [{'market': payload.get('market'),
                                            'selection': payload.get('selection'),
                                            'probability': payload.get('probability'),
                                            'status': r['status']}]
        for v in items:
            rows.append({
                'local_date': date.fromisoformat(r['local_date']), 'kickoff': r['kickoff'],
                'competition': payload.get('competition') or 'Competiție europeană',
                'home_team': payload.get('home_team'), 'away_team': payload.get('away_team'),
                'market': v.get('market'), 'selection': v.get('selection'),
                'probability': v.get('probability'), 'status': v.get('status') or 'PENDING',
                'actual_result': r['actual_result'],
                'model_version': payload.get('model_version'), 'source': 'PitchAPI / Europa',
            })
    return [r for r in rows if r['local_date'] is not None]


def _status_summary(rows):
    won = sum(1 for r in rows if r['status'] == 'WON')
    lost = sum(1 for r in rows if r['status'] == 'LOST')
    pending = len(rows) - won - lost
    settled = won + lost
    return {'total': len(rows), 'won': won, 'lost': lost, 'pending': pending,
            'settled': settled, 'hit_rate': round(won/settled, 4) if settled else None}


def _grouped_summaries(rows, key):
    groups = defaultdict(list)
    for r in rows:
        groups[str(r.get(key) or 'Nespecificat')].append(r)
    return [{key: name, **_status_summary(items)}
            for name, items in sorted(groups.items(),
                                      key=lambda kv: (-len(kv[1]), kv[0]))]


def calibration_buckets(rows):
    settled = [r for r in rows if r['status'] in ('WON', 'LOST')
               and isinstance(r.get('probability'), (int, float))]
    buckets = []
    for label, lo, hi in [('<80%', 0.0, 0.80), ('80–85%', 0.80, 0.85),
                          ('85–90%', 0.85, 0.90), ('90–95%', 0.90, 0.95),
                          ('95%+', 0.95, 1.000001)]:
        subset = [r for r in settled if lo <= r['probability'] < hi]
        won = sum(1 for r in subset if r['status'] == 'WON')
        hit = won/len(subset) if subset else None
        mean = (sum(r['probability'] for r in subset)/len(subset)) if subset else None
        buckets.append({
            'label': label, 'count': len(subset), 'won': won,
            'lost': len(subset)-won,
            'hit_rate': round(hit, 4) if hit is not None else None,
            'mean_probability': round(mean, 4) if mean is not None else None,
            'gap': round(hit-mean, 4) if hit is not None and mean is not None else None,
        })
    return buckets


def _history_stats_sync():
    """Performanță pe ultimele 7/30/90 de zile (inclusiv azi, ora României).

    Calibrarea este descriptivă: nu schimbă automat pragurile modelului.
    """
    today = day_bounds()[0]
    # 6.8.0: cache 5 minute, invalidat automat când se schimbă numărul
    # de pronosticuri/bilete/evaluate; prima deschidere nu mai recalculează.
    try:
        with db() as con:
            signature = con.execute(
                "SELECT (SELECT COUNT(*) FROM predictions),"
                "(SELECT COUNT(*) FROM predictions WHERE status IN ('WON','LOST')),"
                "(SELECT COUNT(*) FROM euro_predictions),"
                "(SELECT COUNT(*) FROM euro_predictions WHERE status IN ('WON','LOST')),"
                "(SELECT COUNT(*) FROM daily_tickets)").fetchone()
        stats_key = cache_key('history-stats-v1',
                              {'day': today.isoformat(),
                               'sig': '-'.join(str(x) for x in signature)})
        cached_stats = cache_read(stats_key)
        if cached_stats is not None:
            return cached_stats
    except Exception:
        stats_key = None
    with db() as con:
        rows = unified_prediction_rows(con)
        ticket_rows = con.execute(
            'SELECT * FROM daily_tickets WHERE local_date<=? ORDER BY local_date DESC',
            (today.isoformat(),)).fetchall()
        tickets = ticket_views(con, ticket_rows)
    periods = {}
    for days in (7, 30, 90):
        cutoff = today - timedelta(days=days-1)
        period_rows = [r for r in rows if cutoff <= r['local_date'] <= today]
        for r in period_rows:
            r['type'] = f"{r.get('market')}: {r.get('selection')}"
        period_tickets = [t for t in tickets
                          if cutoff.isoformat() <= t['local_date'] <= today.isoformat()]
        ticket_summary = _status_summary(period_tickets)
        ticket_summary['selections'] = _status_summary(
            [p for t in period_tickets for p in t['selections']])
        ticket_summary['clv'] = clv_summary(
            [p for t in period_tickets for p in t['selections']])
        periods[str(days)] = {
            'days': days, 'from': cutoff.isoformat(), 'to': today.isoformat(),
            'predictions': _status_summary(period_rows),
            'by_type': _grouped_summaries(period_rows, 'type'),
            'by_competition': _grouped_summaries(period_rows, 'competition'),
            'by_source': _grouped_summaries(period_rows, 'source'),
            'tickets': ticket_summary,
            'calibration': calibration_buckets(period_rows),
        }
    result = {'local_date': today.isoformat(), 'periods': periods,
            'note': 'Ratele sunt descriptive, pe eșantioane uneori mici și selecții corelate din același meci; calibrarea nu ajustează automat pragurile modelului și nu garantează rezultate viitoare.'}
    if stats_key:
        try:
            cache_write(stats_key, result, 300)
        except Exception:
            pass
    return result



@app.get('/api/history/stats')
async def history_stats():
    # 6.10.5: performanța pe perioade din payload precalculat; citirea
    # nu mai așteaptă calculul și nu arată mesaj de timeout peste date.
    today=day_bounds()[0]
    key=f'history-stats:{today.isoformat()}'
    if not await asyncio.to_thread(_payload_read_sync,key):
        # Prima citire: calcul din DB salvat, servit imediat.
        payload=await asyncio.to_thread(_history_stats_sync)
        payload=await asyncio.to_thread(_payload_store_sync,key,payload,today)
        entry=await asyncio.to_thread(_payload_read_sync,key)
        fetched=entry[0].isoformat() if entry else \
            datetime.now(timezone.utc).isoformat()
        return _tab_decorate(payload, fetched, True, False)
    return await precomputed_response(
        key, _build_history_stats_payload,
        {'local_date':today.isoformat(),'periods':{},
         'note':'Statisticile pe perioade se construiesc în fundal.'},
        ttl=300)

def _csv_safe(value):
    text = '' if value is None else str(value)
    return "'" + text if text[:1] in ('=', '+', '-', '@') else text


def _history_export_csv_sync():
    """Export CSV descărcabil: pronosticuri + selecțiile biletelor, fără secrete."""
    today = day_bounds()[0]
    with db() as con:
        rows = unified_prediction_rows(con)
        tickets = ticket_views(con, con.execute(
            'SELECT * FROM daily_tickets WHERE local_date<=? ORDER BY local_date',
            (today.isoformat(),)).fetchall())
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['record_type', 'local_date', 'kickoff', 'competition', 'home_team',
                     'away_team', 'market', 'selection', 'probability', 'status',
                     'actual_result', 'model_version', 'source', 'odds', 'bookmaker',
                     'fair_odds', 'edge_percent', 'first_odds', 'last_odds',
                     'closing_odds', 'clv_percent', 'beat_closing'])
    for r in sorted(rows, key=lambda x: (x['local_date'], str(x['kickoff']))):
        writer.writerow([_csv_safe(v) for v in (
            'prediction', r['local_date'].isoformat(), r['kickoff'], r['competition'],
            r['home_team'], r['away_team'], r['market'], r['selection'],
            r['probability'], r['status'], r['actual_result'], r['model_version'],
            r['source'], '', '', '', '', '', '', '', '', '')])
    for t in tickets:
        for x in t['selections']:
            writer.writerow([_csv_safe(v) for v in (
                'ticket_selection', t['local_date'], x.get('kickoff'), x.get('competition'),
                x.get('home_team'), x.get('away_team'), x.get('market'), x.get('selection'),
                x.get('probability'), x.get('status'), x.get('actual_result'),
                x.get('model_version'), x.get('source') or 'Biletul zilei',
                x.get('odds'), x.get('bookmaker'), x.get('fair_odds'),
                x.get('edge_percent'), x.get('first_odds'), x.get('last_odds'),
                x.get('closing_odds'), x.get('clv_percent'), x.get('beat_closing'))])
    return Response(output.getvalue(), media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition':
                             'attachment; filename="istoric-football-intelligence.csv"'})



@app.get('/api/history/export.csv')
async def history_export_csv():
    try:
        return await asyncio.wait_for(asyncio.to_thread(_history_export_csv_sync),timeout=25)
    except (asyncio.TimeoutError,TimeoutError):
        raise HTTPException(503,'Exportul durează prea mult momentan; încearcă din nou peste un minut. Datele sunt păstrate.')

def _stats_sync():
    with db() as con:
        total=con.execute("SELECT COUNT(*) n FROM predictions WHERE status IN ('WON','LOST')").fetchone()["n"]
        won=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='WON'").fetchone()["n"]
        lost=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='LOST'").fetchone()["n"]
        pending=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='PENDING'").fetchone()["n"]
        brier=con.execute("""SELECT AVG((probability - CASE WHEN status='WON' THEN 1.0 ELSE 0.0 END)*
            (probability - CASE WHEN status='WON' THEN 1.0 ELSE 0.0 END)) AS score
            FROM predictions WHERE status IN ('WON','LOST')""").fetchone()["score"]
        rows = [dict(r) for r in con.execute("""SELECT match_id,competition,status,probability,model_version,kickoff,market,selection,actual_result
            FROM predictions WHERE status IN ('WON','LOST') AND probability BETWEEN 0 AND 1
            AND julianday(source_updated) < julianday(kickoff) AND julianday(created_at) < julianday(kickoff)""")]
        for r in con.execute("SELECT * FROM euro_predictions"):
            p=json.loads(r['payload']);status=r['status']
            if status=='PENDING':pending+=1
            elif status in ('WON','LOST'):
                total+=1;won+=status=='WON';lost+=status=='LOST'
                rows.append({**p,'status':status,'actual_result':r['actual_result']})
        brier=sum((r['probability']-(r['status']=='WON'))**2 for r in rows)/len(rows) if rows else None
    leagues = defaultdict(list)
    for row in rows:
        leagues[row["competition"] or "Competiție nespecificată"].append(row)
    current = [r for r in rows if r["model_version"] == MODEL_VERSION]
    by_competition = [{"competition":name, **evaluation_summary(rs),
                       "current_model":evaluation_summary([r for r in rs if r["model_version"] == MODEL_VERSION])}
                      for name,rs in sorted(leagues.items())]
    return {"settled":total,"won":won,"lost":lost,"pending":pending,
            "by_competition":by_competition,"calibration":calibration_summary(current),
            "detail": performance_detail(rows),
            "by_model":[{"model_version":v, **evaluation_summary([r for r in rows if r["model_version"]==v])} for v in sorted({r["model_version"] for r in rows})],
            "brier_score":round(brier,4) if brier is not None else None,
            "hit_rate":round(won/total,4) if total else None,
            "warning":"Rata istorică nu garantează rezultate viitoare; selecțiile duplicate pe același meci nu sunt independente."}


# Context informativ, separat de modelul de pronosticuri 4.3.
context_lock = asyncio.Lock()
context_cache = {}
context_inflight = {}



@app.get("/api/stats")
async def stats():
    today=day_bounds()[0]
    return await tab_response('stats',{'day':today.isoformat()},300,
        lambda: asyncio.to_thread(_stats_sync),
        lambda: asyncio.to_thread(_stats_sync),
        validate=lambda d:isinstance(d,dict)
            and all(k in d for k in ('settled','won','lost','pending',
                                     'by_competition','calibration','detail')))

async def context_cached(today, kind, key, ttl, path, params):
    now = datetime.now(timezone.utc)
    for k, v in list(context_cache.items()):
        if k[0] != today or v[0] <= now:
            context_cache.pop(k, None)
    k = (today, kind, key)
    if k not in context_cache:
        job = context_inflight.get(k)
        if job is None or job.done():
            async def _fetch():
                data = await asyncio.wait_for(fd_get(path, params), timeout=9)
                fetched = datetime.now(timezone.utc)
                context_cache[k] = (fetched + timedelta(seconds=ttl), data, fetched)
                return context_cache[k][1:]
            job = asyncio.create_task(_fetch())
            context_inflight[k] = job
            job.add_done_callback(lambda _j, kk=k: context_inflight.pop(kk, None))
        return await asyncio.wait_for(asyncio.shield(job), timeout=12)
    return context_cache[k][1:]


def context_error(exc):
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    if isinstance(exc, httpx.HTTPStatusError):
        return f"Date indisponibile prin API (HTTP {exc.response.status_code})."
    return "Sursa de date nu a răspuns momentan."


def context_history(rows, cutoff):
    unique = {}
    for m in rows:
        t = utc(m.get('utcDate'))
        score = regulation_score(m)
        if (m.get('status') != 'FINISHED' or not t or t >= cutoff or score is None
                or not team_id(m, 'home') or not team_id(m, 'away') or m.get('id') is None):
            continue
        unique[m['id']] = m
    return sorted(unique.values(), key=lambda m: utc(m['utcDate']), reverse=True)


def context_result(m, tid):
    hg, ag = regulation_score(m)
    home = team_id(m, 'home') == tid
    gf, ga = (hg, ag) if home else (ag, hg)
    return {'date': m['utcDate'], 'home': (m.get('homeTeam') or {}).get('name'),
            'away': (m.get('awayTeam') or {}).get('name'), 'home_goals': hg, 'away_goals': ag,
            'gf': gf, 'ga': ga, 'venue': 'Acasă' if home else 'Deplasare',
            'result': 'V' if gf > ga else 'E' if gf == ga else 'Î',
            'competition': (m.get('competition') or {}).get('name')}


def context_summary(rows):
    n = len(rows)
    def mean(values):
        return round(sum(values) / n, 2) if n else None
    return {'n': n, 'won': sum(r['result']=='V' for r in rows),
            'draw': sum(r['result']=='E' for r in rows), 'lost': sum(r['result']=='Î' for r in rows),
            'gf': sum(r['gf'] for r in rows), 'ga': sum(r['ga'] for r in rows),
            'avg_gf': mean([r['gf'] for r in rows]), 'avg_ga': mean([r['ga'] for r in rows]),
            'over15': mean([r['gf']+r['ga'] >= 2 for r in rows]),
            'over25': mean([r['gf']+r['ga'] >= 3 for r in rows]),
            'btts': mean([r['gf']>0 and r['ga']>0 for r in rows]),
            'clean': mean([r['ga']==0 for r in rows])}


def context_team(rows, tid, name, limit=10):
    games = [context_result(m, tid) for m in rows if tid in (team_id(m,'home'), team_id(m,'away'))][:limit]
    return {'team': name, 'games': games, 'summary': context_summary(games),
            'home': context_summary([r for r in games if r['venue']=='Acasă']),
            'away': context_summary([r for r in games if r['venue']=='Deplasare'])}


def context_live(m, fetched):
    score = m.get('score') or {}
    # fullTime contains the current score while playing; not necessarily final.
    raw = score.get('fullTime') or {}
    h, a = raw.get('home'), raw.get('away')
    valid = type(h) is int and type(a) is int and h >= 0 and a >= 0
    status = m.get('status')
    if status in ('SCHEDULED','TIMED','POSTPONED','CANCELLED'):
        valid = False
    minute = m.get('minute')
    return {'status': status, 'home_goals': h if valid else None, 'away_goals': a if valid else None,
            'minute': minute if type(minute) is int and 0 <= minute <= 150 and status in ('IN_PLAY','PAUSED','LIVE') else None,
            'updated_at': m.get('lastUpdated'), 'fetched_at': fetched.isoformat()}


async def _daily_context_producer(view: str = 'form'):
    if view not in ('form','h2h','stats'):
        raise HTTPException(400, 'Tip de analiză necunoscut.')
    today, start, end = day_bounds()
    picks = await asyncio.to_thread(todays_standings_picks, start, end)
    out = {'local_date': today.isoformat(), 'matches': [], 'source':'football-data.org / API-Football',
           'history_days': HISTORY_DAYS}
    fixtures, errors = {}, {}
    for offset in range(0, len(picks), 25):
        batch = list(picks)[offset:offset+25]
        try:
            data, fetched = await context_cached(today,'fixtures',tuple(sorted(batch)),60,
                '/matches', {'ids': ','.join(map(str, batch))})
            fixtures.update({m['id']:(m,fetched) for m in data.get('matches',[])
                if m.get('id') in batch and in_day(m.get('utcDate'),start,end)})
        except Exception as exc:
            errors.update({mid:context_error(exc) for mid in batch})
    async def _one(mid, pick):
        item = {**pick}
        if mid not in fixtures:
            item['error'] = errors.get(mid, 'Meciul nu a fost returnat de API pentru ziua curentă.')
            return item
        m, fetched = fixtures[mid]
        item['kickoff'] = m['utcDate']
        if view == 'stats':
            item['live'] = context_live(m, fetched)
        h,a = team_id(m,'home'), team_id(m,'away')
        comp = m.get('competition') or {}
        code = comp.get('code') or comp.get('id')
        if not h or not a or not code:
            item['error'] = 'Identificatorii echipelor sau competiției lipsesc.'
            return item
        cutoff = min(utc(m['utcDate']), datetime.now(timezone.utc))
        if view == 'h2h':
            try:
                data,_ = await context_cached(today,'h2h',mid,3600,f'/matches/{mid}/head2head',{'limit':5})
                rows = context_history(data.get('matches',[]),cutoff)
                rows = [r for r in rows if {team_id(r,'home'),team_id(r,'away')} == {h,a}][:5]
                item['h2h'] = [context_result(r,h) for r in rows]
                item['h2h_summary'] = context_summary(item['h2h'])
                item['scope'] = 'Întâlniri directe disponibile prin API (maximum 5).'
                return item
            except Exception as exc:
                item['h2h_notice'] = 'Istoricul H2H extins nu este disponibil; se încearcă istoricul competiției.'
        try:
            data,_ = await context_cached(today,'history',str(code),900,f'/competitions/{code}/matches',{
                'status':'FINISHED','dateFrom':(today-timedelta(days=HISTORY_DAYS)).isoformat(),
                'dateTo':today.isoformat()})
            rows = context_history(data.get('matches',[]),cutoff)
            if view == 'h2h':
                direct = [r for r in rows if {team_id(r,'home'),team_id(r,'away')} == {h,a}][:5]
                item['h2h'] = [context_result(r,h) for r in direct]
                item['h2h_summary'] = context_summary(item['h2h'])
                item['scope'] = f'Maximum 5 întâlniri din competiția curentă, ultimele {HISTORY_DAYS} zile.'
            else:
                limit = 5 if view == 'form' else 10
                if any(sum(t in (team_id(r,'home'),team_id(r,'away')) for r in rows)<limit for t in (h,a)):
                    try:
                        national=bool(comp.get('national')) or str(code) in {'WC','EC','UNL','CA'}
                        rows=context_history(rows+await team_history(h,today,national)+await team_history(a,today,national),cutoff)
                        item['scope']=f'Ultimele maximum {limit} meciuri disponibile, inclusiv alte competiții.'
                    except Exception:
                        pass
                item['teams'] = [context_team(rows,h,pick['home_team'],limit),context_team(rows,a,pick['away_team'],limit)]
                item.setdefault('scope', f'Ultimele maximum {limit} meciuri în competiția curentă, din ultimele {HISTORY_DAYS} zile, înaintea meciului analizat.')
        except Exception as exc:
            item['error'] = context_error(exc)

    return item
    _sem=asyncio.Semaphore(4)
    async def _bounded(mid,pick):
        async with _sem:
            try:
                return await asyncio.wait_for(_one(mid,pick),timeout=15)
            except Exception:
                return {**pick,'error':'Datele meciului se încarcă în fundal; încearcă din nou.'}
    if picks:
        out['matches'].extend(await asyncio.gather(*(_bounded(mid,pick) for mid,pick in picks.items())))
    try:
        out['matches'].extend(await asyncio.wait_for(
            euro_context.context(sys.modules[__name__],today,start,end,view),timeout=12))
    except Exception:
        out.setdefault('notices',[]).append('Contextul european se încarcă în fundal.')
    out['source']='football-data.org / API-Football / PitchAPI'
    out['updated_at'] = datetime.now(timezone.utc).isoformat()
    return out


# 5.0: analiză explicativă, fără modificarea probabilităților modelului 4.3.0.


# --- 6.10.3: formă/H2H/statistici din date salvate, afișate imediat ---
_finished_cache = {'at': 0.0, 'rows': None}


def _saved_finished_matches(days=220):
    """Rezultate finale salvate local (saved_matches), fără rețea.

    6.10.5: cache în memorie 10 minute — înainte fiecare context/analiză
    rescana și re-parsa JSON-ul tuturor rezultatelor din 220 de zile.
    """
    now_ts = datetime.now(timezone.utc).timestamp()
    if _finished_cache['rows'] is not None and \
            now_ts - _finished_cache['at'] < 600:
        return _finished_cache['rows']
    since = (day_bounds()[0] - timedelta(days=days)).isoformat()
    out = []
    try:
        with db() as con:
            rows = con.execute(
                'SELECT payload FROM saved_matches WHERE finished=1 '
                'AND local_date>=? ORDER BY local_date', (since,)).fetchall()
    except Exception:
        return out
    for r in rows:
        try:
            m = json.loads(r['payload'])
        except Exception:
            continue
        if isinstance(m, dict) and regulation_score(m) is not None:
            out.append(m)
    _finished_cache.update(at=now_ts, rows=out)
    return out


_fdco_mem = {'at': 0.0, 'rows': None}


def _fdco_finished_matches():
    """Rezultate football-data.co.uk din cache, în formatul meciurilor
    salvate (6.10.5). Fără rețea pe calea citirii: dacă lipsesc,
    descărcarea pornește în fundal și apar la următoarea precalculare."""
    now_ts = datetime.now(timezone.utc).timestamp()
    if _fdco_mem['rows'] is not None and now_ts - _fdco_mem['at'] < \
            (600 if _fdco_mem['rows'] else 60):
        return _fdco_mem['rows']
    out = []
    try:
        rows = free_sources.fdco_results(sys.modules[__name__])
    except Exception:
        rows = []
    for r in rows or []:
        try:
            day = date.fromisoformat(r['date'])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({
            'id': f"fdco:{r['date']}:{r['home']}:{r['away']}",
            'utcDate': datetime.combine(
                day, datetime.min.time(),
                tzinfo=timezone.utc).isoformat(),
            'status': 'FINISHED', 'source': 'football-data.co.uk',
            'homeTeam': {'name': r['home']},
            'awayTeam': {'name': r['away']},
            'competition': {'name': r.get('competition')},
            'score': {'fullTime': {'home': r['home_goals'],
                                   'away': r['away_goals']}}})
    # 6.11.5: cache și pentru gol (60s prin at+rows=[] verificat
    # mai jos), altfel fiecare apel recitea DB-ul.
    _fdco_mem.update(at=now_ts, rows=out)
    return out


_all_finished_mem = {'at': 0.0, 'rows': None, 'key': None}


def _all_finished_matches():
    """Rezultate salvate + istorice football-data.co.uk, deduplicate
    pe dată/echipe/scor (cele salvate au prioritate).

    6.10.7: cache 10 minute — deduplicarea + team_key pe ~9.000 de
    rezultate la fiecare analiză/context făcea prima apăsare Analizează
    să depășească timeout-ul frontend (12s) pe serverul slab.
    """
    fdco = _fdco_finished_matches()
    cache_key_now = (len(fdco), fdco[0]['id'] if fdco else None,
                     fdco[-1]['id'] if fdco else None)
    now_ts = datetime.now(timezone.utc).timestamp()
    if _all_finished_mem['rows'] is not None and \
            _all_finished_mem['key'] == cache_key_now and \
            now_ts - _all_finished_mem['at'] < 600:
        return _all_finished_mem['rows']
    saved = _saved_finished_matches()
    seen = set()
    out = []
    for m in saved + fdco:
        t = utc(m.get('utcDate'))
        score = regulation_score(m)
        if not t or score is None:
            continue
        key = (t.date().isoformat(),
               free_sources.team_key(sys.modules[__name__],
                                     (m.get('homeTeam') or {}).get('name')),
               free_sources.team_key(sys.modules[__name__],
                                     (m.get('awayTeam') or {}).get('name')),
               score)
        if key in seen:
            continue
        seen.add(key)
        out.append(m)
    _all_finished_mem.update(at=now_ts, rows=out, key=cache_key_now)
    return out


_finished_index_mem = {'key': None, 'index': None}


def _finished_index(finished):
    """Index team_key -> meciuri, construit o dată per precalculare.

    Înainte, pentru fiecare echipă se rescana toată lista de rezultate
    și se recalcula team_key (normalizare Unicode) per meci.
    """
    cache_key_now = (len(finished),
                     finished[0].get('id') if finished else None,
                     finished[-1].get('id') if finished else None)
    if _finished_index_mem['index'] is not None and \
            _finished_index_mem['key'] == cache_key_now:
        return _finished_index_mem['index']
    index = defaultdict(list)
    for m in finished:
        hk = free_sources.team_key(sys.modules[__name__],
                                   (m.get('homeTeam') or {}).get('name'))
        ak = free_sources.team_key(sys.modules[__name__],
                                   (m.get('awayTeam') or {}).get('name'))
        entry = (m, hk, ak)
        if hk:
            index[hk].append(entry)
        if ak and ak != hk:
            index[ak].append(entry)
    _finished_index_mem.update(key=cache_key_now, index=index)
    return index


def _saved_team_games(finished, team_name, cutoff, limit=10, index=None):
    key = free_sources.team_key(sys.modules[__name__], team_name)
    games = []
    rows = (index.get(key, []) if index is not None else
            [(m, free_sources.team_key(
                sys.modules[__name__],
                (m.get('homeTeam') or {}).get('name')),
              free_sources.team_key(
                sys.modules[__name__],
                (m.get('awayTeam') or {}).get('name')))
             for m in finished])
    for m, hk, ak in rows:
        t = utc(m.get('utcDate'))
        if not t or (cutoff and t >= cutoff):
            continue
        home = (m.get('homeTeam') or {}).get('name')
        away = (m.get('awayTeam') or {}).get('name')
        if key not in (hk, ak):
            continue
        hg, ag = regulation_score(m)
        gf, ga = (hg, ag) if hk == key else (ag, hg)
        games.append({'date': m.get('utcDate'), 'home': home, 'away': away,
                      'home_goals': hg, 'away_goals': ag, 'gf': gf, 'ga': ga,
                      'venue': 'Acasă' if hk == key else 'Deplasare',
                      'result': 'V' if gf > ga else 'E' if gf == ga else 'Î',
                      'source': m.get('source') or 'Rezultate salvate',
                      'competition': (m.get('competition') or {}).get('name')})
    games.sort(key=lambda g: g['date'] or '', reverse=True)
    return games[:limit]


def _saved_team_block(finished, team_name, cutoff, limit, analysis_team=None, index=None):
    games = _saved_team_games(finished, team_name, cutoff, limit, index)
    if games:
        # 6.10.5: lista detaliată, sinteza și Acasă/Deplasare vin din
        # aceleași meciuri (salvate + istorice football-data.co.uk),
        # deci Peste 1,5/2,5, BTTS și clean sheet sunt calculate, cu
        # eșantionul afișat în summary.n.
        sources = sorted({g.get('source') for g in games if g.get('source')})
        return {'team': team_name, 'games': games,
                'summary': context_summary(games),
                'home': context_summary([g for g in games
                                         if g['venue'] == 'Acasă']),
                'away': context_summary([g for g in games
                                         if g['venue'] == 'Deplasare']),
                'sample': len(games),
                'source': ' + '.join(sources) or 'Rezultate salvate'}
    # Fără rezultate salvate: rezumatul din analiza salvată la publicare.
    if isinstance(analysis_team, dict):
        # 6.11.3: afișarea formei = ultimele 5 meciuri, nu 10.
        w = (analysis_team.get('windows') or {}).get('5') or \
            (analysis_team.get('windows') or {}).get('10') or {}
        n = w.get('n') or 0
        if n:
            gf_avg, ga_avg = w.get('gf'), w.get('ga')
            summary = {'n': n, 'won': w.get('wins') or 0,
                       'draw': w.get('draws') or 0, 'lost': w.get('losses') or 0,
                       'gf': round(gf_avg * n) if gf_avg is not None else 0,
                       'ga': round(ga_avg * n) if ga_avg is not None else 0,
                       'avg_gf': gf_avg, 'avg_ga': ga_avg,
                       'over15': None, 'over25': None, 'btts': None,
                       'clean': None}
            form = analysis_team.get('form')
            return {'team': team_name, 'games': [], 'summary': summary,
                    'home': context_summary([]), 'away': context_summary([]),
                    'form': form[-5:] if form and form != 'n/d' else None,
                    'source': 'Analiză salvată la publicare'}
    return {'team': team_name, 'games': [], 'summary': context_summary([]),
            'home': context_summary([]), 'away': context_summary([]),
            'source': 'Date salvate'}


def _saved_context_sync(view):
    """Formă/H2H/Statistici din date salvate: niciodată doar titluri."""
    today, start, end = day_bounds()
    finished = _all_finished_matches()
    index = _finished_index(finished)
    today_matches = {}
    try:
        for m in remembered_matches(today):
            today_matches[m.get('id')] = m
    except Exception:
        pass
    matches = []
    for pick in _saved_today_pick_matches():
        item = {k: pick.get(k) for k in
                ('match_id', 'home_team', 'away_team', 'kickoff',
                 'competition', 'max_probability')}
        cutoff = utc(pick.get('kickoff')) or datetime.now(timezone.utc)
        analysis = None
        if type(pick.get('match_id')) is int:
            try:
                analysis = stored_analysis(pick['match_id'])
            except Exception:
                analysis = None
        a_teams = (analysis or {}).get('teams') or []
        limit = 5 if view in ('form', 'h2h') else 10
        blocks = [
            _saved_team_block(finished, pick.get('home_team'), cutoff, limit,
                              a_teams[0] if len(a_teams) > 0 else None, index),
            _saved_team_block(finished, pick.get('away_team'), cutoff, limit,
                              a_teams[1] if len(a_teams) > 1 else None, index)]
        if view == 'h2h':
            hk = free_sources.team_key(sys.modules[__name__],
                                       pick.get('home_team'))
            ak = free_sources.team_key(sys.modules[__name__],
                                       pick.get('away_team'))
            direct = []
            for m, m_hk, m_ak in index.get(hk, []):
                t = utc(m.get('utcDate'))
                if not t or t >= cutoff:
                    continue
                if {m_hk, m_ak} != {hk, ak}:
                    continue
                hg, ag = regulation_score(m)
                home_is_pick = m_hk == hk
                gf, ga = (hg, ag) if home_is_pick else (ag, hg)
                direct.append({'date': m.get('utcDate'),
                               'home': (m.get('homeTeam') or {}).get('name'),
                               'away': (m.get('awayTeam') or {}).get('name'),
                               'home_goals': hg, 'away_goals': ag,
                               'gf': gf, 'ga': ga,
                               'venue': 'Acasă' if home_is_pick else 'Deplasare',
                               'result': 'V' if gf > ga else 'E' if gf == ga else 'Î',
                               'source': m.get('source') or 'Rezultate salvate',
                               'competition': (m.get('competition') or {}).get('name')})
            direct.sort(key=lambda g: g['date'] or '', reverse=True)
            item['h2h'] = direct[:5]
            item['h2h_summary'] = context_summary(item['h2h'])
            item['teams'] = blocks
            item['scope'] = (
                f"{len(item['h2h'])} întâlniri directe reale (rezultate "
                'salvate + istoric football-data.co.uk, sezoane anterioare), '
                'cu date, scoruri și bilanț.'
                if direct else
                'Nicio întâlnire directă găsită în rezultatele salvate '
                'sau în istoricul football-data.co.uk; mai jos este forma '
                'recentă a ambelor echipe.')
            if analysis and analysis.get('h2h_count') is not None:
                item['h2h_count_saved'] = analysis['h2h_count']
        else:
            item['teams'] = blocks
            item['scope'] = ('Formă și medii din rezultatele salvate / '
                             'analiza salvată; sursa externă se '
                             'reîmprospătează în fundal.')
        if view == 'stats':
            saved_m = today_matches.get(pick.get('match_id'))
            if saved_m:
                item['live'] = context_live(saved_m,
                                            datetime.now(timezone.utc))
            else:
                item['live'] = {'status': 'SCHEDULED', 'home_goals': None,
                                'away_goals': None, 'minute': None,
                                'updated_at': None,
                                'fetched_at': datetime.now(
                                    timezone.utc).isoformat()}
        matches.append(item)
    return {'local_date': today.isoformat(), 'matches': matches,
            'history_days': HISTORY_DAYS,
            'source': ('Rezultate salvate + istoric football-data.co.uk '
                       '+ analiză publicată'),
            'updated_at': datetime.now(timezone.utc).isoformat()}


def _context_has_data(payload):
    """6.10.5: validare ușoară pe payload.

    Înainte, când payload-ul extern avea doar titluri, validarea
    reconstruia tot contextul salvat (scanare rezultate + team_key per
    meci) — la fiecare citire, pe serverul slab. Acum verificăm doar
    payload-ul și existența meciurilor salvate (interogare ușoară).
    """
    if not _context_payload_has_data(payload):
        return False
    if payload.get('matches'):
        return True
    return not _saved_today_pick_matches()


@app.get('/api/context/today')
async def daily_context(view: str = 'form'):
    # 6.10.5: formă/H2H/statistici din payload precalculat în fundal;
    # citirea nu mai face interogări grele nici apeluri externe.
    if view not in ('form','h2h','stats'):
        raise HTTPException(400,'Tip de analiză necunoscut.')
    today=day_bounds()[0]
    key=f'context:{today.isoformat()}:{view}'
    if not await asyncio.to_thread(_payload_read_sync,key):
        # 6.10.5: prima citire construiește payload-ul salvat imediat
        # (DB + istoric din cache), îmbogățirea externă în fundal.
        payload=await asyncio.to_thread(_saved_context_sync,view)
        await asyncio.to_thread(_payload_store_sync,key,payload,today)
        _schedule_payload_build(key,lambda: _build_context_payload(view))
        return await _attach_profiles(_tab_decorate(
            payload, datetime.now(timezone.utc).isoformat(), False, True))
    skeleton={'local_date':today.isoformat(),'matches':[],
              'history_days':HISTORY_DAYS,'source':'Date salvate',
              'updated_at':datetime.now(timezone.utc).isoformat()}
    return await precomputed_response(
        key, lambda: _build_context_payload(view), skeleton, ttl=900)


def elo_ratings(games, national=False):
    ratings=defaultdict(lambda:1500.0); counts=defaultdict(int)
    for t,h,a,hg,ag,_ in sorted(games):
        expected=1/(1+10**((ratings[a]-ratings[h]-(0 if national else 60))/400))
        actual=1 if hg>ag else 0 if hg<ag else .5
        delta=20*(actual-expected)
        ratings[h]+=delta; ratings[a]-=delta; counts[h]+=1; counts[a]+=1
    return ratings,counts

def analysis_summary(m,games,mixed,national,now):
    h,a=team_id(m,'home'),team_id(m,'away'); ratings,counts=elo_ratings(games,national)
    def split(tid,side=None,limit=None):
        rows=[g for g in games if (tid in g[1:3] if side is None else g[side]==tid)]
        if limit: rows=rows[-limit:]
        values=[(g[3],g[4]) if g[1]==tid else (g[4],g[3]) for g in rows]
        n=len(rows)
        return {'n':n,'wins':sum(f>a for f,a in values),'draws':sum(f==a for f,a in values),'losses':sum(f<a for f,a in values),
                'gf':round(sum(f for f,a in values)/n,2) if n else None,'ga':round(sum(a for f,a in values)/n,2) if n else None}
    teams=[]
    for side,tid in [('home',h),('away',a)]:
        rows=[g for g in games if tid in g[1:3]]; kickoff=utc(m.get('utcDate'))
        teams.append({'name':(m.get(side+'Team') or {}).get('name'),'elo':round(ratings[tid]) if counts[tid]>=10 else None,'n':counts[tid],
                      'home':split(tid,1),'away':split(tid,2),'all':split(tid),
                      'windows':{str(n):split(tid,limit=n) for n in (5,10,20)},'form':team_form(games,tid)[1],
                      'rest_days':round((kickoff-rows[-1][0]).total_seconds()/86400,1) if rows and kickoff else None,
                      'games_7d':sum(bool(kickoff) and 0<(kickoff-g[0]).total_seconds()<=7*86400 for g in rows),
                      'games_14d':sum(0<=(now-g[0]).total_seconds()<14*86400 for g in rows)})
    return {'teams':teams,'sample':len(games),'mixed':mixed,'national':national,'as_of':now.isoformat(),
            'h2h_count':sum({g[1],g[2]}=={h,a} for g in games),'note':'ELO local orientativ: 1500 inițial, K=20, avantaj acasă 60 (0 pentru naționale). Nu este clasament global și nu modifică probabilitățile.'}

def save_analysis(m,games,mixed,national,now):
    if not games or utc(m.get('utcDate'))<=now: return
    data=analysis_summary(m,games,mixed,national,now)
    existing=stored_analysis(m['id'], supplemental=False)
    with db() as con:
        published=con.execute('SELECT id FROM predictions WHERE match_id=?',(m['id'],)).fetchone() is not None
    if published:
        if not analysis_complete(existing): save_supplemental_analysis(m['id'],data)
        return
    with db() as con:
        con.execute("""INSERT INTO match_analysis(match_id,updated_at,payload) VALUES(?,?,?)
            ON CONFLICT(match_id) DO UPDATE SET updated_at=excluded.updated_at,payload=excluded.payload
            WHERE NOT EXISTS (SELECT 1 FROM predictions WHERE predictions.match_id=excluded.match_id)""",
            (m['id'],now.isoformat(),json.dumps(data,ensure_ascii=False)))

def analysis_complete(data):
    if not isinstance(data,dict): return False
    teams=data.get('teams') or []
    try:
        return isinstance(teams,list) and len(teams)==2 and all(t.get('form') not in (None,'','n/d') and all(
            (t.get('windows') or {}).get(str(n),{}).get('n',0)>0 for n in (5,10,20)) for t in teams) and data.get('h2h_count') is not None
    except (AttributeError,TypeError): return False


def save_supplemental_analysis(mid,data):
    # Context recalculat, separat de fotografia originală și de pronosticul publicat.
    if not analysis_complete(data): return False
    data={**data,'supplemental':True}
    with db() as con:
        con.execute("""INSERT INTO match_analysis_extra(match_id,updated_at,payload) VALUES(?,?,?)
            ON CONFLICT(match_id) DO UPDATE SET updated_at=excluded.updated_at,payload=excluded.payload
            WHERE match_analysis_extra.updated_at<excluded.updated_at""",
            (mid,data['as_of'],json.dumps(data,ensure_ascii=False)))
    return True


def stored_analysis(mid, supplemental=True):
    with db() as con:
        row=con.execute('SELECT payload FROM match_analysis WHERE match_id=?',(mid,)).fetchone()
        def decode(record):
            try:
                value=json.loads(record['payload']) if record else None
                return value if isinstance(value,dict) and isinstance(value.get('teams'),list) and all(isinstance(t,dict) for t in value['teams']) else None
            except (TypeError,ValueError): return None
        original=decode(row)
        if supplemental and not analysis_complete(original):
            extra=decode(con.execute('SELECT payload FROM match_analysis_extra WHERE match_id=?',(mid,)).fetchone())
            if extra: return extra
    return original


analysis_fill_inflight={}
analysis_fill_retry={}

async def complete_match_analysis(m):
    mid=m['id']
    original=await asyncio.to_thread(stored_analysis,mid)
    if analysis_complete(original): return original,[]
    job=analysis_fill_inflight.get(mid)
    if job is None or job.done():
        job=asyncio.create_task(_complete_match_analysis_once(m))
        analysis_fill_inflight[mid]=job
        job.add_done_callback(lambda _j,kk=mid: analysis_fill_inflight.pop(kk,None))
    return await asyncio.wait_for(asyncio.shield(job),timeout=20)

async def _complete_match_analysis_once(m):
    mid=m['id']; original=await asyncio.to_thread(stored_analysis,mid)
    if analysis_complete(original): return original,[]
    now=datetime.now(timezone.utc); kickoff=utc(m.get('utcDate'))
    if not kickoff: return original,['Data meciului lipsește.']
    for k,(expiry,_) in list(analysis_fill_retry.items()):
        if expiry<=now: analysis_fill_retry.pop(k,None)
    if mid in analysis_fill_retry: return original,analysis_fill_retry[mid][1]
    cutoff=min(now,kickoff); today=cutoff.astimezone(LOCAL_TZ).date()
    comp=m.get('competition') or {}; name=str(comp.get('name') or '').casefold()
    national=bool(comp.get('national')) or str(comp.get('code')) in {'WC','EC','UNL','CA'} or any(x in name for x in ('nations league','european championship','world cup qualification','world cup qualifiers','copa america','africa cup of nations'))
    if 'club' in name: national=False
    notices=[]
    async def _hist(side):
        tid=team_id(m,side)
        if not tid:
            return [],'Identificator echipă indisponibil.'
        try:
            return await asyncio.wait_for(team_history(tid,today,national),timeout=12),None
        except Exception as exc:
            return [],f"Istoric {(m.get(side+'Team') or {}).get('name')}: {context_error(exc)}"
    rows=[]
    for part,notice in await asyncio.gather(_hist('home'),_hist('away')):
        rows.extend(part)
        if notice: notices.append(notice)
    def _build():
        games=historical_games(rows,cutoff,730 if national else 365,180 if national else 100)
        return analysis_summary(m,games,True,national,cutoff)
    data=await asyncio.to_thread(_build)
    if await asyncio.to_thread(save_supplemental_analysis,mid,data):
        return {**data,'supplemental':True},notices
    notices.append('Nu există suficiente rezultate verificabile pentru ambele echipe. Statisticile lipsă nu sunt inventate.')
    analysis_fill_retry[mid]=(now+timedelta(minutes=15),notices)
    return original,notices

def canonical_team(name):
    # Potrivire strictă, nu asociem cluburi prin similaritate aproximativă.
    return ' '.join(x for x in news_normalize(str(name or '')).split() if x not in {'fc','cf','afc','sc','ac','calcio','club'})

def af_match_id(m, raw):
    if type(m['id']) is int and m['id']<0: return -m['id']
    comp=(m.get('competition') or {}).get('code'); stamp=utc(m.get('utcDate'))
    if str(comp).startswith('AF_'):comp=AF_FD_CODES.get(int(comp.split('_')[1]),comp)
    found=[]
    for r in raw:
        f=r.get('fixture') or {}; league=r.get('league') or {}; teams=r.get('teams') or {}; ts=utc(f.get('date'))
        if not stamp or not ts or abs((stamp-ts).total_seconds())>900 or AF_FD_CODES.get(league.get('id'))!=comp: continue
        if all(canonical_team((m.get(side+'Team') or {}).get('name')) and canonical_team((m.get(side+'Team') or {}).get('name'))==canonical_team((teams.get(side) or {}).get('name')) for side in ('home','away')):
            if type(f.get('id')) is int: found.append(f['id'])
    return found[0] if len(set(found))==1 else None

def safe_stats(rows):
    wanted={'expected_goals':'xG','total shots':'Șuturi','shots on goal':'Șuturi pe poartă','corner kicks':'Cornere','yellow cards':'Cartonașe galbene','red cards':'Cartonașe roșii','fouls':'Faulturi','ball possession':'Posesie'}
    out=[]
    for r in rows or []:
        vals={wanted[x['type'].casefold()]:x.get('value') for x in r.get('statistics') or [] if isinstance(x.get('type'),str) and x['type'].casefold() in wanted}
        out.append({'team':(r.get('team') or {}).get('name'),'values':vals})
    return out

@app.get('/api/analysis/quota')
async def analysis_quota():
    return await tab_response('quota',{'kind':'analysis'},30,
        lambda: asyncio.to_thread(pitch.quota) if pitch.KEY else asyncio.to_thread(quota_status),
        {'configured':bool(pitch.KEY or AF_TOKEN)})


async def add_free_context(m, out):
    """6.5.0: ClubElo + Highlightly + sigle TheSportsDB, doar context.
    6.10.0: în paralel, fiecare cu deadline scurt."""
    home=(m.get('homeTeam') or {}).get('name'); away=(m.get('awayTeam') or {}).get('name')
    async def _elo():
        try: return await asyncio.wait_for(
            free_sources.clubelo_context(sys.modules[__name__],home,away),timeout=6)
        except Exception: return None
    async def _hl():
        try: return await asyncio.wait_for(
            free_sources.highlightly_context(sys.modules[__name__],m),timeout=6)
        except Exception: return None
    async def _profiles():
        try: return await asyncio.wait_for(
            free_sources.team_profiles(sys.modules[__name__],[home,away]),timeout=6)
        except Exception: return {}
    elo,hl,profiles=await asyncio.gather(_elo(),_hl(),_profiles())
    if elo: out['clubelo']=elo
    if hl:
        out['highlightly']={'source':hl['source'],'notice':hl.get('notice')}
        if hl.get('referee') and not out.get('referee_info'):
            out['referee_info']=hl['referee']
            if hl['referee'].get('name') and not out.get('referee'):
                out['referee']=hl['referee']['name']
        if hl.get('lineups') and not out.get('lineups'):
            out['lineups']=hl['lineups']
        if hl.get('injuries'):
            existing={(x.get('team'),x.get('player')) for x in out.get('injuries') or []}
            out['injuries']=(out.get('injuries') or [])+[x for x in hl['injuries']
                            if (x.get('team'),x.get('player')) not in existing]
        if hl.get('notice'):
            out.setdefault('notices',[]).append(hl['notice'])
    # 6.10.5: crest-urile din meci au prioritate peste TheSportsDB.
    merged=dict(profiles or {})
    merged.update(_crest_profiles_from_matches([m]))
    out['team_profiles']=merged
    out['profiles']=merged
    out['badges']={k:(v or {}).get('badge') for k,v in merged.items()}
    if not out.get('referee_info'):
        out['referee_info']=free_sources.parse_referee(
            {'referee':out.get('referee')}) or {
            'name':None,'stats':None,
            'note':'Arbitrul și statisticile lui (cartonașe/penalty-uri) nu '
                   'sunt disponibile în sursele gratuite conectate.'}
    return out

@app.get('/api/badges')
async def team_badges(teams: str = ''):
    # 6.10.5: sigle din payload precalculat, citire instantă. Numele
    # necunoscute primesc inițiale colorate și se rezolvă în fundal;
    # cererea nu mai așteaptă rețeaua TheSportsDB.
    names=[x.strip() for x in teams.split(',') if x.strip()][:40]
    if any(len(x)>80 for x in names):
        raise HTTPException(400,'Nume de echipă prea lung.')
    known=await asyncio.to_thread(_profiles_sync)
    # 6.10.5: crest football-data.org din programul salvat are prioritate.
    crests=await asyncio.to_thread(_today_crest_profiles_sync)
    profiles={}
    missing=[]
    for name in names:
        if crests.get(name):
            profiles[name]=crests[name]
            continue
        profile=known.get(name)
        if profile and profile.get('badge'):
            profiles[name]={**profile,'initials':clean_initials(name)}
        else:
            profiles[name]={**_initials_profile(name), **(profile or {}),
                            'initials':clean_initials(name), 'badge':None}
            missing.append(name)
    if missing:
        async def _resolve_missing():
            resolved = await free_sources.team_profiles(
                sys.modules[__name__], missing)
            merged = dict(known)
            merged.update({k: v for k, v in resolved.items() if v})
            merged.update(crests)
            today = day_bounds()[0]
            full = {n: {**(prof if prof and prof.get('badge') else
                          {**_initials_profile(n), **(prof or {})}),
                        'initials': clean_initials(n)}
                    for n, prof in merged.items()}
            await asyncio.to_thread(
                _payload_store_sync, 'badges:today',
                {'profiles': full,
                 'badges': {k: (v or {}).get('badge')
                            for k, v in full.items()},
                 'source': 'football-data.org (crest) / TheSportsDB (rezervă)',
                 'local_date': today.isoformat(),
                 'updated_at': datetime.now(timezone.utc).isoformat()},
                today)
            _profiles_mem.update(at=0.0, profiles={})
            return resolved
        job = _schedule_payload_build(
            'badges:resolve:' + ','.join(sorted(missing)),
            _resolve_missing)
        try:
            # Siglele nu blochează citirea: așteptăm foarte puțin,
            # altfel inițialele rămân și rezolvarea continuă în fundal.
            await asyncio.wait_for(asyncio.shield(job),
                                   timeout=min(TAB_WAIT_SECONDS, 0.2))
        except (asyncio.TimeoutError, TimeoutError):
            pass
        known = await asyncio.to_thread(_profiles_sync)
        for name in missing:
            profile = known.get(name)
            if profile and profile.get('badge'):
                profiles[name] = profile
        missing = [n for n in missing
                   if not (profiles.get(n) or {}).get('badge')]
    payload={'badges':{k:(v or {}).get('badge')
                       for k,v in profiles.items()},
             'profiles':profiles,'source':'football-data.org (crest) / TheSportsDB (rezervă)',
             'refreshing':bool(missing)}
    return JSONResponse(payload,
                        headers={'Cache-Control':'public, max-age=3600'})


@app.get('/api/history/backtest')
async def history_backtest():
    return JSONResponse(await free_sources.fdco_backtest(sys.modules[__name__]),
                        headers={'Cache-Control':'public, max-age=3600, stale-while-revalidate=86400'})


def _saved_analysis_payload(m, finished=None, index=None):
    """6.10.3: tot ce există salvat pentru un meci, cu surse marcate.
    Analiza avansată nu mai e goală când furnizorul detaliat lipsește."""
    home = (m.get('homeTeam') or {}).get('name')
    away = (m.get('awayTeam') or {}).get('name')
    out = {'match': m, 'analysis': None, 'clubelo': None,
           'weather': 'Meteo: indisponibilă',
           'notices': [], 'quota': {}, 'saved_predictions': [],
           'saved_form': [], 'sources': []}
    if type(m.get('id')) is int:
        try:
            out['analysis'] = stored_analysis(m['id'])
        except Exception:
            pass
        try:
            with db() as con:
                rows = con.execute(
                    'SELECT market,selection,probability,status,model_version '
                    'FROM predictions WHERE match_id=? '
                    'ORDER BY probability DESC', (m['id'],)).fetchall()
            out['saved_predictions'] = [
                {**dict(r), 'market_ro': _market_ro(r['market'],
                                                    r['selection'])}
                for r in rows]
        except Exception:
            pass
    if isinstance(m.get('id'), str):
        try:
            with db() as con:
                row = con.execute(
                    'SELECT payload,status FROM euro_predictions '
                    'WHERE match_id=?', (m['id'],)).fetchone()
            if row:
                payload = json.loads(row['payload'])
                out['euro_prediction'] = payload
                probs = payload.get('probabilities') or {}
                out['saved_predictions'] = [
                    {'market': '1X2', 'selection': k, 'probability': v,
                     'status': row['status'],
                     'model_version': payload.get('model_version')}
                    for k, v in probs.items() if v is not None]
        except Exception:
            pass
    # Formă/medii din rezultate salvate sau analiza salvată.
    try:
        if finished is None:
            finished = _all_finished_matches()
        if index is None:
            index = _finished_index(finished)
        cutoff = utc(m.get('utcDate')) or datetime.now(timezone.utc)
        a_teams = (out['analysis'] or {}).get('teams') or []
        out['saved_form'] = [
            _saved_team_block(finished, home, cutoff, 5,
                              a_teams[0] if len(a_teams) > 0 else None, index),
            _saved_team_block(finished, away, cutoff, 5,
                              a_teams[1] if len(a_teams) > 1 else None, index)]
    except Exception:
        pass
    # ClubElo doar din cache (fără rețea în fallback).
    try:
        for back in range(-1, 8):
            day = datetime.now(timezone.utc).date() - timedelta(days=back)
            snap = cache_read_stale(cache_key('clubelo-v1',
                                              {'day': day.isoformat()}))
            ratings = (snap or {}).get('ratings') or {}
            if ratings:
                hk = free_sources.team_key(sys.modules[__name__], home)
                ak = free_sources.team_key(sys.modules[__name__], away)
                h, a = ratings.get(hk), ratings.get(ak)
                if h or a:
                    out['clubelo'] = {
                        'source': 'ClubElo (cache)', 'date': snap.get('date'),
                        'home': {'team': home, 'elo': h['elo'] if h else None},
                        'away': {'team': away, 'elo': a['elo'] if a else None},
                        'difference': (h['elo'] - a['elo']) if h and a else None,
                        'note': 'Rating Elo ClubElo (context).'}
                break
    except Exception:
        pass
    # 6.10.5: crest football-data.org din meci întâi, TheSportsDB rezervă.
    profiles = _crest_profiles_from_matches([m])
    for name in (home, away):
        if not name or profiles.get(name):
            continue
        try:
            cached = cache_read_stale(cache_key(
                'thesportsdb-profile-v4',
                {'team': free_sources.team_key(sys.modules[__name__], name)}))
            profile = (cached or {}).get('profile') \
                if isinstance(cached, dict) else None
        except Exception:
            profile = None
        profiles[name] = profile if profile and profile.get('badge') \
            else {**_initials_profile(name), **(profile or {}),
                  'initials': clean_initials(name), 'badge': None}
    out['team_profiles'] = profiles
    out['profiles'] = profiles
    out['badges'] = {k: (v or {}).get('badge') for k, v in profiles.items()}
    if out['saved_predictions']:
        out['sources'].append('Probabilități salvate la publicare')
    if out['analysis']:
        out['sources'].append('Analiză salvată (ELO local, formă, medii)')
    if any((t.get('summary') or {}).get('n') for t in out['saved_form']):
        out['sources'].append('Rezultate salvate')
    if out.get('clubelo'):
        out['sources'].append('ClubElo')
    return out


def _merge_saved_analysis(out, m):
    """Producătorul extern nu pierde datele salvate."""
    try:
        saved = _saved_analysis_payload(m)
    except Exception:
        return out
    for key in ('saved_predictions', 'saved_form', 'sources',
                'euro_prediction'):
        if saved.get(key) and not out.get(key):
            out[key] = saved[key]
    if not out.get('analysis') and saved.get('analysis'):
        out['analysis'] = saved['analysis']
    if not out.get('clubelo') and saved.get('clubelo'):
        out['clubelo'] = saved['clubelo']
    profiles = dict(out.get('team_profiles') or {})
    for name, profile in (saved.get('team_profiles') or {}).items():
        if profile and profile.get('badge'):
            profiles[name] = profile
    if profiles:
        out['team_profiles'] = profiles
        out['profiles'] = profiles
        out['badges'] = {k: (v or {}).get('badge')
                         for k, v in profiles.items()}
    return out


async def _advanced_analysis_producer(mid: str):
    today,start,end=day_bounds()
    saved=await asyncio.to_thread(remembered_matches,today)+await asyncio.to_thread(remembered_pitch_matches,today)
    m=next((x for x in saved if str(x.get('id'))==str(mid)),None)
    if not m:
        data=await asyncio.wait_for(combined_schedule(today,start,end),timeout=10)
        m=next((x for x in data['matches']+data.get('context_matches',[]) if str(x.get('id'))==str(mid)),None)
    if not m: raise HTTPException(404,'Meciul nu este în programul zilei.')
    if m.get('source')=='PitchAPI':
        fs={m['id']:m}; hist,failures=await asyncio.wait_for(euro_context.history(sys.modules[__name__],today,fs),timeout=15)
        cutoff=min(datetime.now(timezone.utc),utc(m['utcDate']))
        games=[(utc(r['utcDate']),team_id(r,'home'),team_id(r,'away'),*regulation_score(r),1.) for r in reversed(context_history(hist,cutoff))]
        context=analysis_summary(m,games,True,False,cutoff) if games else None
        out={'match':m,'analysis':context,'weather':'Meteo: indisponibilă','notices':['Istoric cupe europene · scoruri furnizor.'], 'quota':pitch.quota()}
        if failures:out['notices'].append('Istoric parțial.')
        return _merge_saved_analysis(await add_free_context(m, await pitch.enrich(m,out)), m)
    context,context_notices=await complete_match_analysis(m)
    out={'match':m,'analysis':context,'weather':await asyncio.wait_for(weather_for_match(m),timeout=7),'notices':context_notices, 'quota':quota_status()}
    if not out['analysis']: out['notices'].append('Rating ELO disponibil după actualizarea analizei, când există istoric suficient.')
    if pitch.KEY:
        return _merge_saved_analysis(await add_free_context(m, await pitch.enrich(m,out)), m)
    if not AF_TOKEN:
        out['notices'].append('Detalii API-Football indisponibile; se afișează datele salvate și sursele gratuite.'); return _merge_saved_analysis(await add_free_context(m,out), m)
    try:
        raw=await af_get('/fixtures',{'date':today.isoformat(),'timezone':'Europe/Bucharest'},ttl=900)
        aid=af_match_id(m,raw)
        if aid is None:
            out['notices'].append('Nu există o asociere unică verificabilă cu API-Football.'); return _merge_saved_analysis(await add_free_context(m,out), m)
        details=await af_get('/fixtures',{'ids':str(aid),'timezone':'UTC'},ttl=900)
        r=next((x for x in details if (x.get('fixture') or {}).get('id')==aid),None)
        if not r: raise HTTPException(404,'Detaliile meciului lipsesc.')
        f=r.get('fixture') or {}; out['referee']=f.get('referee'); out['venue']=(f.get('venue') or {}).get('name')
        out['lineups']=[{'team':(x.get('team') or {}).get('name'),'formation':x.get('formation'),
                        'coach':(x.get('coach') or {}).get('name'), 'players':[(y.get('player') or {}).get('name') for y in x.get('startXI') or []]} for x in r.get('lineups') or []]
        out['statistics']=safe_stats(r.get('statistics'))
        try:
            injuries=await af_get('/injuries',{'fixture':aid},ttl=14400)
            out['injuries']=[{'team':(x.get('team') or {}).get('name'),'player':(x.get('player') or {}).get('name'), 'type':(x.get('player') or {}).get('type'),'reason':(x.get('player') or {}).get('reason')} for x in injuries]
        except Exception as exc: out['notices'].append('Accidentări/suspendări: '+context_error(exc))
        # Ultimele 5 rezultate disponibile per echipă, detalii în loturi de maximum 20.
        try:
            teams=r.get('teams') or {}; hist={}; ids=[]; cutoff=min(datetime.now(timezone.utc),utc(m['utcDate']))
            for side in ('home','away'):
                team=teams.get(side) or {}; tid=team.get('id')
                if not tid: continue
                rows=await af_get('/fixtures',{'team':tid,'last':10,'timezone':'UTC'},ttl=3600)
                valid=[x for x in rows if (x.get('fixture') or {}).get('status',{}).get('short')=='FT' and utc((x.get('fixture') or {}).get('date')) and utc(x['fixture']['date'])<cutoff]
                valid=sorted(valid,key=lambda x:utc(x['fixture']['date']),reverse=True)[:5]
                hist[tid]={'name':team.get('name'),'ids':[x['fixture']['id'] for x in valid]}; ids.extend(hist[tid]['ids'])
            ids=list(dict.fromkeys(ids)); rows=await af_get('/fixtures',{'ids':'-'.join(map(str,ids)),'timezone':'UTC'},ttl=21600) if ids else []
            metrics=[]
            for tid,info in hist.items():
                values=defaultdict(list)
                for x in rows:
                    if (x.get('fixture') or {}).get('id') not in info['ids']: continue
                    for block in x.get('statistics') or []:
                        if (block.get('team') or {}).get('id')!=tid: continue
                        for st in safe_stats([block])[0]['values'].items():
                            k,v=st
                            try:
                                if v is not None and not isinstance(v,bool): values[k].append(float(str(v).rstrip('%')))
                            except (ValueError,TypeError): pass
                    for block in x.get('statistics') or []:
                        if (block.get('team') or {}).get('id')==tid: continue
                        v=safe_stats([block])[0]['values'].get('xG')
                        try:
                            if v is not None: values['xGA'].append(float(v))
                        except (TypeError,ValueError): pass
                metrics.append({'team':info['name'],'matches':len(info['ids']),'values':{k:{'mean':round(sum(v)/len(v),2),'n':len(v)} for k,v in values.items() if v}})
            out['recent_statistics']=metrics
        except Exception as exc: out['notices'].append('Statistici istorice: '+context_error(exc))
    except Exception as exc: out['notices'].append('Detalii API-Football: '+context_error(exc))
    out['quota']=quota_status(); return _merge_saved_analysis(await add_free_context(m,out), m)

# Arhivă CSV: test retrospectiv ELO, fără cote și fără rescrierea pronosticurilor.
ARCHIVE_LEAGUES={'E0':'Premier League','SP1':'La Liga','D1':'Bundesliga','I1':'Serie A','F1':'Ligue 1'}
ARCHIVE_SEASONS={'2324','2425','2526'}


@app.get('/api/analysis/{mid}')
async def advanced_analysis(mid: str):
    # 6.10.5: prima apăsare servește instant analiza salvată (DB, fără
    # rețea), inclusiv ClubElo din cache; îmbogățirea externă rulează
    # în fundal. Înainte frontend-ul reîncerca pe refreshing și prima
    # apăsare putea dura ~51s.
    today=day_bounds()[0]
    key=f'analysis:{today.isoformat()}:{mid}'
    entry=await asyncio.to_thread(_payload_read_sync,key)
    if entry and _payload_needs_rebuild(key, entry[1]):
        # 6.10.7: payload vechi (fără ClubElo/câmpuri noi) nu se mai
        # servește ca final; reconstruim din date salvate acum.
        _precomp_mem.pop(key, None)
        entry=None
    if not entry:
        saved=await asyncio.to_thread(remembered_matches,today)
        saved+=await asyncio.to_thread(remembered_pitch_matches,today)
        match=next((x for x in saved if str(x.get('id'))==str(mid)),None)
        if match:
            payload=await asyncio.to_thread(_saved_analysis_payload,match)
            payload.setdefault('notices',[]).append(
                'Analiza completă se încarcă în fundal; se afișează '
                'datele salvate și sursele gratuite din cache.')
            await asyncio.to_thread(_payload_store_sync,key,payload,today)
            _schedule_payload_build(
                key, lambda: _build_analysis_payload(mid))
            return await _attach_profiles(_tab_decorate(
                payload, datetime.now(timezone.utc).isoformat(),
                False, True))
    skeleton={'match':{'id':mid},'analysis':None,
              'weather':'Meteo: indisponibilă',
              'notices':['Analiza salvată se construiește în fundal.'],
              'quota':{},'saved_predictions':[],'saved_form':[],
              'sources':[]}
    payload=await precomputed_response(
        key, lambda: _build_analysis_payload(mid), skeleton, ttl=900)
    if payload.get('match',{}).get('id')==mid and \
            not payload.get('saved_predictions') and \
            not payload.get('analysis'):
        # Meci necunoscut azi: după construcție tot nu există payload.
        entry=_precomp_mem.get(f'analysis:{today.isoformat()}:{mid}')
        if entry is None and not payload.get('refreshing'):
            raise HTTPException(404,'Meciul nu este în programul zilei.')
    return payload


def archive_eval(text):
    rows=[]
    for r in csv.DictReader(io.StringIO(text)):
        try:
            d=datetime.strptime(r['Date'],'%d/%m/%Y').date(); h=r['HomeTeam']; a=r['AwayTeam']; hg=int(r['FTHG']); ag=int(r['FTAG'])
            if h and a and h!=a and min(hg,ag)>=0: rows.append((d,h,a,hg,ag))
        except (KeyError,ValueError,TypeError): continue
    rows=sorted(set(rows)); ratings=defaultdict(lambda:1500.0); counts=defaultdict(int); errors=[]; baseline=[]
    # Toate predicțiile unei zile folosesc numai ratinguri din zilele anterioare.
    from itertools import groupby
    for d, group in groupby(rows,key=lambda x:x[0]):
        updates=defaultdict(float); inc=defaultdict(int)
        for _,h,a,hg,ag in group:
            expected=1/(1+10**((ratings[a]-ratings[h]-60)/400)); actual=1 if hg>ag else 0 if hg<ag else .5
            if min(counts[h],counts[a])>=10:
                errors.append((expected-actual)**2); baseline.append((1/(1+10**(-60/400))-actual)**2)
            delta=20*(actual-expected); updates[h]+=delta; updates[a]-=delta; inc[h]+=1; inc[a]+=1
        for t,v in updates.items(): ratings[t]+=v; counts[t]+=inc[t]
    return {'matches':len(rows),'evaluated':len(errors),'mse':round(sum(errors)/len(errors),4) if errors else None,'baseline_mse':round(sum(baseline)/len(baseline),4) if baseline else None,
            'ratings':[{'team':t,'elo':round(v),'n':counts[t]} for t,v in sorted(ratings.items(),key=lambda x:-x[1])]}

archive_lock=asyncio.Lock()
async def _analysis_archive_producer(league: str,season: str):
    if league not in ARCHIVE_LEAGUES or season not in ARCHIVE_SEASONS: raise HTTPException(400,'Campionat sau sezon neacceptat.')
    key=cache_key('archive_v2',{'league':league,'season':season})
    cached=cache_read(key)
    if cached is not None: return cached
    try:
        async with httpx.AsyncClient(timeout=20,follow_redirects=False) as client:
            r=await client.get(f'https://www.football-data.co.uk/mmz4281/{season}/{league}.csv'); r.raise_for_status()
        if len(r.content)>5_000_000: raise ValueError('CSV too large')
        text=r.content.decode('utf-8-sig',errors='replace')
        result=await asyncio.to_thread(archive_eval,text)
        result['selective']=await asyncio.to_thread(selective_backtest,text)
        if not result['matches']: raise ValueError('No rows')
    except Exception: raise HTTPException(502,'Arhiva CSV nu este disponibilă sau formatul nu este recunoscut.')
    result.update({'league':ARCHIVE_LEAGUES[league],'season':season,'source':'football-data.co.uk','note':'Test cronologic ELO al scorului rezultatului 1 / 0,5 / 0; MSE mai mic este mai bun. ELO este separat de testul retrospectiv al modelului 4.4.0.'})
    cache_write(key,result,30*86400); return result


# Statistici numai din selecțiile efectiv publicate înaintea startului.

@app.get('/api/analysis/archive/{league}/{season}')
async def analysis_archive(league: str,season: str):
    if league not in ARCHIVE_LEAGUES or season not in ARCHIVE_SEASONS:
        raise HTTPException(400,'Campionat sau sezon neacceptat.')
    return await tab_response('archive-eval',{'league':league,'season':season},86400,
        lambda: _analysis_archive_producer(league,season),
        {'league':ARCHIVE_LEAGUES[league],'season':season,'matches':0,'ratings':[]})

def performance_detail(rows, now=None):
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(LOCAL_TZ).date()
    dated = [(utc(r.get("kickoff")), r) for r in rows]
    dated = [(t.astimezone(LOCAL_TZ).date(),r) for t,r in dated if t and t<=now]
    periods = []
    for days in (7,30,90,365):
        rs = [r for d,r in dated if today-timedelta(days=days-1)<=d<=today]
        periods.append({"days":days,**evaluation_summary(rs)})
    def grouped(key):
        groups=defaultdict(list)
        for r in rows: groups[key(r)].append(r)
        return [{"label":k,**evaluation_summary(v)} for k,v in sorted(groups.items())]
    months=defaultdict(list)
    for d,r in dated: months[d.strftime("%Y-%m")].append(r)
    return {"periods":periods,"by_market":grouped(lambda r:_market_ro(r.get("market"),None)),
            "by_selection":grouped(lambda r:_market_ro(r.get("market"),r.get("selection"))),
            "monthly":[{"label":k,**evaluation_summary(v)} for k,v in sorted(months.items())[-24:]],
            "note":"Perioade după data locală a meciului. Nu sunt estimări ale profitului; lipsesc cotele istorice de la publicare."}

_MARKET_RO = {
    '1': 'Victorie gazde (1)', 'X': 'Egal (X)', '2': 'Victorie oaspeți (2)',
    '1X': 'Șansă dublă 1X', 'X2': 'Șansă dublă X2', '12': 'Șansă dublă 12',
    'Over 1.5': 'Peste 1,5 goluri', 'Over 2.5': 'Peste 2,5 goluri',
    'Under 2.5': 'Sub 2,5 goluri', 'Under 3.5': 'Sub 3,5 goluri',
    'BTTS Yes': 'Ambele marchează – Da',
    'BTTS No': 'Ambele marchează – Nu',
    'Home Over 0.5': 'Gazdele marchează',
    'Away Over 0.5': 'Oaspeții marchează',
}


_MARKET_NAME_RO = {
    'HOME_TEAM_TOTAL': 'Goluri gazde', 'Home goals': 'Goluri gazde',
    'AWAY_TEAM_TOTAL': 'Goluri oaspeți', 'Away goals': 'Goluri oaspeți',
    'TOTAL_GOALS': 'Total goluri', 'OVER_UNDER': 'Total goluri',
    'Over/Under': 'Total goluri', 'BTTS': 'Ambele marchează',
    'Both teams to score': 'Ambele marchează', '1X2': 'Rezultat final',
}


def _market_ro(market, selection):
    # 6.11.11: codurile tehnice din istoric (AWAY_TEAM_TOTAL: OVER_0.5)
    # nu ajung niciodata pe ecran; totul se traduce aici, pe server.
    m, s = str(market or ''), str(selection or '')
    if not s and m in _MARKET_NAME_RO:
        return _MARKET_NAME_RO[m]
    if s in _MARKET_RO and m not in ('HOME_TEAM_TOTAL', 'AWAY_TEAM_TOTAL'):
        return _MARKET_RO[s]
    if m in ('HOME_TEAM_TOTAL', 'Home goals') or s == 'Home Over 0.5':
        return 'Gazdele marchează' if s in ('OVER_0.5', 'Home Over 0.5', '') else 'Goluri gazde: ' + _market_ro('', s)
    if m in ('AWAY_TEAM_TOTAL', 'Away goals') or s == 'Away Over 0.5':
        return 'Oaspeții marchează' if s in ('OVER_0.5', 'Away Over 0.5', '') else 'Goluri oaspeți: ' + _market_ro('', s)
    if not s:
        return _MARKET_NAME_RO.get(m, _market_ro('', m) if m else 'Pronostic')
    for prefix, ro in (('OVER_', 'Peste '), ('Over ', 'Peste '),
                       ('UNDER_', 'Sub '), ('Under ', 'Sub ')):
        if s.startswith(prefix):
            return ro + s[len(prefix):].replace('.', ',') + ' goluri'
    if s in _MARKET_RO:
        return _MARKET_RO[s]
    text = f'{m} {s}'.strip().replace('_', ' ')
    for en, ro in (('HOME TEAM TOTAL', 'Goluri gazde'),
                   ('AWAY TEAM TOTAL', 'Goluri oaspeți'),
                   ('TOTAL GOALS', 'Total goluri'),
                   ('OVER UNDER', 'Total goluri'),
                   ('Over', 'Peste'), ('Under', 'Sub'),
                   ('goals', 'goluri'), ('Home', 'Gazde'),
                   ('Away', 'Oaspeți'), ('Draw', 'Egal'),
                   ('Win', 'Victorie')):
        text = text.replace(en, ro)
    return text or 'Pronostic'


def _saved_archive_sync(offset:int=0, limit:int=100, status:Optional[str]=None, q:str=""):
    if offset<0 or not 1<=limit<=200 or status not in (None,'WON','LOST','PENDING'):
        raise HTTPException(400,'Filtru sau paginare invalidă.')
    if len(q)>100: raise HTTPException(400,'Căutare prea lungă.')
    conditions=[]; params=()
    if status: conditions.append('status=?'); params+=(status,)
    if q.strip():
        conditions.append("(LOWER(home_team) LIKE LOWER(?) OR LOWER(away_team) LIKE LOWER(?) OR LOWER(COALESCE(competition,'')) LIKE LOWER(?))")
        term='%'+q.strip()+'%'; params+=(term,term,term)
    where=' WHERE '+' AND '.join(conditions) if conditions else ''
    # JSON payloads stay immutable; only project search fields for SQL pagination.
    def field(name):
        return "(CAST(payload AS jsonb)->>'"+name+"')" if DATABASE_URL else "json_extract(payload,'$."+name+"')"
    union="SELECT 'regular' kind, CAST(id AS TEXT) archive_id, kickoff, status, home_team, away_team, competition FROM predictions UNION ALL SELECT 'euro', match_id, kickoff, status, "+', '.join(field(n) for n in ('home_team','away_team','competition'))+" FROM euro_predictions"
    with db() as con:
        count=con.execute('SELECT COUNT(*) n FROM ('+union+') archive'+where,params).fetchone()['n']
        keys=con.execute('SELECT kind,archive_id FROM ('+union+') archive'+where+' ORDER BY kickoff DESC,kind,archive_id DESC LIMIT ? OFFSET ?',params+(limit,offset)).fetchall()
        rows=[]
        for kind in ('regular','euro'):
            ids=[r['archive_id'] for r in keys if r['kind']==kind]
            if not ids: continue
            table,col=('predictions','id') if kind=='regular' else ('euro_predictions','match_id')
            args=[int(x) for x in ids] if kind=='regular' else ids
            fetched=con.execute('SELECT * FROM '+table+' WHERE '+col+' IN ('+','.join('?' for _ in args)+')',args).fetchall()
            lookup={str(r[col]):dict(r) if kind=='regular' else euro_model.decorate(sys.modules[__name__],{**json.loads(r['payload']),'status':r['status'],'actual_result':r['actual_result']}) for r in fetched}
            rows.extend((kind,key,value) for key,value in lookup.items())
    lookup={(kind,key):value for kind,key,value in rows}
    predictions=[]
    for r in keys:
        item=dict(lookup[(r['kind'],r['archive_id'])])
        # 6.10.5: fiecare intrare are statut + etichetă, chiar dacă
        # rândurile vechi au status lipsă/invalid în DB.
        if item.get('status') not in ('WON','LOST','PENDING'):
            item['status']='PENDING'
        item['status_label']={'WON':'Corect','LOST':'Greșit',
                              'PENDING':'În așteptare'}[item['status']]
        for variant in item.get('variants') or []:
            if variant.get('status') not in ('WON','LOST','PENDING'):
                variant['status']=item['status']
            variant['status_label']={'WON':'Corect','LOST':'Greșit',
                                     'PENDING':'În așteptare'}[variant['status']]
        # 6.10.7: ambele echipe în rândul principal chiar pentru
        # payload-uri euro vechi cu chei alternative; piață în română.
        item['home_team'] = (item.get('home_team') or item.get('home')
                             or (item.get('homeTeam') or {}).get('name')
                             or 'Gazde')
        item['away_team'] = (item.get('away_team') or item.get('away')
                             or (item.get('awayTeam') or {}).get('name')
                             or 'Oaspeți')
        item['market_ro'] = _market_ro(item.get('market'),
                                       item.get('selection'))
        for variant in item.get('variants') or []:
            variant['market_ro'] = _market_ro(variant.get('market'),
                                              variant.get('selection'))
        predictions.append(item)
    _attach_items=[]
    for item in predictions:
        if item.get('variants'):
            for v in item['variants']:
                for k in ('match_id','kickoff','home_team','away_team','competition'):
                    v.setdefault(k,item.get(k))
                _attach_items.append(v)
        elif item.get('probability') is not None:
            _attach_items.append(item)
    if _attach_items:
        attach_cached_signals(_attach_items)
    return {'total':count,'offset':offset,'limit':limit,'predictions':predictions}


@app.get('/api/archive/saved')
async def saved_archive(offset:int=0, limit:int=100, status:Optional[str]=None, q:str=""):
    limit=max(1,min(100,limit))
    return await tab_response('archive-saved',
        {'offset':offset,'limit':limit,'status':status or '','q':q},60,
        lambda: asyncio.to_thread(_saved_archive_sync,offset,limit,status,q),
        lambda: asyncio.to_thread(_saved_archive_sync,offset,limit,status,q),
        validate=lambda d:isinstance(d,dict) and isinstance(d.get('predictions'),list)
            and isinstance(d.get('total'),int)
            and (d['total']>0 and (len(d['predictions'])>0 or offset>=d['total'])
                 or (d['total']==0 and not q and not status and not _saved_count(
                     'SELECT (SELECT COUNT(*) FROM predictions)+'
                     '(SELECT COUNT(*) FROM euro_predictions)'))))

def _export_archive_sync():
    # Public data only, same predictions as the public archive. No credentials or cache.
    with db() as con:
        rows=[dict(r) for r in con.execute('SELECT * FROM predictions ORDER BY id')]
        tickets=ticket_views(con,con.execute('SELECT * FROM daily_tickets ORDER BY local_date').fetchall())
        euro=[{**json.loads(r['payload']),'status':r['status'],'actual_result':r['actual_result']} for r in con.execute('SELECT * FROM euro_predictions ORDER BY kickoff')]
    return JSONResponse({'format':'football-predictions-v1','euro_predictions':euro,'exported_at':datetime.now(timezone.utc).isoformat(),'predictions':rows,'daily_tickets':tickets},headers={'Content-Disposition':'attachment; filename="istoric-pronosticuri.json"','Cache-Control':'no-store'})



@app.get('/api/archive/export')
async def export_archive():
    try:
        return await asyncio.wait_for(asyncio.to_thread(_export_archive_sync),timeout=25)
    except (asyncio.TimeoutError,TimeoutError):
        raise HTTPException(503,'Exportul durează prea mult momentan; încearcă din nou peste un minut. Datele sunt păstrate.')

def _history_backup_sync():
    """Copie completă descărcabilă a istoricului (6.8.0).

    Pronosticuri, euro, bilete cu selecții și revizuiri, fără secrete,
    fără cache și fără chei API. Programarea săptămânală se face separat;
    aici e doar exportul, oricând, dintr-un click.
    """
    with db() as con:
        predictions_rows=[dict(r) for r in con.execute('SELECT * FROM predictions ORDER BY id')]
        euro_rows=[]
        for r in con.execute('SELECT * FROM euro_predictions ORDER BY kickoff'):
            row=dict(r)
            try:
                row['payload']=json.loads(row['payload'])
            except (ValueError,TypeError):
                pass
            euro_rows.append(row)
        ticket_rows=[]
        for r in con.execute('SELECT * FROM daily_tickets ORDER BY local_date'):
            row=dict(r)
            for field in ('selections','revision'):
                try:
                    row[field]=json.loads(row[field]) if row.get(field) else None
                except (ValueError,TypeError):
                    pass
            ticket_rows.append(row)
        try:
            tickets=ticket_views(con,con.execute(
                'SELECT * FROM daily_tickets ORDER BY local_date').fetchall())
        except Exception:
            tickets=[]  # tabelele brute de mai sus sunt copia completă
        # 6.11.13: backupul include TOATE pronosticurile afișate azi
        # (payload precalculat), nu doar rândurile deja salvate în tabel.
        # La prânz backupul avea 5 azi, deși pe ecran erau 65: refresh-ul
        # nu terminase salvarea. Îmbinare insert-only, fără duplicate.
        seen={(r.get('match_id'),r.get('market'),r.get('selection'))
              for r in predictions_rows}
        try:
            payload_rows=con.execute(
                "SELECT payload FROM tab_payloads WHERE payload_key LIKE "
                "'predictions:%:TODAY' OR payload_key LIKE "
                "'predictions:%:ALL'").fetchall()
        except Exception:
            payload_rows=[]
        for prow in payload_rows:
            try:
                payload=json.loads(prow['payload'])
            except Exception:
                continue
            for item in (payload.get('predictions') or []):
                if not isinstance(item,dict): continue
                key=(item.get('match_id'),item.get('market'),
                     item.get('selection'))
                if not all(key) or key in seen: continue
                seen.add(key)
                predictions_rows.append({
                    'id':item.get('id'),'match_id':item.get('match_id'),
                    'kickoff':item.get('kickoff'),
                    'home_team':item.get('home_team'),
                    'away_team':item.get('away_team'),
                    'competition':item.get('competition'),
                    'market':item.get('market'),
                    'selection':item.get('selection'),
                    'probability':item.get('probability'),
                    'confidence':item.get('confidence'),
                    'rationale':item.get('rationale'),
                    'source_updated':item.get('source_updated'),
                    'status':item.get('status') or 'PENDING',
                    'actual_result':item.get('actual_result'),
                    'created_at':item.get('created_at'),
                    'model_version':item.get('model_version') or MODEL_VERSION,
                    'backup_source':'payload_afisat'})
    tables={'predictions':predictions_rows,'euro_predictions':euro_rows,
            'daily_tickets':ticket_rows}
    checksum=hashlib.sha256(json.dumps(
        tables,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()
    return JSONResponse({
        'format':'football-history-backup-v2',
        'app_version':APP_VERSION,
        'exported_at':datetime.now(timezone.utc).isoformat(),
        'counts':{k:len(v) for k,v in tables.items()},
        'checksum_sha256':checksum,
        'instructions':('Păstrează fișierul într-un loc sigur (ex. Google Drive). '
                        'Conține tot istoricul: pronosticuri, estimări europene, '
                        'bilete cu selecții și revizuiri. Nu conține parole sau '
                        'chei API. Pentru restaurare, datele se reimportă în '
                        'aceleași tabele (predictions, euro_predictions, '
                        'daily_tickets); verifică checksum-ul SHA-256 al '
                        'câmpului tables înainte de import.'),
        'tables':tables,
        'daily_tickets_view':tickets,
    },headers={'Content-Disposition':'attachment; filename="istoric-complet-football.json"',
               'Cache-Control':'no-store'})


@app.get('/api/history/backup.json')
async def history_backup():
    try:
        return await asyncio.wait_for(asyncio.to_thread(_history_backup_sync),timeout=25)
    except (asyncio.TimeoutError,TimeoutError):
        raise HTTPException(503,'Copia de siguranță durează prea mult momentan; încearcă din nou peste un minut. Datele sunt păstrate.')

@app.get('/api/admin/backup')
def admin_backup(x_admin_token:Optional[str]=Header(default=None)):
    require_admin(x_admin_token)
    # One transaction. PostgreSQL uses a consistent repeatable-read snapshot.
    with db() as con:
        if DATABASE_URL: con.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        else: con.execute('BEGIN')
        tables={name:[dict(r) for r in con.execute('SELECT * FROM '+name)] for name in ('predictions','prediction_revisions','refresh_log','match_analysis','match_analysis_extra','api_usage','pitch_team_links','daily_tickets','saved_matches','saved_pitch_matches','euro_predictions')}
    return JSONResponse({'format':'football-backup-v1','created_at':datetime.now(timezone.utc).isoformat(),'tables':tables},headers={'Content-Disposition':'attachment; filename="football-backup.json"','Cache-Control':'no-store'})


def selective_backtest(text):
    # Dates only in CSV: never train on same-day matches. No changes to live DB.
    from itertools import groupby
    matches=[]; unique=set()
    for row in csv.DictReader(io.StringIO(text)):
        try:
            d=datetime.strptime(row['Date'],'%d/%m/%Y').replace(tzinfo=timezone.utc)
            h,a=row['HomeTeam'].strip(),row['AwayTeam'].strip(); hg,ag=int(row['FTHG']),int(row['FTAG'])
            if not h or not a or h==a or min(hg,ag)<0 or (d,h,a) in unique: continue
            unique.add((d,h,a)); matches.append({'id':len(matches)+1,'utcDate':d.isoformat(),'status':'FINISHED','homeTeam':{'id':h,'name':h},'awayTeam':{'id':a,'name':a},'competition':{'type':'LEAGUE'},'score':{'duration':'REGULAR','fullTime':{'home':hg,'away':ag}}})
        except (KeyError,ValueError,TypeError,AttributeError): continue
    matches.sort(key=lambda m:m['utcDate']); previous=[]; evaluated=[]
    for stamp,group in groupby(matches,key=lambda m:m['utcDate']):
        group=list(group); cutoff=utc(stamp)
        games=historical_games(previous,cutoff); recent=historical_games(previous,cutoff,90,35)
        if len(games)>=MIN_COMPETITION_MATCHES:
            fit=fit_strengths(games); rf=fit_strengths(recent)
            for m in group:
                for pick in choose_picks(m,games,fit,recent_fit=rf):
                    won=prediction_won(pick['market'],pick['selection'],*regulation_score(m))
                    if won is not None: evaluated.append({**pick,'match_id':m['id'],'status':'WON' if won else 'LOST'})
        previous.extend(group)
    selected_matches=len({p['match_id'] for p in evaluated})
    return {**evaluation_summary(evaluated),'fixtures':len(matches),'not_selected':len(matches)-selected_matches,
            'coverage':round(selected_matches/len(matches),4) if matches else None,'calibration':calibration_summary(evaluated),
            'note':'Test cronologic 4.4.0, numai date din zilele anterioare; un singur sezon, fără loturi sau informații de la ora publicării. Fără selecții în perioada de încălzire. Nu dovedește performanța viitoare.'}


@app.get('/api/pitch/quota')
async def pitch_quota():
    return await tab_response('quota',{'kind':'pitch'},30,
        lambda: asyncio.to_thread(pitch.quota),{'configured':bool(pitch.KEY)})

async def _pitch_day_producer(day):
    return {'matches':await pitch.fixtures(day)}

@app.get('/api/pitch/date/{day}')
async def pitch_day(day: date):
    today=datetime.now(timezone.utc).date()
    if not today-timedelta(days=730)<=day<=today+timedelta(days=365): raise HTTPException(400,'Dată în afara intervalului de explorare.')
    return await tab_response('pitch-date',{'day':day.isoformat()},300,
        lambda: _pitch_day_producer(day),{'matches':[]})

@app.get('/api/pitch/leagues')
async def pitch_leagues():
    return await tab_response('pitch-leagues',{},3600,
        lambda: pitch.get('/leagues',ttl=86400),{'leagues':[]})

@app.get('/api/pitch/league/{lid}')
async def pitch_league(lid:str,season:Optional[str]=None):
    pitch.valid_id(lid,'l'); params={'status':'all'}
    if season:
        if not re.fullmatch(r'20[0-9]{2}(/20[0-9]{2})?',season): raise HTTPException(400,'Sezon invalid.')
        year=datetime.now(timezone.utc).year
        if int(season[:4])<year-2 or int(season[:4])>year+1: raise HTTPException(400,'Sezon în afara intervalului gratuit.')
        params['season']=season
    return await tab_response('pitch-league',{'lid':lid,'season':season or ''},900,
        lambda: pitch.get('/leagues/'+lid+'/matches',params,1800),{'matches':[]})

@app.get('/api/pitch/match/{mid}/{part}')
async def pitch_match(mid:str,part:str):
    return await tab_response('pitch-match',{'mid':mid,'part':part},
        30 if part=='live' else 600,
        lambda: pitch.section(mid,part),{'notice':'Secțiunea se încarcă în fundal.'})

@app.get('/api/pitch/profile/{kind}/{pid}')
async def pitch_profile(kind:str,pid:str):
    if kind not in ('teams','players','leagues'): raise HTTPException(400,'Tip necunoscut.')
    pitch.valid_id(pid,{'teams':'t','players':'p','leagues':'l'}[kind])
    return await tab_response('pitch-profile',{'kind':kind,'pid':pid},3600,
        lambda: pitch.get('/'+kind+'/'+pid,ttl=86400),{'notice':'Profilul se încarcă în fundal.'})

@app.get('/api/pitch/item/{mid}/{kind}/{pid}')
async def pitch_item(mid:str,kind:str,pid:str):
    pitch.valid_id(mid,'m'); routes={'shot':('s','shots/',''),'player':('p','players/',''),'player_halves':('p','players/','/halves'),'player_shots':('p','players/','/shots'),'player_advanced':('p','advanced/players/','')}
    if kind not in routes: raise HTTPException(400,'Tip necunoscut.')
    prefix,before,after=routes[kind]; pitch.valid_id(pid,prefix)
    return await tab_response('pitch-item',{'mid':mid,'kind':kind,'pid':pid},900,
        lambda: pitch.get('/matches/'+mid+'/'+before+pid+after),
        {'notice':'Detaliile se încarcă în fundal.'})
