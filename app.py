import os, json, math, sqlite3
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
MODEL_VERSION = "4.2.0"
LOCAL_TZ = ZoneInfo("Europe/Bucharest")
MIN_PROBABILITY = 0.75  # Prag de selecție, nu garanție de reușită.
MIN_TEAM_MATCHES = 10
MIN_CALIBRATION_MATCHES = 100  # Prag orientativ de volum; nu dovedește calibrarea.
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

NEWS_CACHE_SECONDS = 900
NEWS_MAX_AGE_DAYS = 7
NEWS_MAX_PER_TEAM = 6
news_cache = {}
news_lock = asyncio.Lock()

@asynccontextmanager
async def lifespan(app):
    init_db()
    tasks = [asyncio.create_task(automatic_settlement()),
             asyncio.create_task(automatic_daily_refresh())] if FD_TOKEN else []
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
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
        # Migrare nedistructivă: predicțiile vechi rămân în istoric.
        cols = {r["name"] for r in con.execute("PRAGMA table_info(predictions)")}
        if "model_version" not in cols:
            con.execute("ALTER TABLE predictions ADD COLUMN model_version TEXT NOT NULL DEFAULT 'legacy'")
        con.execute("CREATE INDEX IF NOT EXISTS idx_predictions_status_kickoff ON predictions(status,kickoff)")
        con.execute("""CREATE TABLE IF NOT EXISTS prediction_revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER NOT NULL,
            archived_at TEXT NOT NULL, snapshot TEXT NOT NULL)""")

async def reserve_api_call():
    # Free football-data plan: at most 10 requests/minute per process.
    async with api_lock:
        loop = asyncio.get_running_loop()
        while True:
            now = loop.time()
            while api_calls and now - api_calls[0] >= 61:
                api_calls.popleft()
            if len(api_calls) < 10:
                api_calls.append(now)
                return
            await asyncio.sleep(max(0.1, 61 - (now - api_calls[0])))

async def fd_get(path, params=None, extra_headers=None):
    if not FD_TOKEN:
        raise HTTPException(503, "Lipsește FOOTBALL_DATA_TOKEN. Adaugă tokenul gratuit în variabilele de mediu.")
    await reserve_api_call()
    async with httpx.AsyncClient(timeout=25) as client:
        r = await client.get(FD_BASE + path, params=params,
                             headers={"X-Auth-Token": FD_TOKEN, **(extra_headers or {})})
    if r.status_code == 429:
        raise HTTPException(429, "Limită API atinsă. Datele existente au fost păstrate.")
    if r.status_code == 403:
        raise HTTPException(403, "Competiția sau informația nu este inclusă în planul API.")
    r.raise_for_status()
    return r.json()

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


def historical_games(matches, cutoff):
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
        if age > HISTORY_DAYS:
            continue
        seen.add(mid)
        games.append((t, h, a, *score, 2 ** (-age / HALF_LIFE_DAYS)))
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
        return (max(.15,min(4.5,base_h*attack[h]*defence[a])),
                max(.15,min(4.5,base_a*attack[a]*defence[h])))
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


