import os, json, math, sqlite3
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
app = FastAPI(title="Football Intelligence AI", version="3.0.0")
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")

def db():
    con = sqlite3.connect(DB_PATH)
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
init_db()

async def fd_get(path, params=None):
    if not FD_TOKEN:
        raise HTTPException(503, "Lipsește FOOTBALL_DATA_TOKEN. Adaugă tokenul gratuit în variabilele de mediu.")
    async with httpx.AsyncClient(timeout=25) as client:
        r = await client.get(FD_BASE + path, params=params,
                             headers={"X-Auth-Token": FD_TOKEN})
    if r.status_code == 429:
        raise HTTPException(429, "Limită API atinsă. Datele existente au fost păstrate.")
    if r.status_code == 403:
        raise HTTPException(403, "Competiția sau informația nu este inclusă în planul API.")
    r.raise_for_status()
    return r.json()

def poisson(lam, k):
    return math.exp(-lam) * (lam ** k) / math.factorial(k)

def model_from_table(home, away):
    # Transparent baseline model using league goals-for/against per match.
    hp = max(1, home.get("playedGames") or 1)
    ap = max(1, away.get("playedGames") or 1)
    h_scored = (home.get("goalsFor") or 0) / hp
    h_conceded = (home.get("goalsAgainst") or 0) / hp
    a_scored = (away.get("goalsFor") or 0) / ap
    a_conceded = (away.get("goalsAgainst") or 0) / ap
    home_xg = max(0.25, min(3.2, 0.58 * h_scored + 0.42 * a_conceded + 0.22))
    away_xg = max(0.20, min(3.0, 0.58 * a_scored + 0.42 * h_conceded))
    p = {(i,j): poisson(home_xg,i)*poisson(away_xg,j)
         for i in range(8) for j in range(8)}
    p1 = sum(v for (i,j),v in p.items() if i>j)
    px = sum(v for (i,j),v in p.items() if i==j)
    p2 = sum(v for (i,j),v in p.items() if i<j)
    over15 = sum(v for (i,j),v in p.items() if i+j>=2)
    over25 = sum(v for (i,j),v in p.items() if i+j>=3)
    btts = sum(v for (i,j),v in p.items() if i>0 and j>0)
    return {"1":p1,"X":px,"2":p2,"1X":p1+px,"X2":px+p2,
            "12":p1+p2,"Over 1.5":over15,"Over 2.5":over25,
            "Under 2.5":1-over25,"BTTS Yes":btts,"BTTS No":1-btts,
            "home_lambda":home_xg,"away_lambda":away_xg}

def choose_picks(match, table_by_id):
    h = table_by_id.get((match.get("homeTeam") or {}).get("id"))
    a = table_by_id.get((match.get("awayTeam") or {}).get("id"))
    if not h or not a:
        return []
    probs = model_from_table(h, a)
    markets = [
        ("1X2", max(("1","X","2"), key=lambda k: probs[k])),
        ("Double chance", max(("1X","X2","12"), key=lambda k: probs[k])),
        ("Over/Under", max(("Over 1.5","Over 2.5","Under 2.5"),
                           key=lambda k: probs[k] if k != "Over 2.5" else probs[k])),
        ("BTTS", max(("BTTS Yes","BTTS No"), key=lambda k: probs[k]))
    ]
    out = []
    for market, selection in markets:
        prob = probs[selection]
        # Avoid pretending a high raw probability is certainty.
        confidence = "LOW" if prob < .60 else ("MEDIUM" if prob < .72 else "HIGH")
        out.append({"market":market, "selection":selection,
                    "probability":round(prob,4), "confidence":confidence,
                    "rationale":f"Model Poisson simplificat; goluri estimate {probs['home_lambda']:.2f}–{probs['away_lambda']:.2f}. Bazat pe clasamentul și golaverajul competiției."})
    return out

@app.get("/")
def home():
    return FileResponse(APP_DIR / "static" / "index.html")

@app.get("/api/health")
def health():
    return {"ok":True,"version":"3.0.0","football_data_configured":bool(FD_TOKEN),
            "db": "sqlite", "now":datetime.now(timezone.utc).isoformat()}

@app.get("/api/matches")
async def matches(date_from: Optional[str]=None, date_to: Optional[str]=None):
    today = date.today()
    start = date_from or today.isoformat()
    end = date_to or (today + timedelta(days=7)).isoformat()
    data = await fd_get("/matches", {"dateFrom":start,"dateTo":end})
    return {"matches":data.get("matches",[]), "count":len(data.get("matches",[])),
            "source":"football-data.org", "updated_at":datetime.now(timezone.utc).isoformat()}

@app.get("/api/news")
async def news(team: str):
    # Google News RSS is a discovery feed, not a verified injury/lineup source.
    query = httpx.QueryParams({"q":f'"{team}" football',"hl":"en","gl":"GB","ceid":"GB:en"})
    url = "https://news.google.com/rss/search?" + str(query)
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent":"FootballIntelligenceAI/3.0"}) as client:
        r = await client.get(url)
        r.raise_for_status()
    feed = feedparser.parse(r.text)
    return {"team":team,"items":[{"title":e.get("title"),"url":e.get("link"),
            "published":e.get("published")} for e in feed.entries[:10]],
            "note":"Titlurile sunt rezultate RSS; verifică sursa originală. Nu sunt confirmări automate de accidentări."}

