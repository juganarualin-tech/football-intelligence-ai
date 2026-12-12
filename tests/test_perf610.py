"""Teste mock 6.10.4: performanță taburi cu surse lente/căzute.

Fără rețea, fără chei reale. Fiecare tab principal trebuie să răspundă
rapid din date salvate/cache (stale-while-revalidate), niciodată 502
din cauza unei surse lente; refresh-ul are deadline și stare finală.
"""
import asyncio, json, os, sys, tempfile, time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
for var in ('FOOTBALL_DATA_TOKEN', 'API_FOOTBALL_KEY', 'PITCHAPI_KEY',
            'ODDS_API_KEY', 'HIGHLIGHTLY_API_KEY'):
    os.environ.pop(var, None)
import app
import free_sources

assert app.APP_VERSION == '6.10.4'
app.init_db()
app.TAB_WAIT_SECONDS = 0.5          # test rapid; producție: 3s
today = app.day_bounds()[0]
yesterday = today - timedelta(days=1)
kickoff = datetime.combine(yesterday, datetime.min.time(),
                           tzinfo=app.LOCAL_TZ) + timedelta(hours=20)
stamp = (kickoff - timedelta(hours=5)).astimezone(timezone.utc).isoformat()
with app.db() as con:
    con.execute(
        "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
        "competition,market,selection,probability,confidence,rationale,"
        "source_updated,created_at,model_version,status,actual_result) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (4242, kickoff.astimezone(timezone.utc).isoformat(), 'Arsenal',
         'Chelsea', 'Premier League', 'Over/Under', 'Over 1.5', 0.9,
         'HIGH', 'test', stamp, stamp, app.MODEL_VERSION, 'WON', '2-1'))
    con.execute(
        "INSERT INTO daily_tickets(local_date,created_at,selections) "
        "VALUES(?,?,?)",
        (yesterday.isoformat(), stamp, json.dumps([{
            'id': 1, 'match_id': 4242, 'home_team': 'Arsenal',
            'away_team': 'Chelsea',
            'kickoff': kickoff.astimezone(timezone.utc).isoformat(),
            'market': 'Over/Under', 'selection': 'Over 1.5',
            'probability': 0.9}])))
# meci salvat azi, pentru fallback Program + Analiză avansată
today_kickoff = (datetime.combine(today, datetime.min.time(),
                 tzinfo=app.LOCAL_TZ) + timedelta(hours=20))
app.remember_matches([{
    'id': 777, 'utcDate': today_kickoff.astimezone(timezone.utc).isoformat(),
    'status': 'TIMED', 'competition': {'id': 1, 'name': 'Liga Test'},
    'homeTeam': {'id': 11, 'name': 'Echipa A'},
    'awayTeam': {'id': 22, 'name': 'Echipa B'},
    'score': {'fullTime': {'home': None, 'away': None}}}])

from fastapi.testclient import TestClient

TIMES = {}

def timed(client, label, path, **kw):
    t0 = time.monotonic()
    r = client.get(path, **kw)
    dt = time.monotonic() - t0
    TIMES[label] = round(dt, 3)
    assert r.status_code == 200, (label, r.status_code, r.text[:300])
    assert dt < 2.0, (label, dt)
    return r.json()

def slow(payload, delay=1.2):
    async def producer(*args, **kwargs):
        await asyncio.sleep(delay)
        return payload
    return producer

def slow_sync(payload, delay=1.2):
    def producer(*args, **kwargs):
        time.sleep(delay)
        return payload
    return producer

# --- producători lenți (1.2s) pentru fiecare tab
app._matches_producer = slow({'matches': [{'id': 777}], 'count': 1,
    'local_date': today.isoformat(), 'source': 'mock', 'notices': []})
app._daily_news_producer = slow({'local_date': today.isoformat(),
    'teams': [{'team': 'Arsenal', 'items': []}], 'source': 'mock', 'updated_at': '2026-12-12T00:00:00+00:00'})
app._daily_standings_producer = slow({'local_date': today.isoformat(),
    'competitions': [{'name': 'Liga Test'}], 'match_count': 1,
    'unresolved_matches': []})
async def slow_context(view='form'):
    await asyncio.sleep(1.2)
    return {'local_date': today.isoformat(), 'view': view,
            'matches': [{'home_team': 'Echipa A'}], 'history_days': 180, 'updated_at': '2026-12-12T00:00:00+00:00'}