def choose_picks(match, games, fit, weather_note="Meteo: indisponibilă"):
    if not fit: return []
    h,a = team_id(match,"home"), team_id(match,"away")
    rates,rho,teams = fit
    if h not in teams or a not in teams: return []
    home_rows,hform = team_form(games,h)
    away_rows,aform = team_form(games,a)
    if min(len(home_rows),len(away_rows)) < MIN_TEAM_MATCHES: return []
    lh,la = rates(h,a)
    scores = score_distribution(lh,la,rho)
    probs = probabilities(scores)
    scenario = simulate(scores, match["id"])
    markets = [("1X2",("1","X","2")),("Double chance",("1X","X2","12")),
               ("Over/Under",("Over 1.5","Over 2.5","Under 2.5")),
               ("BTTS",("BTTS Yes","BTTS No"))]
    kickoff = utc(match.get("utcDate"))
    rest = [round((kickoff-r[-1][0]).total_seconds()/86400,1) for r in (home_rows,away_rows)]
    h2h = sum({g[1],g[2]}=={h,a} for g in games)
    lineups = [(match.get(side+"Team") or {}).get("lineup") for side in ("home","away")]
    lineup_note = ("Formații furnizate: " + "/".join(str(len(x) if isinstance(x,list) else 0) for x in lineups)
                   if any(isinstance(x,list) and x for x in lineups) else "Formații indisponibile")
    formations = [(match.get(side+"Team") or {}).get("formation") for side in ("home","away")]
    if any(formations): lineup_note += " (" + "/".join(str(x or "n/d") for x in formations) + ")"
    rationale = (f"Poisson regularizat + Dixon–Coles (rho={rho:.2f}); goluri estimate {lh:.2f}–{la:.2f}; "
                 f"{len(games)} rezultate în competiție; eșantioane echipe {len(home_rows)}/{len(away_rows)}; "
                 f"forma ultimelor 5 (vechi→nou) {hform}/{aform}; "
                 f"10.000 simulări, scor modal simulat {scenario[0]}–{scenario[1]}. "
                 f"Context (fără ajustare nevalidată): repaus în competiție {rest[0]}/{rest[1]} zile; "
                 f"H2H {h2h}; {lineup_note}; {weather_note}. Accidentări, suspendări și xG reale: neintegrate.")
    picks=[]
    for market, selections in markets:
        selection=max(selections,key=probs.get)
        prob=probs[selection]
        if prob < MIN_PROBABILITY: continue
        # Confidence is data coverage, never a guarantee or validated calibration.
        confidence="HIGH" if min(len(home_rows),len(away_rows))>=20 else "MEDIUM"
        picks.append(dict(market=market,selection=selection,probability=round(prob,4),
                          confidence=confidence,rationale=rationale))
    return sorted(picks,key=lambda p:p["probability"],reverse=True)[:MAX_PICKS]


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
        async with httpx.AsyncClient(timeout=10) as client:
            r=await client.get("https://api.open-meteo.com/v1/forecast",params=params)
            r.raise_for_status()
        data=r.json()["hourly"]; i=data["time"].index(hour)
        temp,rain,wind=(data[k][i] for k in ("temperature_2m","precipitation","wind_speed_10m"))
        if any(x is None for x in (temp,rain,wind)): raise ValueError()
        return f"Meteo Open-Meteo: {temp}°C, precipitații {rain} mm, vânt {wind} km/h"
    except Exception:
        return "Meteo: prognoză indisponibilă"


@app.get("/")
def home():
    return FileResponse(APP_DIR / "static" / "index.html")

@app.get("/api/health")
def health():
    return {"ok":True,"version":MODEL_VERSION,"football_data_configured":bool(FD_TOKEN),
            "last_settlement":last_settlement,"settle_interval_seconds":SETTLE_INTERVAL,
            "db": "sqlite", "now":datetime.now(timezone.utc).isoformat(),
            "local_date":day_bounds()[0].isoformat(), "refresh_in_progress":refresh_lock.locked(),
            "min_probability":MIN_PROBABILITY,"min_team_matches":MIN_TEAM_MATCHES}