@app.get("/api/weather")
async def weather(latitude: float, longitude: float, kickoff: Optional[str]=None):
    params={"latitude":latitude,"longitude":longitude,
            "hourly":"temperature_2m,precipitation_probability,precipitation,wind_speed_10m",
            "forecast_days":7,"timezone":"auto"}
    async with httpx.AsyncClient(timeout=20) as client:
        r=await client.get("https://api.open-meteo.com/v1/forecast",params=params)
        r.raise_for_status()
    data=r.json()
    # Caller should match the kickoff hour to hourly.time; return forecast series, not a guessed match value.
    return {"source":"Open-Meteo","latitude":latitude,"longitude":longitude,
            "hourly":data.get("hourly",{}),"timezone":data.get("timezone"),
            "attribution":"Weather data by Open-Meteo (CC BY 4.0)."}

@app.post("/api/refresh")
async def refresh(x_admin_token: Optional[str]=Header(default=None)):
    if ADMIN_TOKEN and x_admin_token != ADMIN_TOKEN:
        raise HTTPException(401,"Token admin invalid.")
    if not FD_TOKEN:
        raise HTTPException(503,"Configurează FOOTBALL_DATA_TOKEN.")
    today=date.today()
    start=today.isoformat()
    end=(today+timedelta(days=7)).isoformat()
    matches_data=await fd_get("/matches",{"dateFrom":start,"dateTo":end})
    # Table calls are limited: fetch each unique competition once; tolerate unsupported free-tier competitions.
    competitions={m.get("competition",{}).get("code") for m in matches_data.get("matches",[])}
    table_by_id={}
    for code in sorted(c for c in competitions if c):
        try:
            table=await fd_get(f"/competitions/{code}/standings")
            for group in table.get("standings",[]):
                for row in group.get("table",[]):
                    table_by_id[row["team"]["id"]]=row
        except Exception:
            continue
    created=0
    now=datetime.now(timezone.utc).isoformat()
    with db() as con:
        for m in matches_data.get("matches",[]):
            if m.get("status") not in ("SCHEDULED","TIMED"):
                continue
            for pick in choose_picks(m,table_by_id):
                cur=con.execute("""INSERT OR IGNORE INTO predictions
                    (match_id,kickoff,home_team,away_team,competition,market,selection,
                     probability,confidence,rationale,source_updated,created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (m["id"],m["utcDate"],m["homeTeam"]["name"],m["awayTeam"]["name"],
                     m.get("competition",{}).get("name"),pick["market"],pick["selection"],
                     pick["probability"],pick["confidence"],pick["rationale"],now,now))
                created += cur.rowcount
        con.execute("INSERT INTO refresh_log(refreshed_at,status,details) VALUES(?,?,?)",
                    (now,"OK",json.dumps({"fixtures":len(matches_data.get("matches",[])),
                                          "new_predictions":created})))
    return {"ok":True,"fixtures":len(matches_data.get("matches",[])),
            "new_predictions":created,"updated_at":now,
            "note":"Piețele de cornere nu sunt calculate: sursa gratuită nu furnizează statistică fiabilă de cornere."}

@app.get("/api/predictions")
def predictions(status: Optional[str]=None):
    with db() as con:
        if status:
            rows=con.execute("SELECT * FROM predictions WHERE status=? ORDER BY kickoff",(status,)).fetchall()
        else:
            rows=con.execute("SELECT * FROM predictions ORDER BY kickoff DESC LIMIT 300").fetchall()
    return {"predictions":[dict(r) for r in rows]}

@app.post("/api/settle")
async def settle(x_admin_token: Optional[str]=Header(default=None)):
    if ADMIN_TOKEN and x_admin_token != ADMIN_TOKEN:
        raise HTTPException(401,"Token admin invalid.")
    if not FD_TOKEN:
        raise HTTPException(503,"Configurează FOOTBALL_DATA_TOKEN.")
    with db() as con:
        pending=con.execute("SELECT DISTINCT match_id FROM predictions WHERE status='PENDING'").fetchall()
        changed=0
        for row in pending:
            try:
                m=await fd_get(f"/matches/{row['match_id']}")
                if m.get("status")!="FINISHED":
                    continue
                score=m.get("score",{}).get("fullTime",{})
                hg,ag=score.get("home"),score.get("away")
                if hg is None or ag is None:
                    continue
                actual="1" if hg>ag else ("X" if hg==ag else "2")
                all_rows=con.execute("SELECT id,market,selection FROM predictions WHERE match_id=? AND status='PENDING'",
                                      (row["match_id"],)).fetchall()
                for p in all_rows:
                    s=p["selection"]
                    if p["market"]=="1X2": won=(s==actual)
                    elif p["market"]=="Double chance":
                        won=(actual in (["1","X"] if s=="1X" else ["X","2"] if s=="X2" else ["1","2"]))
                    elif p["market"]=="Over/Under":
                        total=hg+ag
                        won=(total>=2 if s=="Over 1.5" else total>=3 if s=="Over 2.5" else total<=2)
                    elif p["market"]=="BTTS":
                        won=((hg>0 and ag>0) if s=="BTTS Yes" else (hg==0 or ag==0))
                    else:
                        continue
                    con.execute("UPDATE predictions SET status=?,actual_result=? WHERE id=?",
                                ("WON" if won else "LOST",f"{hg}-{ag}",p["id"]))
                    changed+=1
            except Exception:
                continue
    return {"ok":True,"settled":changed}

@app.get("/api/stats")
def stats():
    with db() as con:
        total=con.execute("SELECT COUNT(*) n FROM predictions WHERE status IN ('WON','LOST')").fetchone()["n"]
        won=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='WON'").fetchone()["n"]
        lost=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='LOST'").fetchone()["n"]
        pending=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='PENDING'").fetchone()["n"]
    return {"settled":total,"won":won,"lost":lost,"pending":pending,
            "hit_rate":round(won/total,4) if total else None,
            "warning":"Rata istorică nu garantează rezultate viitoare; selecțiile duplicate pe același meci nu sunt independente."}