app._daily_context_producer = slow_context
app._advanced_analysis_producer = slow({'match': {'id': 777},
    'analysis': {'complete': True}, 'weather': 'mock', 'notices': []})
app._history_results_producer = slow({'day': yesterday.isoformat(),
    'matches': [{'match_id': 4242}],
    'summary': {'won': 1, 'lost': 0, 'pending': 0, 'ticket': {'status': 'WON'}},
    'sources': ['mock'], 'notices': [], 'storage': 'sqlite'})
app._history_stats_sync = slow_sync({'local_date': today.isoformat(),
    'periods': {'90': {'predictions': {'won': 1}}}})
app._stats_sync = slow_sync({'settled': 1, 'won': 1, 'lost': 0,
    'pending': 0, 'by_competition': [], 'calibration': {}, 'detail': {}})
app._saved_archive_sync = slow_sync({'total': 1, 'offset': 0, 'limit': 100,
    'predictions': [{'id': 1}]})
app._predictions_producer = slow({'predictions': [{'id': 1}],
    'local_date': today.isoformat(), 'refresh': None})
app._daily_tickets_producer = slow({'local_date': today.isoformat(),
    'today': None, 'history': [{'local_date': yesterday.isoformat()}],
    'total': 1, 'offset': 0, 'limit': 30, 'variants': [], 'summary': {'WON': 1, 'LOST': 0, 'PENDING': 0}})
app._euro_predictions_sync = slow_sync({'day': today.isoformat(),
    'predictions': [{'match_id': 1}], 'running': False, 'model_version': 'EURO-TEST'})
async def slow_fdco(a, seasons):
    await asyncio.sleep(1.2)
    return {'leagues': {'PL': {}}, 'total': {'matches': 10},
            'seasons': seasons}, True
free_sources._fdco_compute = slow_fdco

