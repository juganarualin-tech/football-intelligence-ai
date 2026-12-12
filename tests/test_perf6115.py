"""Teste 6.11.5: bilet/pronosticuri instant din payload salvat.

Live 6.11.4: health ok, istoric 39/36/1, dar biletul/pronosticurile
nu se încărcau (502/timeout). Cauze: cache-miss la fiecare deploy
(cheia conținea versiunea), producători + fallback grei pe calea
citirii, muncă sincronă DB pe bucla de evenimente, construcții
paralele + analiză pentru 80 de meciuri la pornire.
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
for var in ('FOOTBALL_DATA_TOKEN', 'API_FOOTBALL_KEY', 'PITCHAPI_KEY',
            'ODDS_API_KEY', 'HIGHLIGHTLY_API_KEY'):
    os.environ.pop(var, None)
import app

assert app.APP_VERSION == '6.11.5'
root = os.path.join(os.path.dirname(__file__), '..')
html = open(os.path.join(root, 'static/index.html'), encoding='utf-8').read()
sw = open(os.path.join(root, 'static/sw.js'), encoding='utf-8').read()
assert 'AI 6.11.5' in html and 'football-offline-v6115' in sw
assert "'today' in d" in html  # payloadEmpty recunoaște biletul gol

app.init_db()
today = app.day_bounds()[0]
kickoff = (datetime.combine(today, datetime.min.time(), tzinfo=app.LOCAL_TZ)
           + timedelta(hours=20))
stamp = (kickoff - timedelta(hours=5)).astimezone(timezone.utc).isoformat()
with app.db() as con:
    con.execute(
        "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
        "competition,market,selection,probability,confidence,rationale,"
        "source_updated,created_at,model_version,status,actual_result) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (9001, kickoff.astimezone(timezone.utc).isoformat(), 'Gazde FC',
         'Oaspeți FC', 'Liga Test', 'Home goals', 'Home Over 0.5', 0.91,
         'HIGH', 'test', stamp, stamp, app.MODEL_VERSION, 'PENDING', None))
    con.execute(
        "INSERT INTO daily_tickets(local_date,created_at,selections) "
        "VALUES(?,?,?)",
        (today.isoformat(), stamp, json.dumps([{
            'id': 1, 'match_id': 9001, 'home_team': 'Gazde FC',
            'away_team': 'Oaspeți FC',
            'kickoff': kickoff.astimezone(timezone.utc).isoformat(),
            'competition': 'Liga Test', 'market': 'Home goals',
            'selection': 'Home Over 0.5', 'probability': 0.91}])))

# Cheia tabului nu mai conține versiunea: cache-ul supraviețuiește deploy-ului.
assert '6.11' not in app._tab_key('tickets', {'day': today.isoformat()})

# Payload vechi (versiune anterioară) se servește instant, cu rebuild.
old = {'local_date': today.isoformat(), 'today': {'local_date': today.isoformat(),
       'selections': [{'home_team': 'Gazde FC'}], 'status': 'PENDING'},
       'history': [], 'total': 0, 'offset': 0, 'limit': 30,
       'summary': {'WON': 0, 'LOST': 0, 'PENDING': 1},
       '_payload_version': '6.11.4'}
app._precomp_mem[f'tickets:{today.isoformat()}:0:30'] = (
    datetime.now(timezone.utc) - timedelta(hours=2), old)


async def boom(*a, **k):
    raise RuntimeError('producător căzut (mock)')


from fastapi.testclient import TestClient

with TestClient(app.app) as client:
    # Bilet vechi servit instant chiar dacă producătorul e căzut.
    orig = app._daily_tickets_producer
    app._daily_tickets_producer = boom
    try:
        t0 = time.monotonic()
        d = client.get('/api/tickets').json()
        dt = time.monotonic() - t0
    finally:
        app._daily_tickets_producer = orig
    assert d['today'] and d['today']['selections'], d
    assert dt < 2, dt
    print(f'PASS bilet vechi servit instant ({dt:.2f}s), producător căzut')

    # Fără payload: constructorul cade pe datele salvate, nu schelet gol.
    app._precomp_mem.pop(f'tickets:{today.isoformat()}:0:30', None)
    with app.db() as con:
        con.execute("DELETE FROM tab_payloads WHERE payload_key LIKE 'tickets:%'")
    app._daily_tickets_producer = boom
    try:
        deadline = time.monotonic() + 15
        while True:
            d = client.get('/api/tickets').json()
            if d.get('today'):
                break
            assert time.monotonic() < deadline, d
            time.sleep(0.3)
    finally:
        app._daily_tickets_producer = orig
    assert len(d['today']['selections']) == 1, d
    assert d['summary']['PENDING'] == 1, d
    print('PASS bilet din date salvate când producătorul cade')

    # Pronosticuri: același comportament.
    app._precomp_mem.pop(f'predictions:{today.isoformat()}:TODAY', None)
    with app.db() as con:
        con.execute(
            "DELETE FROM tab_payloads WHERE payload_key LIKE 'predictions:%'")
    orig_p = app._predictions_producer
    app._predictions_producer = boom
    try:
        deadline = time.monotonic() + 15
        while True:
            d = client.get('/api/predictions?status=TODAY').json()
            if d.get('predictions'):
                break
            assert time.monotonic() < deadline, d
            time.sleep(0.3)
    finally:
        app._predictions_producer = orig_p
    assert d['predictions'][0]['home_team'] == 'Gazde FC', d
    # Factorii există în Detalii (context atașat, nu lipsă totală).
    assert 'factor_context' in d['predictions'][0], d['predictions'][0]
    print('PASS pronosticuri din date salvate + factori atașați')

    # Health ușor: versiuni payload fără parsare completă.
    h = client.get('/api/health').json()
    assert h['version'] == '6.11.5' and h['saved_tickets'] == 1, h
    assert 'payload_versions' in h['diagnostics'], h
    print('PASS health 6.11.5 + istoric păstrat')

    # Actualizează: status instant, fără DB pe bucla de evenimente.
    t0 = time.monotonic()
    s = client.get('/api/refresh/status').json()
    assert time.monotonic() - t0 < 2 and 'state' in s, s
    print('PASS status Actualizează instant')

print('TOATE TESTELE 6.11.5 AU TRECUT')
