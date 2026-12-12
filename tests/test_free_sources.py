"""Teste mock pentru sursele gratuite 6.5.0 (fără rețea, fără chei reale).

Rulare: .venv/bin/python tests/test_free_sources.py
"""
import asyncio, json, os, sqlite3, sys, tempfile, unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timezone, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import free_sources as fs

NOW = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)


def canonical(name):
    text = unicodedata.normalize('NFKD', str(name or ''))
    text = ''.join(c for c in text if not unicodedata.combining(c)).casefold()
    return ' '.join(x for x in text.replace('-', ' ').split()
                    if x not in {'fc', 'cf', 'afc', 'sc', 'ac', 'calcio', 'club'})


def utc(value):
    try:
        t = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return t.astimezone(timezone.utc) if t.tzinfo else None
    except (ValueError, TypeError):
        return None


def prediction_won(market, selection, hg, ag):
    if market == 'Ambele marchează':
        return (hg > 0 and ag > 0) == (selection == 'Da')
    if selection == 'Gazdele marchează':
        return hg > 0
    if selection == 'Oaspeții marchează':
        return ag > 0
    return None


class FakeApp:
    HIGHLIGHTLY_API_KEY = 'mock-key'
    THESPORTSDB_API_KEY = ''
    LOCAL_TZ = ZoneInfo('Europe/Bucharest')
    canonical_team = staticmethod(canonical)
    utc = staticmethod(utc)
    prediction_won = staticmethod(prediction_won)

    def __init__(self):
        self.cache = {}
        fd, self.db_path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        with self.db() as con:
            con.executescript("""
            CREATE TABLE api_usage(usage_key TEXT PRIMARY KEY, requests INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE predictions(id INTEGER PRIMARY KEY, match_id INTEGER, kickoff TEXT,
                created_at TEXT, source_updated TEXT, home_team TEXT, away_team TEXT,
                market TEXT, selection TEXT, status TEXT DEFAULT 'PENDING', actual_result TEXT);
            CREATE TABLE euro_predictions(match_id INTEGER PRIMARY KEY, local_date TEXT,
                kickoff TEXT, created_at TEXT, payload TEXT,
                status TEXT DEFAULT 'PENDING', actual_result TEXT);
            """)

    @contextmanager
    def db(self):
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()

    def cache_key(self, path, params):
        return path + ':' + json.dumps(params, sort_keys=True)

    def cache_read(self, key):
        return self.cache.get(key)

    def cache_write(self, key, data, ttl):
        self.cache[key] = data


app = FakeApp()
kick = (NOW - timedelta(hours=3)).isoformat()
created = (NOW - timedelta(hours=9)).isoformat()

# --- Highlightly: parsare, potrivire strictă, penalty-uri excluse
raw = {'id': 7, 'date': kick, 'homeTeam': {'name': 'Arsenal'},
       'awayTeam': {'name': 'Chelsea'}, 'league': {'name': 'Premier League'},
       'state': {'description': 'Finished', 'score': {'current': '2 - 1'}}}
parsed = fs.parse_highlightly_match(app, raw)
assert parsed['finished'] and parsed['score'] == [2, 1]
pen = fs.parse_highlightly_match(app, {**raw, 'state': {
    'description': 'Finished after penalties', 'score': {'current': '5 - 4'}}})
assert not pen['finished'] and pen['finished_extra']
assert fs.find_highlightly(app, [parsed], 'Arsenal FC', 'Chelsea', kick)['id'] == 7
assert fs.find_highlightly(app, [parsed, parsed], 'Arsenal', 'Chelsea', kick) is None
assert fs.find_highlightly(app, [parsed], 'Arsenal', 'Liverpool', kick) is None

lineups = fs.parse_lineups({'homeTeam': {'name': 'Arsenal', 'formation': '4-3-3',
    'initialLineup': [[{'name': 'Raya'}], [{'name': 'Saliba'}, {'name': 'Gabriel'}]]},
    'awayTeam': {'name': 'Chelsea', 'formation': '4-2-3-1',
    'initialLineup': [[{'name': 'Sanchez'}]]}})
