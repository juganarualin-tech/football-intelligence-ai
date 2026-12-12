"""Teste mock 6.10.9: regresiile live cu placeholder-uri goale.

Fiecare secțiune trebuie să servească datele salvate corect; un
placeholder/cache incomplet nu înlocuiește niciodată datele reale.
Fără rețea, fără chei reale.
"""
import asyncio, json, os, sys, tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
for var in ('FOOTBALL_DATA_TOKEN', 'API_FOOTBALL_KEY', 'PITCHAPI_KEY',
            'ODDS_API_KEY', 'HIGHLIGHTLY_API_KEY'):
    os.environ.pop(var, None)
import app
import free_sources as fs

assert app.APP_VERSION == '6.10.9'
app.init_db()
app.TAB_WAIT_SECONDS = 0.3
today = app.day_bounds()[0]
kickoff = (datetime.combine(today, datetime.min.time(), tzinfo=app.LOCAL_TZ)
           + timedelta(hours=20))
stamp = (kickoff - timedelta(hours=5)).astimezone(timezone.utc).isoformat()
teams = [('Arsenal', 'Chelsea'), ('Liverpool', 'Everton'),
         ('Real Madrid', 'Sevilla')]
with app.db() as con:
    for i, (h, a) in enumerate(teams):
        con.execute(
            "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
            "competition,market,selection,probability,confidence,rationale,"
            "source_updated,created_at,model_version,status,actual_result) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (9000 + i, kickoff.astimezone(timezone.utc).isoformat(), h, a,
             'Liga Test', 'Over/Under', 'Over 1.5', 0.9 - i * 0.01,
             'HIGH', 'test', stamp, stamp, app.MODEL_VERSION,
             'PENDING', None))
    selections = [{'id': i + 1, 'match_id': 9000 + i, 'home_team': h,
                   'away_team': a,
                   'kickoff': kickoff.astimezone(timezone.utc).isoformat(),
                   'competition': 'Liga Test', 'market': 'Over/Under',
                   'selection': 'Over 1.5', 'probability': 0.9}
                  for i, (h, a) in enumerate(teams)]
    con.execute("INSERT INTO daily_tickets(local_date,created_at,selections) "
                "VALUES(?,?,?)",
                (today.isoformat(), stamp, json.dumps(selections)))

from fastapi.testclient import TestClient


def poison(name, params, payload):
    key = app._tab_key(name, params)
    app._tab_mem[key] = (datetime.now(timezone.utc), payload)
    app._tab_errors.pop(key, None)
    return key


async def boom(*a, **k):
    raise RuntimeError('sursă căzută (mock)')


with TestClient(app.app) as client:
    # 1) Bilet: cache placeholder fără summary + producător căzut ->
    #    biletul salvat, forma completă, revision_status explicit.
    poison('tickets', {'day': today.isoformat(), 'offset': 0, 'limit': 30},
           {'local_date': today.isoformat(), 'today': None, 'history': []})
    orig = app._daily_tickets_producer
    app._daily_tickets_producer = boom
    try:
        d = client.get('/api/tickets').json()
    finally:
        app._daily_tickets_producer = orig
    assert d['today'] and len(d['today']['selections']) == 3, d
    assert d['summary'] == {'WON': 0, 'LOST': 0, 'PENDING': 1}, d['summary']
    assert 'Nerevizuit' in d['today']['revision_status'], d['today']
    print('PASS bilet salvat + summary complet + revision_status')

    # 2) Pronosticuri azi: producător căzut -> rândurile salvate.
    app._tab_mem.clear()
    orig = app._predictions_producer
    app._predictions_producer = boom
    try:
        d = client.get('/api/predictions?status=TODAY').json()
    finally:
        app._predictions_producer = orig
    assert len(d['predictions']) == 3, d
    print('PASS pronosticuri azi din datele salvate')

    # 3) Istoric azi: placeholder gol în cache -> meciuri + bilet salvate.
    poison('history', {'day': today.isoformat(), 'saved_only': 'False'},
           {'day': today.isoformat(), 'matches': [], 'summary': None})
    d = client.get(f'/api/history/results?day={today.isoformat()}').json()
    assert d['summary']['pending'] == 3, d['summary']
    assert d['summary']['ticket'] is not None, d['summary']
    assert len(d['matches']) >= 3, d['matches']
    print('PASS istoric azi: pending + bilet, nu zero-uri')

    # 4) Arhivă: cache otrăvit total=0 -> datele reale.
    poison('archive-saved', {'offset': 0, 'limit': 100, 'status': '', 'q': ''},
           {'total': 0, 'offset': 0, 'limit': 100, 'predictions': []})
    # total=0 cu listă goală e formă validă doar dacă chiar nu există date;
    # producătorul real trebuie să câștige după expirarea cache-ului:
    app._tab_expire_all()
    d = client.get('/api/archive/saved').json()
    assert d['total'] == 3 and len(d['predictions']) == 3, d
    print('PASS arhivă completă din datele salvate')

    # 5) Știri: producător căzut -> echipele meciurilor salvate rămân.
    app._tab_mem.clear()
    orig = app._daily_news_producer
    app._daily_news_producer = boom
    try:
        d = client.get('/api/news/today').json()
    finally:
        app._daily_news_producer = orig
    assert len(d['teams']) >= 6, d
    print('PASS știri: echipele salvate, nu tab gol')

    # 6) Statistici & Live (context stats): producător căzut -> meciuri salvate.
    app._tab_mem.clear()
    orig = app._daily_context_producer
    app._daily_context_producer = boom
    try:
        d = client.get('/api/context/today?view=stats').json()
    finally:
        app._daily_context_producer = orig
    assert len(d['matches']) >= 3 and 'live' in d['matches'][0], d
    print('PASS Statistici & Live din meciurile salvate')

    # 7) Statistici: placeholder zero în cache -> valori reale.
    poison('stats', {'day': today.isoformat()},
           {'settled': 0, 'won': 0, 'lost': 0, 'pending': 0,
            'by_competition': []})
    d = client.get('/api/stats').json()
    assert d['pending'] == 3 and 'detail' in d and 'calibration' in d, d
    poison('history-stats', {'day': today.isoformat()},
           {'local_date': today.isoformat(), 'periods': {}})
    d = client.get('/api/history/stats').json()
    assert d['periods']['90']['predictions']['pending'] == 3, d
    print('PASS statistici reale, nu zero-uri din placeholder')

    # 8) Sigle: endpointul întoarce toate numele cerute.
    async def badge_json(url, params=None, headers=None, timeout=6):
        return {'teams': [{'strTeam': params['t'], 'strSport': 'Soccer',
                           'strBadge': 'https://r2.thesportsdb.com/x.png',
                           'strColour1': '#FF0000'}]}
    orig_json = fs._http_json
    fs._http_json = badge_json
    try:
        d = client.get('/api/badges?teams=Arsenal,Chelsea').json()
    finally:
        fs._http_json = orig_json
    assert set(d['profiles']) == {'Arsenal', 'Chelsea'}, d
    assert d['profiles']['Arsenal']['badge'].endswith('x.png'), d
    print('PASS sigle TheSportsDB pentru toate echipele cerute')

    home = client.get('/').text
    assert '6.10.9' in home
    assert 'summary.WON||0' in home, 'frontend defensiv la summary'
    assert 'revision_status' in home
    assert 'retry=true' in home, 'hidratarea siglelor reîncearcă'
    print('PASS frontend defensiv + revision_status + retry sigle')