@app.get("/api/matches")
async def matches(date_from: Optional[str]=None, date_to: Optional[str]=None):
    today, start, end = day_bounds()
    if date_from or date_to:
        params = {"dateFrom": date_from or today.isoformat(),
                  "dateTo": date_to or (today + timedelta(days=1)).isoformat()}
        data = await fd_get("/matches", params)
        rows = data.get("matches", [])
    else:
        data = await fd_get("/matches", day_api_params(start, end))
        rows = [m for m in data.get("matches", []) if in_day(m.get("utcDate"), start, end)]
    return {"matches":rows, "count":len(rows), "local_date":today.isoformat(),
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
              AND model_version=? AND probability>=? AND confidence IN ('MEDIUM','HIGH')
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
    return teams


async def fetch_team_headlines(client, team, now):
    aliases = news_team_names(team)
    quoted = ['"' + name.replace('"', '') + '"' for name in aliases]
    phrase = quoted[0] if len(quoted) == 1 else '(' + ' OR '.join(quoted) + ')'
    params = {"q": f"{phrase} football when:{NEWS_MAX_AGE_DAYS}d",
              "hl": "en", "gl": "GB", "ceid": "GB:en"}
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
        if not title or not news_title_matches(headline, aliases):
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
    return items[:NEWS_MAX_PER_TEAM]


@app.get("/api/news/today")
async def daily_news():
    today, start, end = day_bounds()
    teams = todays_news_teams(start, end)
    if not teams:
        return {"local_date": today.isoformat(), "teams": [], "source": "Google News RSS",
                "updated_at": datetime.now(timezone.utc).isoformat()}
    async with news_lock:
        now = datetime.now(timezone.utc)
        # Expire old data and reuse the per-team results across browser sessions.
        for key in list(news_cache):
            if news_cache[key][0] <= now:
                del news_cache[key]
        missing = [name for name in teams if (today, name) not in news_cache]
        failures = set()
        if missing:
            sem = asyncio.Semaphore(6)
            async with httpx.AsyncClient(timeout=12, follow_redirects=True,
                    headers={"User-Agent": "FootballIntelligenceAI/4.2 (RSS reader)"}) as client:
                async def fetch_one(name):
                    async with sem:
                        try:
                            items = await fetch_team_headlines(client, name, datetime.now(timezone.utc))
                            news_cache[(today, name)] = (datetime.now(timezone.utc) +
                                timedelta(seconds=NEWS_CACHE_SECONDS), items)
                        except Exception as exc:
                            failures.add(name)
                            logger.warning("News RSS %s: %s", name, exc)
                await asyncio.gather(*(fetch_one(name) for name in missing))
        groups = [{"team": name, "matches": fixtures,
                   "items": news_cache.get((today, name), (None, []))[1],
                   "error": name in failures} for name, fixtures in teams.items()]
    return {"local_date": today.isoformat(), "teams": groups, "source": "Google News RSS",
            "updated_at": datetime.now(timezone.utc).isoformat()}


@app.get("/api/weather")
async def weather(latitude: float, longitude: float, kickoff: Optional[str]=None):
    params={"latitude":latitude,"longitude":longitude,
            "hourly":"temperature_2m,precipitation_probability,precipitation,wind_speed_10m",
            "forecast_days":1,"timezone":"auto"}
    async with httpx.AsyncClient(timeout=20) as client:
        r=await client.get("https://api.open-meteo.com/v1/forecast",params=params)
        r.raise_for_status()
    data=r.json()
    # Caller should match the kickoff hour to hourly.time; return forecast series, not a guessed match value.
    return {"source":"Open-Meteo","latitude":latitude,"longitude":longitude,
            "hourly":data.get("hourly",{}),"timezone":data.get("timezone"),
            "attribution":"Weather data by Open-Meteo (CC BY 4.0)."}

def save_forecast(match, picks):
    # Păstrăm fiecare versiune anterioară; doar ultima selecție pre-meci este evaluată.
    # Nu modificăm rezultate încheiate sau predicții ale meciurilor deja începute.
    now = datetime.now(timezone.utc)
    kickoff = utc(match.get("utcDate"))
    if not kickoff or kickoff <= now or match.get("status") not in ("SCHEDULED","TIMED"):
        return 0
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        old = con.execute("SELECT * FROM predictions WHERE match_id=?",(match["id"],)).fetchall()
        if any(r["status"]!="PENDING" or not utc(r["kickoff"]) or utc(r["kickoff"])<=now for r in old):
            return 0
        stamp = now.isoformat()
        for row in old:
            con.execute("INSERT INTO prediction_revisions(match_id,archived_at,snapshot) VALUES(?,?,?)",
                        (match["id"],stamp,json.dumps(dict(row),ensure_ascii=False)))
        con.execute("DELETE FROM predictions WHERE match_id=? AND status='PENDING'",(match["id"],))
        for pick in picks:
            con.execute("""INSERT INTO predictions
                (match_id,kickoff,home_team,away_team,competition,market,selection,
                 probability,confidence,rationale,source_updated,created_at,model_version)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (match["id"],match["utcDate"],match["homeTeam"]["name"],match["awayTeam"]["name"],
                 (match.get("competition") or {}).get("name"),pick["market"],pick["selection"],
                 pick["probability"],pick["confidence"],pick["rationale"],stamp,stamp,MODEL_VERSION))
    return len(picks)


@app.post("/api/refresh")
async def refresh(x_admin_token: Optional[str]=Header(default=None)):
    if not FD_TOKEN:
        raise HTTPException(503,"Configurează FOOTBALL_DATA_TOKEN.")
    if refresh_lock.locked():
        raise HTTPException(409,"O actualizare este deja în curs.")
    async with refresh_lock:
        now=datetime.now(timezone.utc)
        today, day_start, day_end = day_bounds(now)
        params = day_api_params(day_start, day_end)
        # Unfold lineups doar dacă abonamentul le oferă; nu inventăm date lipsă.
        try:
            data=await fd_get("/matches",params,{"X-Unfold-Lineups":"true"})
        except HTTPException as e:
            if e.status_code!=403: raise
            data=await fd_get("/matches",params)
        fixtures=[m for m in data.get("matches",[]) if m.get("status") in ("TIMED","SCHEDULED")
                  and in_day(m.get("utcDate"), day_start, day_end) and utc(m["utcDate"])>now]
        groups=defaultdict(list)
        for m in fixtures:
            code=(m.get("competition") or {}).get("code")
            if code: groups[code].append(m)
        updated=0; errors=[]; below_threshold=0
        skipped = len(fixtures) - sum(map(len, groups.values()))
        for code, matches in groups.items():
            try:
                history=await fd_get(f"/competitions/{code}/matches",{
                    "status":"FINISHED","dateFrom":(today-timedelta(days=HISTORY_DAYS)).isoformat(),
                    "dateTo":today.isoformat()})
                games=historical_games(history.get("matches",[]),now)
                fit=fit_strengths(games)
            except Exception as e:
                logger.warning("History %s: %s",code,e)
                errors.append(code); skipped+=len(matches); continue
            for m in matches:
                if not fit or any(len(team_form(games,team_id(m,side))[0]) < MIN_TEAM_MATCHES
                                  for side in ("home","away")):
                    skipped += 1
                    # Date obținute cu succes, dar insuficiente: arhivăm selecțiile pre-meci.
                    save_forecast(m, [])
                    continue
                weather_note=await weather_for_match(m)
                picks=choose_picks(m,games,fit,weather_note)
                if not picks:
                    below_threshold += 1
                updated+=save_forecast(m,picks)
        stamp=datetime.now(timezone.utc).isoformat()
        details={"fixtures":len(fixtures),"new_predictions":updated,"skipped_matches":skipped,
                 "competition_errors":errors,"below_threshold_matches":below_threshold,
                 "min_probability":MIN_PROBABILITY,"min_team_matches":MIN_TEAM_MATCHES,
                 "model":MODEL_VERSION,"local_date":today.isoformat()}
        with db() as con:
            con.execute("INSERT INTO refresh_log(refreshed_at,status,details) VALUES(?,?,?)",
                        (stamp,"PARTIAL" if skipped or errors else "OK",json.dumps(details)))
        return {"ok":True,**details,"updated_at":stamp,
                "note":"Maxim 3 selecții pre-meci, prag 75%, minim 10 meciuri per echipă. Procente experimentale, monitorizate după rezultate."}

@app.get("/api/predictions")
def predictions(status: Optional[str]=None):
    today, start, end = day_bounds()
    bounds = (start.isoformat(), end.isoformat(), MODEL_VERSION, MIN_PROBABILITY)
    with db() as con:
        if status == "PENDING":
            rows=con.execute("""SELECT * FROM predictions WHERE status='PENDING'
                AND julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
                AND model_version=? AND probability>=? AND confidence IN ('MEDIUM','HIGH')
                ORDER BY probability DESC,kickoff DESC,id""",bounds).fetchall()
        elif status:
            rows=con.execute("SELECT * FROM predictions WHERE status=? ORDER BY probability DESC,kickoff DESC,id",(status,)).fetchall()
        else:
            rows=con.execute("""SELECT * FROM predictions WHERE status!='PENDING'
                OR (julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
                    AND model_version=? AND probability>=? AND confidence IN ('MEDIUM','HIGH'))
                ORDER BY probability DESC,kickoff DESC,id LIMIT 300""",bounds).fetchall()
    result=[]; counts=defaultdict(int)
    for row in rows:
        if row["status"]=="PENDING":
            if counts[row["match_id"]]>=MAX_PICKS: continue
            counts[row["match_id"]]+=1
        result.append(dict(row))
    return {"predictions":result, "local_date":today.isoformat()}

def prediction_won(market, selection, hg, ag):
    actual = "1" if hg > ag else ("X" if hg == ag else "2")
    if market == "1X2" and selection in ("1", "X", "2"):
        return selection == actual
    if market == "Double chance" and selection in ("1X", "X2", "12"):
        return actual in selection
    if market == "Over/Under":
        rules = {"Over 1.5": hg + ag >= 2, "Over 2.5": hg + ag >= 3,
                 "Under 2.5": hg + ag <= 2}
        return rules.get(selection)
    if market == "BTTS" and selection in ("BTTS Yes", "BTTS No"):
        return (hg > 0 and ag > 0) == (selection == "BTTS Yes")
    return None

async def settle_pending():
    global last_settlement
    async with settle_lock:
        # Do not query future matches. Keep DB transactions out of network awaits.
        with db() as con:
            pending = con.execute("""SELECT DISTINCT match_id FROM predictions
                WHERE status='PENDING' AND julianday(kickoff) <= julianday('now')
                ORDER BY match_id""").fetchall()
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
            for m in data.get("matches", []):
                match_id = m.get("id")
                if match_id not in batch:
                    continue
                seen.add(match_id)
                if m.get("status") != "FINISHED":
                    continue
                score = m.get("score") or {}
                # For extra time or penalties, prefer the 90-minute score.
                if score.get("duration") in ("EXTRA_TIME", "PENALTY_SHOOTOUT"):
                    final = score.get("regularTime") or {}
                else:
                    final = score.get("fullTime") or {}
                hg, ag = final.get("home"), final.get("away")
                if hg is None or ag is None:
                    continue
                with db() as con:
                    rows = con.execute("""SELECT id,market,selection FROM predictions
                        WHERE match_id=? AND status='PENDING'""", (match_id,)).fetchall()
                    for row in rows:
                        won = prediction_won(row["market"], row["selection"], hg, ag)
                        if won is None:
                            continue
                        cur = con.execute("""UPDATE predictions SET status=?,actual_result=?
                            WHERE id=? AND status='PENDING'""",
                            ("WON" if won else "LOST", f"{hg}-{ag}", row["id"]))
                        changed += cur.rowcount
            if set(batch) - seen:
                errors += 1
                logger.warning("Settlement: API omitted match IDs: %s", sorted(set(batch)-seen))
        last_settlement = datetime.now(timezone.utc).isoformat()
        return {"ok": errors == 0, "settled": changed, "matches_checked": len(ids),
                "errors": errors, "checked_at": last_settlement}

@app.post("/api/settle")
async def settle(x_admin_token: Optional[str]=Header(default=None)):
    if ADMIN_TOKEN and not compare_digest((x_admin_token or "").encode(), ADMIN_TOKEN.encode()):
        raise HTTPException(403, "Token de administrare invalid.")
    if not FD_TOKEN:
        raise HTTPException(503, "Configurează FOOTBALL_DATA_TOKEN.")
    return await settle_pending()

async def automatic_settlement():
    while True:
        try:
            result = await settle_pending()
            logger.info("Settlement automatic: %s", result)
        except Exception:
            logger.exception("Settlement automatic failed")
        await asyncio.sleep(SETTLE_INTERVAL)

def refreshed_today(today):
    with db() as con:
        rows = con.execute("SELECT details FROM refresh_log WHERE status IN ('OK','PARTIAL') ORDER BY id DESC LIMIT 50").fetchall()
    for row in rows:
        try:
            info = json.loads(row["details"] or "{}")
            if info.get("local_date") == today.isoformat() and info.get("model") == MODEL_VERSION:
                return True
        except (ValueError, TypeError, AttributeError):
            continue
    return False


async def automatic_daily_refresh():
    # Pornire imediată la trezirea serviciului; o actualizare automată pe zi.
    # O eroare completă este reîncercată la următoarea verificare.
    while True:
        try:
            today = day_bounds()[0]
            if not refresh_lock.locked() and not refreshed_today(today):
                result = await refresh(x_admin_token=None)
                logger.info("Daily refresh: %s", result)
        except Exception:
            logger.exception("Daily refresh failed")
        await asyncio.sleep(60 if not refresh_lock.locked() else 300)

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


@app.get("/api/stats")
def stats():
    with db() as con:
        total=con.execute("SELECT COUNT(*) n FROM predictions WHERE status IN ('WON','LOST')").fetchone()["n"]
        won=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='WON'").fetchone()["n"]
        lost=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='LOST'").fetchone()["n"]
        pending=con.execute("SELECT COUNT(*) n FROM predictions WHERE status='PENDING'").fetchone()["n"]
        brier=con.execute("""SELECT AVG((probability - CASE WHEN status='WON' THEN 1.0 ELSE 0.0 END)*
            (probability - CASE WHEN status='WON' THEN 1.0 ELSE 0.0 END)) AS score
            FROM predictions WHERE status IN ('WON','LOST')""").fetchone()["score"]
        rows = [dict(r) for r in con.execute("""SELECT match_id,competition,status,probability,model_version
            FROM predictions WHERE status IN ('WON','LOST') AND probability BETWEEN 0 AND 1
            AND julianday(source_updated) < julianday(kickoff)""")]
    leagues = defaultdict(list)
    for row in rows:
        leagues[row["competition"] or "Competiție nespecificată"].append(row)
    current = [r for r in rows if r["model_version"] == MODEL_VERSION]
    by_competition = [{"competition":name, **evaluation_summary(rs),
                       "current_model":evaluation_summary([r for r in rs if r["model_version"] == MODEL_VERSION])}
                      for name,rs in sorted(leagues.items())]
    return {"settled":total,"won":won,"lost":lost,"pending":pending,
            "by_competition":by_competition,"calibration":calibration_summary(current),
            "brier_score":round(brier,4) if brier is not None else None,
            "hit_rate":round(won/total,4) if total else None,
            "warning":"Rata istorică nu garantează rezultate viitoare; selecțiile duplicate pe același meci nu sunt independente."}