assert len(lineups) == 2 and lineups[0]['players'] == ['Raya', 'Saliba', 'Gabriel']
assert lineups[0]['source'] == 'Highlightly'
injuries = fs.parse_injuries([{'homeTeam': {'name': 'Arsenal', 'injuries': [
    {'player': {'name': 'Saka'}, 'reason': 'Hamstring', 'status': 'Out'}]}}])
assert injuries[0]['player'] == 'Saka' and injuries[0]['team'] == 'Arsenal'
assert fs.parse_injuries([{'id': 1}]) == []

# --- Highlightly: fără cheie nu se face niciun apel; buget + cache
calls = []
async def fake_json(url, params=None, headers=None, timeout=6):
    calls.append(url)
    return {'data': [raw]}
fs._http_json = fake_json
no_key = FakeApp(); no_key.HIGHLIGHTLY_API_KEY = ''
assert asyncio.run(fs.highlightly_matches(no_key, date(2026, 12, 12))) == []
assert calls == []
rows = asyncio.run(fs.highlightly_matches(app, date(2026, 12, 12)))
assert len(rows) == 1 and len(calls) == 1
asyncio.run(fs.highlightly_matches(app, date(2026, 12, 12)))  # cache
assert len(calls) == 1
fs.HIGHLIGHTLY_DAILY_LIMIT = 1  # bugetul zilei deja consumat de apelul de mai sus
app.cache.clear()
asyncio.run(fs.highlightly_matches(app, date(2026, 12, 12), force=True))
assert len(calls) == 1, 'bugetul local trebuie să oprească apelurile'
fs.HIGHLIGHTLY_DAILY_LIMIT = 60

# --- Highlightly: evaluare de rezervă doar PENDING, pre-start, timp regulamentar
with app.db() as con:
    con.execute("INSERT INTO predictions VALUES(1,100,?,?,?,?,?,'Ambele marchează','Da','PENDING',NULL)",
                (kick, created, created, 'Arsenal', 'Chelsea'))
    con.execute("INSERT INTO predictions VALUES(2,101,?,?,?,?,?,'Gazdele marchează','Gazdele marchează','WON','1-0')",
                (kick, created, created, 'Arsenal', 'Chelsea'))
    con.execute("INSERT INTO euro_predictions VALUES(200,'2026-12-12',?,?,?,'PENDING',NULL)",
                (kick, created, json.dumps({'home_team': 'Arsenal',
                                             'away_team': 'Chelsea', 'selection': '1'})))
changed = asyncio.run(fs.highlightly_settle(app))
assert changed == 2, changed
with app.db() as con:
    rows = {r['id']: (r['status'], r['actual_result'])
            for r in con.execute('SELECT * FROM predictions')}
    euro = con.execute('SELECT status,actual_result FROM euro_predictions').fetchone()
assert rows[1] == ('WON', '2-1') and rows[2] == ('WON', '1-0')
assert (euro['status'], euro['actual_result']) == ('WON', '2-1')

# --- ClubElo: parsare + alias + degradare grațioasă
csv_text = ('Rank,Club,Country,Level,Elo,From,To\n'
            '1,Man City,ENG,1,2045.2,2026-12-01,2026-12-31\n'
            '2,Arsenal,ENG,1,1990.7,2026-12-01,2026-12-31\n'
            + ''.join(f'{i},Echipa {i},ENG,2,1500,2026-12-01,2026-12-31\n'
                      for i in range(3, 80)))
ratings = fs.parse_clubelo(app, csv_text)
assert ratings['manchester city']['elo'] == 2045
async def fake_text(url, params=None, headers=None, timeout=6):
    if 'clubelo' in url:
        return csv_text
    raise AssertionError(url)
fs._http_text = fake_text
ctx = asyncio.run(fs.clubelo_context(app, 'Manchester City', 'Arsenal FC'))
assert ctx['home']['elo'] == 2045 and ctx['difference'] == 54
async def broken_text(url, params=None, headers=None, timeout=6):
    raise RuntimeError('sursa picată')
