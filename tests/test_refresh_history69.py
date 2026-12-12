"""Teste mock 6.9.0: buton Actualizează fiabil + istoric rapid.

Fără rețea, fără chei reale: refresh lent, apăsări repetate, citire
istoric în timpul refresh-ului, surse externe care eșuează/timeout.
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
import ticket_odds

assert app.APP_VERSION == '6.10.4'
app.init_db()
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
            'id': 1, 'match_id': 4242, 'home_team': 'Arsenal', 'away_team': 'Chelsea',
            'kickoff': kickoff.astimezone(timezone.utc).isoformat(),
            'market': 'Over/Under', 'selection': 'Over 1.5',
            'probability': 0.9}])))

from fastapi.testclient import TestClient

# --- istoric salvat: rapid, complet, chiar dacă sursele externe pică
async def broken_schedule(*args, **kwargs):
    raise RuntimeError('provider down')

async def slow_schedule(*args, **kwargs):
    await asyncio.sleep(5)
    raise RuntimeError('provider timeout')

orig_schedule = app.combined_schedule
with TestClient(app.app) as client:
    t0 = time.monotonic()
    r = client.get('/api/history/results',
                   params={'day': yesterday.isoformat(), 'saved_only': True})
    assert r.status_code == 200 and time.monotonic() - t0 < 3, r.text
    data = r.json()
    assert data['summary']['won'] == 1 and data['summary']['ticket'], data
    assert any(m['match_id'] == 4242 for m in data['matches']), data

    for fake in (broken_schedule, slow_schedule):
        app.combined_schedule = fake
        app.history_background_days.clear()
        t0 = time.monotonic()
        r = client.get('/api/history/results',
                       params={'day': yesterday.isoformat()})
        elapsed = time.monotonic() - t0
        assert r.status_code == 200 and elapsed < 3, (elapsed, r.text)
        data = r.json()
        assert data['summary']['won'] == 1, data  # niciodată pagină goală
        assert data['settlement_running'] is True, data
        time.sleep(0.3)
    app.combined_schedule = orig_schedule
    print('PASS istoric salvat rapid cu surse externe căzute/lente')

    # --- Actualizează: pornire imediată, fără dublare, stare vizibilă
    calls = {'n': 0}

    async def slow_refresh():
        calls['n'] += 1
        await asyncio.sleep(1.2)
        return {'ok': True, 'new_predictions': 0, 'settled': 0,
                'updated_at': datetime.now(timezone.utc).isoformat()}

    async def noop_collect(_app):
        return None

    app.refresh = slow_refresh
    app.FD_TOKEN = 'test-token'
    ticket_odds.collect = noop_collect
    app.publish_daily_ticket = lambda *a, **k: None
    with app.db() as con:
        con.execute('DELETE FROM public_refresh_limit')

    t0 = time.monotonic()
    r1 = client.post('/api/refresh/start')
    assert r1.status_code == 200 and time.monotonic() - t0 < 1, r1.text
    s1 = r1.json()
    assert s1['state'] == 'running' and s1['running'] and s1['job_id'], s1

    # apăsări repetate: aceeași stare, același job, o singură rulare
    for _ in range(3):
        s = client.post('/api/refresh/start').json()
        assert s['state'] == 'running' and s['job_id'] == s1['job_id'], s
    st = client.get('/api/refresh/status').json()
    assert st['running'] and st['state'] == 'running', st

    # istoric + health + bilet responsive în timpul refresh-ului
    t0 = time.monotonic()
    h = client.get('/api/history/results',
                   params={'day': yesterday.isoformat(), 'saved_only': True})
    assert h.status_code == 200 and h.json()['summary']['won'] == 1
    assert client.get('/api/health').json()['version'] == '6.10.4'
    assert client.get('/api/tickets').status_code == 200
    assert time.monotonic() - t0 < 3

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        st = client.get('/api/refresh/status').json()
        if not st['running']:
            break
        time.sleep(0.2)
    assert st['state'] == 'done' and st['result']['ok'], st
    assert calls['n'] == 1, calls
    print('PASS Actualizează: start imediat, fără dublare, stare done')

    # protecție publică: a doua pornire imediat = cached cu motiv, nu eroare
    s = client.post('/api/refresh/start').json()
    assert s['state'] == 'cached' and s['retry_after'] > 0 and s['message'], s
    print('PASS Actualizează: protecție API cu mesaj clar (cached)')

    # eroare de refresh: stare error cu motiv, datele salvate rămân
    async def failing_refresh():
        raise RuntimeError('boom')

    app.refresh = failing_refresh
    with app.db() as con:
        con.execute('DELETE FROM public_refresh_limit')
    s = client.post('/api/refresh/start').json()
    assert s['state'] == 'running', s
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        st = client.get('/api/refresh/status').json()
        if not st['running']:
            break
        time.sleep(0.2)
    assert st['state'] == 'error' and st['error'], st
    h = client.get('/api/history/results',
                   params={'day': yesterday.isoformat(), 'saved_only': True})
    assert h.json()['summary']['won'] == 1
    print('PASS Actualizează: eroare raportată, istoricul păstrat')

    home = client.get('/').text
    assert '6.10.4' in home and 'resumeRefreshIfRunning' in home
    assert 'apiRetry' in home and 'pollRefresh' in home
print('TOATE TESTELE 6.9.0 AU TRECUT')