with TestClient(app.app) as client:
    # Program: întâi programul salvat, apoi cache proaspăt
    d = timed(client, 'Program meciuri (fallback salvat)', '/api/matches')
    assert d['refreshing'] and d['matches'], d
    time.sleep(1.6)
    d = timed(client, 'Program meciuri (cache)', '/api/matches')
    assert d['source'] == 'mock' and not d.get('stale'), d

    # Istoric: fallback salvat cu bilet + câștigat, apoi cache
    d = timed(client, 'Istoric rezultate (fallback salvat)',
              '/api/history/results',
              params={'day': yesterday.isoformat()})
    assert d['summary']['won'] == 1 and d['summary']['ticket'], d
    # 6.10.4: payload salvat întâi, îmbogățirea sosește în fundal;
    # așteptăm prin polling mărginit, ca la celelalte taburi.
    deadline = time.monotonic() + 15
    while True:
        d = timed(client, 'Istoric rezultate (cache)',
                  '/api/history/results',
                  params={'day': yesterday.isoformat()})
        if d['sources'] == ['mock']:
            break
        assert time.monotonic() < deadline, d
        time.sleep(0.5)

    d = timed(client, 'Istoric statistici (fallback)', '/api/history/stats')
    assert d['periods']['90']['predictions'], d  # date salvate, nu placeholder
    d = timed(client, 'Statistici (fallback)', '/api/stats')
    assert 'detail' in d and 'calibration' in d, d
    d = timed(client, 'Calibrare istorică (placeholder)',
              '/api/history/backtest')
    assert d.get('refreshing') or d.get('leagues'), d

    d = timed(client, 'Știri (fallback)', '/api/news/today')
    assert d['refreshing'] and d['teams'] == [], d
    d = timed(client, 'Clasament (fallback)', '/api/standings/today')
    assert d['refreshing'] and d['competitions'] == [], d
    for view, label in (('form', 'Formă echipe'), ('h2h', 'H2H'),
                        ('stats', 'Statistici & Live')):
        d = timed(client, label + ' (fallback)', '/api/context/today',
                  params={'view': view})
        # 6.10.4: payload precalculat (poate fi deja gata) sau refreshing
        assert d['refreshing'] or isinstance(d['matches'], list), d
    d = timed(client, 'Analiză avansată (fallback salvat)',
              '/api/analysis/777')
    assert d['match']['id'] == 777 and d['notices'], d
    d = timed(client, 'Arhivă completă (fallback)', '/api/archive/saved')
    assert d['total'] >= 1 and d['predictions'], d  # fallback = arhiva salvată
    d = timed(client, 'Pronosticuri (fallback)', '/api/predictions')
    assert 'predictions' in d and 'refresh' in d, d
    d = timed(client, 'Bilet (fallback)', '/api/tickets')
    assert d['summary']['WON'] >= 1, d  # forma completă din datele salvate
    d = timed(client, 'Pronosticuri europene (fallback)',
              '/api/euro/predictions')
    assert 'model_version' in d, d
    d = timed(client, 'Health', '/api/health')
    assert d['version'] == '6.10.4', d
    d = timed(client, 'Health (cache)', '/api/health')
    assert d['version'] == '6.10.4', d

    # după terminarea joburilor de fundal (unul câte unul, în coadă),
    # cache-ul e proaspăt și instant; așteptăm prin polling mărginit
    for label, path, kw in (
            ('Știri (cache)', '/api/news/today', {}),
            ('Clasament (cache)', '/api/standings/today', {}),
            ('Formă echipe (cache)', '/api/context/today',
             {'params': {'view': 'form'}}),
            ('Analiză avansată (cache)', '/api/analysis/777', {}),
            ('Arhivă completă (cache)', '/api/archive/saved', {}),
            ('Bilet (cache)', '/api/tickets', {}),
            ('Calibrare istorică (cache)', '/api/history/backtest', {})):
        deadline = time.monotonic() + 30
        while True:
            d = timed(client, label, path, **kw)
            if not d.get('refreshing'):
                break
            assert time.monotonic() < deadline, (label, d)
            time.sleep(0.5)

    # sursă căzută: degradare cu mesaj, nu 502; a doua cerere instant
    async def broken(*args, **kwargs):
        raise RuntimeError('provider down')
    app._daily_news_producer = broken
    app._tab_mem.clear()
    with app.db() as con:
        con.execute("DELETE FROM provider_cache")
    d = timed(client, 'Știri (sursă căzută)', '/api/news/today')
    assert d['teams'] == [] and d.get('cache_notice'), d
    d = timed(client, 'Știri (sursă căzută, repetat)', '/api/news/today')
    assert d['teams'] == [], d

    home = client.get('/').text
    assert '6.10.4' in home
    sw = client.get('/static/sw.js').text
    assert 'football-offline-v6104' in sw

# --- dedupe: deschideri simultane = un singur producător
calls = {'n': 0}
async def dedupe_check():
    async def producer():
        calls['n'] += 1
        await asyncio.sleep(0.3)
        return {'ok': True}
    results = await asyncio.gather(*(
        app.tab_response('test-dedupe', {}, 60, producer, {'ok': False})
        for _ in range(5)))
    assert calls['n'] == 1, calls
    assert all(r['ok'] for r in results), results
    # stale servit instant cât producătorul atârnă
    key = app._tab_key('test-stale', {})
    app._tab_mem[key] = (datetime.now(timezone.utc) - timedelta(seconds=1000), {'ok': 'vechi'})
    async def hanging():
        await asyncio.sleep(5)
        return {'ok': 'nou'}
    t0 = time.monotonic()
    r = await app.tab_response('test-stale', {}, 60, hanging, {'ok': False})
    assert time.monotonic() - t0 < 0.5 and r['ok'] == 'vechi' and r['stale'], r
    for job in list(app._tab_jobs.values()):
        job.cancel()
asyncio.run(dedupe_check())

# --- refresh: deadline total, stare finală error, lock eliberat
async def hanging_refresh():
    await asyncio.sleep(30)
app._refresh_once = hanging_refresh
app.FD_TOKEN = 'test-token'
app.REFRESH_DEADLINE_SECONDS = 0.5
asyncio.run(app.run_manual_refresh())
state = app.refresh_state
assert state['state'] == 'error' and state.get('error'), state
assert not app.refresh_lock.locked(), 'lock-ul refresh trebuie eliberat'
print('Refresh deadline: stare finală =', state['state'],
      '| motiv:', state['error'][:80])

print('\nTimpi de răspuns în teste (secunde):')
for label, dt in TIMES.items():
    print(f'  {label}: {dt}')
print('TOATE TESTELE 6.10.4 AU TRECUT')