fs._http_text = broken_text
app.cache.clear()
assert asyncio.run(fs.clubelo_context(app, 'Arsenal', 'Chelsea')) is None

# --- football-data.co.uk: statistici piețe + sezoane + cache săptămânal
assert fs.fdco_seasons(date(2026, 12, 12)) == ['2425', '2526', '2627']
sample = [
    {'HomeTeam': 'A', 'AwayTeam': 'B', 'FTHG': '2', 'FTAG': '1',
     'AvgCH': '2.0', 'AvgCD': '3.4', 'AvgCA': '3.8', 'AvgC>2.5': '1.9', 'AvgC<2.5': '1.9'},
    {'HomeTeam': 'C', 'AwayTeam': 'D', 'FTHG': '0', 'FTAG': '0',
     'AvgCH': '2.6', 'AvgCD': '3.1', 'AvgCA': '2.9'},
    {'HomeTeam': 'E', 'AwayTeam': 'F', 'FTHG': '', 'FTAG': ''},
]
stats = fs.fdco_market_stats(sample)
markets = {m['market']: m for m in stats['markets']}
assert stats['matches'] == 2
assert markets['Over 1.5']['rate'] == 0.5
assert markets['BTTS Yes']['rate'] == 0.5
assert markets['Gazdele marchează']['rate'] == 0.5
assert stats['favourite_1x2'] == {'n': 2, 'rate': 0.5}
assert stats['closing_odds_calibration']['1X2']['n'] == 2
fetches = []
async def fdco_text(url, params=None, headers=None, timeout=6):
    fetches.append(url)
    return ('Date,HomeTeam,AwayTeam,FTHG,FTAG,AvgCH,AvgCD,AvgCA\n'
            '12/12/2026,A,B,2,1,2.0,3.4,3.8\n')
fs._http_text = fdco_text
app.cache.clear()
async def fdco_first():
    # 6.11.0: primul calcul rulează în fundal, răspunsul e placeholder rapid
    first = await fs.fdco_backtest(app)
    assert first.get('refreshing'), first
    for _ in range(50):
        await asyncio.sleep(0.1)
        out = await fs.fdco_backtest(app)
        if out['total']['matches'] == 33:
            return out
    return out
backtest = asyncio.run(fdco_first())
assert backtest['total']['matches'] == 33 and len(fetches) == 33
asyncio.run(fs.fdco_backtest(app))
assert len(fetches) == 33, 'al doilea apel trebuie servit din cache-ul săptămânal'

# --- TheSportsDB: potrivire siglă, gazdă sigură, cache negativ
badge_data = {'teams': [{'strTeam': 'Arsenal', 'strSport': 'Soccer',
                         'strBadge': 'https://r2.thesportsdb.com/images/arsenal.png'}]}
assert fs.parse_badge(app, badge_data, 'Arsenal FC').endswith('arsenal.png')
assert fs.parse_badge(app, badge_data, 'Chelsea') is None
assert fs.parse_badge(app, {'teams': [{'strTeam': 'Arsenal', 'strSport': 'Soccer',
    'strBadge': 'https://evil.example/x.png'}]}, 'Arsenal') is None
badge_calls = []
async def badge_json(url, params=None, headers=None, timeout=6):
    badge_calls.append(params['t'])
    return badge_data if params['t'] == 'Arsenal' else {'teams': None}
fs._http_json = badge_json
app.cache.clear()
assert asyncio.run(fs.team_badge(app, 'Arsenal')).endswith('arsenal.png')
assert asyncio.run(fs.team_badge(app, 'Arsenal')).endswith('arsenal.png')
assert badge_calls == ['Arsenal'], 'cache lung: un singur apel'
assert asyncio.run(fs.team_badge(app, 'Echipă Necunoscută')) is None
assert asyncio.run(fs.team_badge(app, 'Echipă Necunoscută')) is None
# 6.11.0: răspunsul gol nu se cache-uiește negativ (otrăvea siglele);
# a doua cerere reîncearcă sursa.
assert badge_calls.count('Echipă Necunoscută') >= 2, 'fără cache negativ pe răspuns gol'

print('test_free_sources: OK')
