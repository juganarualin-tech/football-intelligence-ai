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
    # Păstrează endpointul individual compatibil cu integrările existente.
    if not team.strip() or len(team) > 160:
        raise HTTPException(400, "Numele echipei nu este valid.")
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=True,
                headers={"User-Agent": "FootballIntelligenceAI/4.2 (RSS reader)",
                         "Accept-Language": "ro-RO,ro;q=0.9"}) as client:
            items = await fetch_team_headlines(client, team.strip(), datetime.now(timezone.utc), limit=10)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Sursa de știri în limba română este indisponibilă.")
    return {"team": team, "items": items, "language": "ro",
            "note": "Articole din presa în limba română. Verifică sursa originală; nu sunt confirmări automate de accidentări."}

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


async def fetch_team_headlines(client, team, now, limit=NEWS_MAX_PER_TEAM, injury_only=False,
                               max_age_days=NEWS_MAX_AGE_DAYS, search_query=None):
    aliases = news_team_names(team)
    quoted = ['"' + name.replace('"', '') + '"' for name in aliases]
    phrase = quoted[0] if len(quoted) == 1 else '(' + ' OR '.join(quoted) + ')'
    params = {"q": f"{phrase} fotbal when:{max_age_days}d",
              "hl": "ro", "gl": "RO", "ceid": "RO:ro"}
    if search_query is not None:
        params["q"] = f"{search_query} when:{max_age_days}d"
    response = await client.get("https://news.google.com/rss/search", params=params)
    response.raise_for_status()
    feed = feedparser.parse(response.content)
    if not feed.entries and (getattr(feed, "bozo", False) or not getattr(feed, "version", "")):
        raise ValueError("Invalid RSS response")
    cutoff = now - timedelta(days=max_age_days)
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
        if injury_only and not injury_headline(headline):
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
                    headers={"User-Agent": "FootballIntelligenceAI/4.2 (RSS reader)",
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
                await asyncio.gather(*(fetch_one(name) for name in missing))
        groups = [{"team": name, "matches": fixtures,
                   "items": news_cache.get((today, name), (None, []))[1],
                   "error": name in failures} for name, fixtures in teams.items()]
    return {"local_date": today.isoformat(), "teams": groups, "source": "Google News RSS",
            "updated_at": datetime.now(timezone.utc).isoformat()}


def todays_standings_picks(start, end):
    # Aceleași criterii ca pentru știrile zilei; și pronosticurile deja evaluate.
    with db() as con:
        rows = con.execute("""SELECT match_id, kickoff, home_team, away_team, competition,
                   MAX(probability) AS max_probability FROM predictions
            WHERE julianday(kickoff)>=julianday(?) AND julianday(kickoff)<julianday(?)
              AND model_version=? AND probability>=? AND confidence IN ('MEDIUM','HIGH')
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
                         "highlighted": highlighted})
        # În competițiile cu grupe, afișăm numai grupele echipelor cu pronosticuri.
        highlighted_ids = {r["team_id"] for r in rows if r["highlighted"]}
        if not highlighted_ids:
            continue
        found.update(highlighted_ids)
        rows.sort(key=lambda r: r["position"] if type(r["position"]) is int else 9999)
        tables.append({"group": standing.get("group"), "stage": standing.get("stage"), "rows": rows})
    return tables, found


@app.get("/api/standings/today")
async def daily_standings():
    today, start, end = day_bounds()
    picks = todays_standings_picks(start, end)
    result = {"local_date": today.isoformat(), "source": "football-data.org",
              "competitions": [], "unresolved_matches": [], "match_count": len(picks)}
    if not picks:
        return {**result, "updated_at": datetime.now(timezone.utc).isoformat()}
    async with standings_lock:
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
        for cid, group in groups.items():
            out = {"name": group["name"], "code": group["code"], "matches": group["matches"],
                   "target_teams": list(group["targets"].values()), "tables": [], "missing_teams": []}
            try:
                key = (today, cid)
                cached = standings_cache.get(key)
                if not cached or cached[0] <= datetime.now(timezone.utc):
                    data = await fd_get(f"/competitions/{cid}/standings")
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
            result["competitions"].append(out)
    return {**result, "updated_at": datetime.now(timezone.utc).isoformat()}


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


# Context informativ, separat de modelul de pronosticuri 4.2.
context_lock = asyncio.Lock()
context_cache = {}
injury_lock = asyncio.Lock()
injury_cache = {}
INJURY_MAX_AGE_DAYS = 14
INJURY_PATTERN = re.compile(r'\b(?:accident\w*|suspend\w*|indisponibil\w*|absent\w*|incert\w*|leziun\w*|ruptur\w*|operat\w*|recuperar\w*|entors\w*|lipseste|lipsesc|forfait|medicale?|fractur\w*)\b|\b(?:rateaza (?:meciul|partida|duelul)|nu (?:va juca|poate juca|joaca|este disponibil))\b')


def injury_headline(title):
    return bool(INJURY_PATTERN.search(news_normalize(title)))


async def fetch_injury_headlines(client, team, now):
    # Căutări scurte, separate: Google News poate ignora expresiile OR complexe.
    # Nu schimbăm fereastra de 7 zile a tabului Știri.
    aliases = news_team_names(team)
    short = min(aliases, key=len).replace('"', '')
    phrase = f'"{short}"'
    searches = [
        f'{phrase} (accidentat OR accidentare OR accidentări OR indisponibil OR absențe)',
        f'{phrase} (suspendat OR suspendare OR suspendări OR lipsește OR ratează OR incert)',
        f'{phrase} fotbal',
    ]
    found = {}
    errors = 0
    successful = 0
    for query in searches:
        try:
            items = await fetch_team_headlines(client, team, now, limit=30, injury_only=True,
                                                max_age_days=INJURY_MAX_AGE_DAYS,
                                                search_query=query)
            successful += 1
            for item in items:
                key = news_normalize(item['title'])
                if key not in found or item['published'] > found[key]['published']:
                    found[key] = item
        except (httpx.HTTPError, ValueError) as exc:
            errors += 1
            logger.warning('Injury RSS query %s: %s', team, exc)
        if len(found) >= NEWS_MAX_PER_TEAM:
            break
    if not successful:
        raise ValueError('Nicio căutare RSS nu a răspuns valid')
    items = sorted(found.values(), key=lambda item: item['published'], reverse=True)
    seen_urls = set()
    unique = []
    for item in items:
        if item['url'] not in seen_urls:
            seen_urls.add(item['url'])
            unique.append(item)
    return unique[:NEWS_MAX_PER_TEAM], bool(errors)


async def context_cached(today, kind, key, ttl, path, params):
    now = datetime.now(timezone.utc)
    for k, v in list(context_cache.items()):
        if k[0] != today or v[0] <= now:
            context_cache.pop(k, None)
    k = (today, kind, key)
    if k not in context_cache:
        data = await fd_get(path, params)
        fetched = datetime.now(timezone.utc)
        context_cache[k] = (fetched + timedelta(seconds=ttl), data, fetched)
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


@app.get('/api/context/today')
async def daily_context(view: str = 'form'):
    if view not in ('form','h2h','stats'):
        raise HTTPException(400, 'Tip de analiză necunoscut.')
    today, start, end = day_bounds()
    picks = todays_standings_picks(start, end)
    out = {'local_date': today.isoformat(), 'matches': [], 'source':'football-data.org',
           'history_days': HISTORY_DAYS}
    async with context_lock:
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
        for mid, pick in picks.items():
            item = {**pick}
            out['matches'].append(item)
            if mid not in fixtures:
                item['error'] = errors.get(mid, 'Meciul nu a fost returnat de API pentru ziua curentă.')
                continue
            m, fetched = fixtures[mid]
            item['kickoff'] = m['utcDate']
            if view == 'stats':
                item['live'] = context_live(m, fetched)
            h,a = team_id(m,'home'), team_id(m,'away')
            comp = m.get('competition') or {}
            code = comp.get('code') or comp.get('id')
            if not h or not a or not code:
                item['error'] = 'Identificatorii echipelor sau competiției lipsesc.'
                continue
            cutoff = min(utc(m['utcDate']), datetime.now(timezone.utc))
            if view == 'h2h':
                try:
                    data,_ = await context_cached(today,'h2h',mid,3600,f'/matches/{mid}/head2head',{'limit':5})
                    rows = context_history(data.get('matches',[]),cutoff)
                    rows = [r for r in rows if {team_id(r,'home'),team_id(r,'away')} == {h,a}][:5]
                    item['h2h'] = [context_result(r,h) for r in rows]
                    item['h2h_summary'] = context_summary(item['h2h'])
                    item['scope'] = 'Întâlniri directe disponibile prin API (maximum 5).'
                    continue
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
                    item['teams'] = [context_team(rows,h,pick['home_team'],limit),context_team(rows,a,pick['away_team'],limit)]
                    item['scope'] = f'Ultimele maximum {limit} meciuri în competiția curentă, din ultimele {HISTORY_DAYS} zile, înaintea meciului analizat.'
            except Exception as exc:
                item['error'] = context_error(exc)
    out['updated_at'] = datetime.now(timezone.utc).isoformat()
    return out


@app.get('/api/injuries/articles')
async def daily_injuries():
    today,start,end = day_bounds()
    teams = todays_news_teams(start,end)
    async with injury_lock:
        now = datetime.now(timezone.utc)
        for k,v in list(injury_cache.items()):
            if k[0] != today or v[0] <= now:
                injury_cache.pop(k,None)
        missing = [name for name in teams if (today,name) not in injury_cache]
        failures = set()
        if missing:
            sem = asyncio.Semaphore(6)
            async with httpx.AsyncClient(timeout=12,follow_redirects=True,headers={
                'User-Agent':'FootballIntelligenceAI/4.2 (RSS reader)','Accept-Language':'ro-RO,ro;q=0.9'}) as client:
                async def fetch_one(name):
                    async with sem:
                        try:
                            items, partial = await fetch_injury_headlines(client, name, datetime.now(timezone.utc))
                            ttl = NEWS_CACHE_SECONDS if items and not partial else 300
                            injury_cache[(today,name)] = (datetime.now(timezone.utc)+timedelta(seconds=ttl),items,partial)
                        except Exception as exc:
                            failures.add(name)
                            logger.warning('Injury RSS %s: %s',name,exc)
                await asyncio.gather(*(fetch_one(name) for name in missing))
        groups = [{'team':name,'matches':fixtures,'items':injury_cache.get((today,name),(None,[],False))[1],
                   'partial':injury_cache.get((today,name),(None,[],False))[2],
                   'error':name in failures} for name,fixtures in teams.items()]
    return {'local_date':today.isoformat(),'teams':groups,'updated_at':datetime.now(timezone.utc).isoformat(),
            'source':'Google News RSS','max_age_days':INJURY_MAX_AGE_DAYS,
            'note':'Articole relevante, nu listă de absențe confirmate.'}


# Date structurate de indisponibilitate, distincte de modelul de pronosticuri.
AF_TOKEN = os.getenv('API_FOOTBALL_TOKEN', '').strip()
AF_BASE = 'https://v3.football.api-sports.io'
absence_lock = asyncio.Lock()
absence_cache = {}
AF_TTL = 3600

# Aliasuri explicite, fără potrivire aproximativă de tip substring.
AF_ALIASES = [
    ('manchester united', 'man united', 'man utd'), ('manchester city', 'man city'),
    ('wolverhampton wanderers', 'wolves', 'wolverhampton'),
    ('tottenham hotspur', 'tottenham'), ('newcastle united', 'newcastle'),
    ('brighton and hove albion', 'brighton hove albion', 'brighton'),
    ('nottingham forest', 'nottingham'), ('west ham united', 'west ham'),
    ('leicester city', 'leicester'), ('ipswich town', 'ipswich'),
    ('internazionale milano', 'internazionale', 'inter milan', 'inter'),
    ('milan', 'ac milan'), ('hellas verona', 'verona'),
    ('borussia monchengladbach', 'borussia m gladbach', 'monchengladbach'),
    ('bayern munchen', 'bayern munich', 'bayern'), ('bayer 04 leverkusen','bayer leverkusen'),
    ('rb leipzig','rasenballsport leipzig'), ('eintracht frankfurt','frankfurt'),
    ('paris saint germain','paris sg','psg'), ('olympique lyonnais','lyon'),
    ('olympique de marseille','olympique marseille','marseille'),
    ('athletic club','athletic bilbao'), ('atletico de madrid','atletico madrid'),
    ('real madrid','real madrid cf'), ('deportivo alaves','alaves'),
    ('real valladolid','valladolid'), ('rcd espanyol','espanyol'),
    ('rc celta de vigo','celta vigo','celta'), ('real betis balompie','real betis','betis'),
    ('sporting clube de portugal','sporting cp','sporting lisbon'),
    ('sport lisboa e benfica','benfica'), ('psv eindhoven','psv'),
    ('afc ajax','ajax'), ('feyenoord rotterdam','feyenoord'),
]

def af_team_key(name):
    words = news_normalize(str(name or '')).split()
    suffixes = {'fc','cf','afc','sc','ac','sad','sfc','ssc','as','us','rc','cd','ud','sv','vfb','vfl','tsg','fk','bk','sk','sl'}
    while len(words) > 1 and words[0] in suffixes:
        words.pop(0)
    while len(words) > 1 and words[-1] in suffixes:
        words.pop()
    return ' '.join(words)


def af_same_team(a, b):
    a,b = af_team_key(a),af_team_key(b)
    if not a or not b:
        return False
    if a == b:
        return True
    return any(a in group and b in group for group in AF_ALIASES)


def af_find_fixture(pick, fixtures):
    kickoff = utc(pick.get('kickoff'))
    if not kickoff:
        return None
    candidates = {}
    for row in fixtures:
        f = row.get('fixture') or {}; teams = row.get('teams') or {}
        home = teams.get('home') or {}; away = teams.get('away') or {}
        stamp = utc(f.get('date'))
        if (type(f.get('id')) is not int or type(home.get('id')) is not int or
                type(away.get('id')) is not int or not stamp or
                abs((stamp-kickoff).total_seconds()) > 900):
            continue
        if af_same_team(pick['home_team'],home.get('name')) and af_same_team(pick['away_team'],away.get('name')):
            candidates[f['id']] = row
    return next(iter(candidates.values())) if len(candidates) == 1 else None


AF_REASONS = {
    'injury':'Accidentare', 'muscle injury':'Accidentare musculară', 'hamstring injury':'Accidentare la ischiogambieri',
    'hamstring':'Problemă la ischiogambieri', 'knee injury':'Accidentare la genunchi', 'ankle injury':'Accidentare la gleznă',
    'foot injury':'Accidentare la picior', 'calf injury':'Accidentare la gambă', 'thigh injury':'Accidentare la coapsă',
    'groin injury':'Accidentare inghinală', 'back injury':'Accidentare la spate', 'shoulder injury':'Accidentare la umăr',
    'head injury':'Accidentare la cap', 'achilles tendon injury':'Accidentare la tendonul lui Ahile',
    'acl injury':'Accidentare la ligamentul încrucișat anterior', 'cruciate ligament injury':'Accidentare la ligamentul încrucișat',
    'suspension':'Suspendare', 'suspended':'Suspendare', 'yellow cards':'Cumul de cartonașe galbene',
    'red card':'Cartonaș roșu', 'illness':'Boală', 'sickness':'Boală', 'flu':'Gripă', 'knock':'Lovitură',
    'rest':'Odihnă', 'personal reasons':'Motive personale', 'international duty':'Convocare la echipa națională',
    'unknown':'Motiv necunoscut', 'doubtful':'Disponibilitate incertă', 'lack of fitness':'Condiție fizică insuficientă',
    'broken leg':'Fractură la picior', 'broken nose':'Fractură nazală', 'concussion':'Comoție cerebrală',
}


def af_players(rows, fixture_id, team_id):
    found = {}
    for row in rows:
        if (row.get('fixture') or {}).get('id') != fixture_id or (row.get('team') or {}).get('id') != team_id:
            continue
        p = row.get('player') or {}
        name = str(p.get('name') or '').strip()
        if not name:
            continue
        raw_type = str(p.get('type') or '').strip()
        reason = str(p.get('reason') or '').strip()
        status = {'missing fixture':'missing','questionable':'questionable'}.get(raw_type.casefold(),'unknown')
        key = str(p.get('id') or news_normalize(name))
        entry = {'name':name,'status':status,'source_status':raw_type,
                 'reason':AF_REASONS.get(reason.casefold(),reason or 'Motiv nespecificat'), 'original_reason':reason}
        if key in found and found[key] != entry:
            # Raportări contradictorii: nu alegem arbitrar certitudinea mai mare.
            previous = found[key]
            entry['status'] = 'conflict' if previous['status'] != status else status
            if previous['original_reason'] != reason:
                entry['reason'] = ' / '.join(dict.fromkeys([previous['reason'],entry['reason']]))
        found[key] = entry
    return sorted(found.values(),key=lambda p:({'missing':0,'questionable':1,'conflict':2,'unknown':3}[p['status']],p['name'].casefold()))


async def af_get(client, endpoint, params):
    response = await client.get(AF_BASE + endpoint, params=params)
    if response.status_code in (401,403):
        raise ValueError('Cheie API-Football invalidă sau acces nepermis.')
    if response.status_code == 429:
        raise ValueError('Limita API-Football a fost atinsă.')
    response.raise_for_status()
    data = response.json()
    if not isinstance(data,dict):
        raise ValueError('Răspuns API-Football invalid.')
    errors = data.get('errors')
    if errors:
        raise ValueError('API-Football nu permite solicitarea (verifică cheia, limita și sezonul disponibil în plan).')
    rows = data.get('response')
    if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
        raise ValueError('Răspuns API-Football incomplet.')
    if (data.get('paging') or {}).get('total',1) > 1:
        raise ValueError('Răspuns paginat incomplet; informațiile nu pot fi validate.')
    return rows


async def af_cached(client,today,endpoint,params):
    key = (today,endpoint,tuple(sorted(params.items())))
    now = datetime.now(timezone.utc)
    cached = absence_cache.get(key)
    if cached and cached[0] > now:
        if cached[2]:
            raise ValueError(cached[2])
        return cached[1], cached[3]
    try:
        rows = await af_get(client,endpoint,params)
    except Exception as exc:
        message = str(exc) if isinstance(exc,ValueError) else 'API-Football nu a răspuns. Reîncearcă mai târziu.'
        absence_cache[key] = (now+timedelta(minutes=10),[],message,now.isoformat())
        raise ValueError(message) from None
    stamp = datetime.now(timezone.utc)
    absence_cache[key] = (stamp+timedelta(seconds=AF_TTL),rows,None,stamp.isoformat())
    return rows, stamp.isoformat()


@app.get('/api/injuries/today')
async def daily_player_absences():
    today,start,end = day_bounds()
    picks = list(todays_standings_picks(start,end).values())
    matches = [{**pick,'teams':[{'team':pick['home_team'],'players':[]},{'team':pick['away_team'],'players':[]}]} for pick in picks]
    result = {'local_date':today.isoformat(),'matches':matches,'configured':bool(AF_TOKEN),
              'source':'API-Football (API-Sports)','updated_at':datetime.now(timezone.utc).isoformat()}
    if not matches:
        return result
    if not AF_TOKEN:
        result['error'] = 'Configurează API_FOOTBALL_TOKEN în Render pentru lista nominală. Articolele de presă sunt disponibile separat.'
        return result
    async with absence_lock:
        for k in list(absence_cache):
            if k[0] != today:
                absence_cache.pop(k,None)
        async with httpx.AsyncClient(timeout=15,headers={'x-apisports-key':AF_TOKEN}) as client:
            try:
                fixtures,_ = await af_cached(client,today,'/fixtures',{'date':today.isoformat(),'timezone':'Europe/Bucharest'})
            except ValueError as exc:
                result['error'] = str(exc)
                return result
            mapped = {}
            for m in matches:
                fixture = af_find_fixture(m,fixtures)
                if fixture is None:
                    m['error'] = 'Meciul nu a putut fi identificat unic în API-Football (nume, oră sau acoperire diferite).'
                    continue
                mapped[m['match_id']] = fixture
            ids = sorted({f['fixture']['id'] for f in mapped.values()})
            by_id = {}
            for i in range(0,len(ids),20):
                batch = ids[i:i+20]
                try:
                    rows,stamp = await af_cached(client,today,'/injuries',{'ids':'-'.join(map(str,batch))})
                    for fid in batch:
                        by_id[fid] = (rows,stamp,None)
                except ValueError as exc:
                    for fid in batch:
                        by_id[fid] = ([],None,str(exc))
            for m in matches:
                fixture = mapped.get(m['match_id'])
                if not fixture:
                    continue
                fid = fixture['fixture']['id']
                rows,stamp,error = by_id[fid]
                if error:
                    m['error'] = error
                    continue
                m['fetched_at'] = stamp
                for side,team in zip(('home','away'),m['teams']):
                    tid = fixture['teams'][side]['id']
                    team['players'] = af_players(rows,fid,tid)
                    team['checked'] = True
    return result