# 9) Calibrare istorică: eșecul nu se cache-uiește ca 0 final.
class FakeApp:
    def __init__(self):
        self.cache = {}
    def cache_key(self, name, params):
        return name + ':' + json.dumps(params, sort_keys=True)
    def cache_read(self, key):
        return self.cache.get(key)
    def cache_read_stale(self, key):
        return self.cache.get('stale:' + key)
    def cache_write(self, key, value, ttl):
        self.cache[key] = value

fake = FakeApp()
async def fdco_fail(url, params=None, headers=None, timeout=6):
    raise RuntimeError('descărcare eșuată (mock)')
orig_text = fs._http_text
fs._http_text = fdco_fail
async def fdco_fail_check():
    first = await fs.fdco_backtest(fake)
    assert first.get('refreshing') and first['total']['matches'] == 0
    await asyncio.sleep(0.5)
    key = fake.cache_key('fdco-backtest-v3',
                         {'seasons': ','.join(fs.fdco_seasons())})
    assert key not in fake.cache, 'eșecul nu trebuie cache-uit ca rezultat'
    # stale gol otrăvit e ignorat, nu servit ca adevăr
    fake.cache['stale:' + key] = {'total': {'matches': 0}, 'leagues': []}
    out = await fs.fdco_backtest(fake)
    assert out.get('refreshing'), out
asyncio.run(fdco_fail_check())

async def fdco_ok(url, params=None, headers=None, timeout=6):
    return ('Date,HomeTeam,AwayTeam,FTHG,FTAG,AvgCH,AvgCD,AvgCA\n'
            '12/12/2026,A,B,2,1,2.0,3.4,3.8\n')
fs._http_text = fdco_ok
async def fdco_recover():
    for _ in range(50):
        out = await fs.fdco_backtest(fake)
        if out['total']['matches'] > 0:
            return out
        await asyncio.sleep(0.1)
    return out
out = asyncio.run(fdco_recover())
fs._http_text = orig_text
assert out['total']['matches'] == 33 and out['leagues'], out['total']
print('PASS calibrare istorică: eșecul nu devine 0 cache-uit, recuperarea merge')

# 10) Sigle: eroarea de rețea nu otrăvește cache-ul negativ.
calls = []
async def flaky_json(url, params=None, headers=None, timeout=6):
    calls.append(params['t'])
    if len(calls) == 1:
        raise RuntimeError('rețea căzută (mock)')
    return {'teams': [{'strTeam': 'Liverpool', 'strSport': 'Soccer',
                       'strBadge': 'https://r2.thesportsdb.com/a.png'}]}
fs._http_json = flaky_json
app.cache.clear() if hasattr(app, 'cache') else None
first = asyncio.run(fs.team_badge(app, 'Liverpool'))
second = asyncio.run(fs.team_badge(app, 'Liverpool'))
fs._http_json = orig_json
# 6.10.9: varianta canonică reușește la aceeași cerere după eroarea
# de rețea; a doua cerere vine din cache, fără apel nou.
assert first and first.endswith('a.png'), (first, second)
assert second == first and len(calls) == 2, calls
print('PASS sigle: eroarea nu se cache-uiește negativ')

print('TOATE TESTELE 6.10.9 AU TRECUT')
