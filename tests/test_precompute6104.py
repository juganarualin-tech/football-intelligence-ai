"""Teste mock 6.10.4: payload-uri precalculate, citiri instant, sigle.

Fără rețea/chei: citirile servesc payload-ul salvat în DB chiar cu
producătorul extern căzut/lent; istoricul ieri/azi vine din payload;
siglele Barcelona/Racing se rezolvă din răspunsuri plauzibile
TheSportsDB; data veche nu mai blochează datele salvate în frontend.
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
import free_sources as fs

assert app.APP_VERSION == '6.10.4'
app.init_db()
app.TAB_WAIT_SECONDS = 0.3
today = app.day_bounds()[0]
yesterday = today - timedelta(days=1)
kickoff = (datetime.combine(today, datetime.min.time(), tzinfo=app.LOCAL_TZ)
           + timedelta(hours=20))
stamp = (kickoff - timedelta(hours=5)).astimezone(timezone.utc).isoformat()


def saved_match(mid, when, home, away, hg=None, ag=None, status='FINISHED'):
    return {'id': mid, 'utcDate': when.astimezone(timezone.utc).isoformat(),
            'status': status,
            'competition': {'id': 2014, 'code': 'PD',
                            'name': 'Primera División', 'type': 'LEAGUE'},
            'homeTeam': {'id': 1, 'name': home},
            'awayTeam': {'id': 2, 'name': away},
            'score': {'fullTime': {'home': hg, 'away': ag}}}


app.remember_matches([
    saved_match(101, kickoff - timedelta(days=7), 'FC Barcelona',
                'Real Betis Balompié', 3, 1),
    saved_match(102, kickoff - timedelta(days=14), 'Málaga CF',
                'FC Barcelona', 0, 2),
    saved_match(103, kickoff - timedelta(days=21),
                'Real Racing Club de Santander', 'Málaga CF', 0, 1),
    saved_match(9001, kickoff, 'Málaga CF', 'FC Barcelona',
                status='TIMED'),
    saved_match(9002, kickoff - timedelta(days=1), 'Elche CF',
                'Sevilla FC', 0, 0),
])
# Meciul de ieri trebuie să fie în ziua de ieri local.
with app.db() as con:
    con.execute("UPDATE saved_matches SET local_date=? WHERE match_id=9002",
                (yesterday.isoformat(),))
    con.execute(
        "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
        "competition,market,selection,probability,confidence,rationale,"
        "source_updated,created_at,model_version,status,actual_result) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (9001, kickoff.astimezone(timezone.utc).isoformat(), 'Málaga CF',
         'FC Barcelona', 'Primera División', 'Away goals', 'Away Over 0.5',
         0.9867, 'HIGH', 'test', stamp, stamp, app.MODEL_VERSION,
         'PENDING', None))
    yk = (kickoff - timedelta(days=1)).astimezone(timezone.utc).isoformat()
    con.execute(
        "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
        "competition,market,selection,probability,confidence,rationale,"
        "source_updated,created_at,model_version,status,actual_result) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (9002, yk, 'Elche CF', 'Sevilla FC', 'Primera División',
         'Away goals', 'Away Over 0.5', 0.85, 'HIGH', 'test',
         (kickoff - timedelta(days=1, hours=5)).astimezone(
             timezone.utc).isoformat(),
         (kickoff - timedelta(days=1, hours=5)).astimezone(
             timezone.utc).isoformat(),
         app.MODEL_VERSION, 'LOST', '0-0'))

from fastapi.testclient import TestClient

# --- precalculare completă în fundal (producători externi căzuți)
async def boom_ctx(view='form'):
    raise RuntimeError('sursă externă căzută (mock)')


async def boom_analysis(mid):
    raise RuntimeError('furnizor căzut (mock)')


orig_ctx, orig_an = app._daily_context_producer, app._advanced_analysis_producer
app._daily_context_producer = boom_ctx
app._advanced_analysis_producer = boom_analysis
try:
    t0 = time.monotonic()
    asyncio.run(app.precompute_tabs())
    print(f'PASS precompute_tabs cu surse căzute ({time.monotonic()-t0:.2f}s)')
finally:
    app._daily_context_producer = orig_ctx
    app._advanced_analysis_producer = orig_an

# Payload-urile există în DB, nu doar în memorie.
app._precomp_mem.clear()
for key in (f'context:{today.isoformat()}:form',
            f'context:{today.isoformat()}:h2h',
            f'context:{today.isoformat()}:stats',
            f'history:{yesterday.isoformat()}',
            f'history:{today.isoformat()}',
            f'euro:{today.isoformat()}',
            f'matches:{today.isoformat()}',
            f'analysis:{today.isoformat()}:9001',
            'badges:today'):
    entry = app._payload_read_sync(key)
    assert entry and isinstance(entry[1], dict), key
print('PASS payload-uri precalculate salvate în DB')

with TestClient(app.app) as client:
    # Citiri instant din payload, producător extern lent/căzut.
    async def slow_ctx(view='form'):
        await asyncio.sleep(30)
        return {}

    app._daily_context_producer = slow_ctx
    app._advanced_analysis_producer = boom_analysis
    try:
        for view in ('form', 'h2h', 'stats'):
            t0 = time.monotonic()
            d = client.get(f'/api/context/today?view={view}').json()
            dt = time.monotonic() - t0
            assert dt < 1.5, (view, dt)
            assert d['matches'][0]['teams'][1]['summary']['n'] >= 2, (view, d)
            assert 'profiles' in d, (view, list(d))
        t0 = time.monotonic()
        d = client.get('/api/analysis/9001').json()
        assert time.monotonic() - t0 < 1.5
        assert d['saved_predictions'][0]['probability'] == 0.9867, d
        print('PASS citiri context/analiză instant din payload precalculat')
    finally:
        app._daily_context_producer = orig_ctx
        app._advanced_analysis_producer = orig_an

    # Istoric ieri/azi din payload.
    for day, won, lost, pending in ((yesterday, 0, 1, 0), (today, 0, 0, 1)):
        t0 = time.monotonic()
        d = client.get(f'/api/history/results?day={day.isoformat()}').json()
        assert time.monotonic() - t0 < 1.5
        assert d['day'] == day.isoformat(), d
        assert d['summary']['won'] == won, d['summary']
        assert d['summary']['lost'] == lost, d['summary']
        assert d['summary']['pending'] == pending, d['summary']
    print('PASS istoric ieri/azi din payload precalculat')

    # Euro + program din payload, fără mesaje de timeout ca stare finală.
    d = client.get('/api/euro/predictions').json()
    assert d['day'] == today.isoformat() and 'predictions' in d, d
    d = client.get('/api/matches').json()
    assert d['local_date'] == today.isoformat() and d['matches'], d
    assert 'profiles' in d, list(d)
    print('PASS euro/program din payload precalculat, cu sigle atașate')

    # Sigle: citire instant, inițiale colorate când lipsește sigla.
    t0 = time.monotonic()
    d = client.get('/api/badges?teams=FC Barcelona,'
                   'Real Racing Club de Santander,Echipa Necunoscuta').json()
    assert time.monotonic() - t0 < 2.5
    for name in ('FC Barcelona', 'Real Racing Club de Santander',
                 'Echipa Necunoscuta'):
        prof = d['profiles'][name]
        assert prof.get('badge') or prof.get('initials'), (name, prof)
    assert d['profiles']['Echipa Necunoscuta']['initials'] == 'EN'
    print('PASS sigle instant + inițiale colorate, fără spațiu gol')

    home = client.get('/').text
    assert '6.10.4' in home and 'AI 6.10.4' in home
    assert 'Data serverului nu corespunde' not in home
    assert 'Date salvate din' in home
    assert 'badge-initials' in home and 'teamInitials' in home
    assert 'se reîncearcă automat' in home
    sw = client.get('/sw.js').text
    assert 'football-offline-v6104' in sw
    print('PASS frontend 6.10.4: dată veche randată, inițiale, retry')

# --- sigle Barcelona/Racing din răspunsuri plauzibile TheSportsDB
RESPONSES = {
    'Barcelona': {'teams': [
        {'strTeam': 'Barcelona SC', 'strSport': 'Soccer',
         'strBadge': 'https://www.thesportsdb.com/images/media/team/'
                     'badge/wrong.png'},
        {'strTeam': 'Barcelona', 'strTeamAlternate': 'FC Barcelona, Barca',
         'strSport': 'Soccer',
         'strBadge': 'https://r2.thesportsdb.com/images/media/team/'
                     'badge/barca.png',
         'strColour1': 'A50044', 'strColour2': '004D98'}]},
    'Racing Santander': {'teams': [
        {'strTeam': 'Racing Santander',
         'strTeamAlternate': 'Real Racing Club de Santander',
         'strSport': 'Soccer',
         'strBadge': 'http://www.thesportsdb.com/images/media/team/'
                     'badge/racing.png',
         'strColour1': '009444'}]},
}
calls = []


async def fake_http_json(url, params=None, headers=None):
    calls.append(params['t'])
    return RESPONSES.get(params['t'], {'teams': None})


orig_http = fs._http_json
fs._http_json = fake_http_json
try:
    prof = asyncio.run(fs.team_profile(app, 'FC Barcelona'))
    assert prof and prof['badge'].endswith('/barca.png'), prof
    assert calls[0] == 'Barcelona', calls  # numele canonic întâi
    prof = asyncio.run(fs.team_profile(
        app, 'Real Racing Club de Santander'))
    assert prof and prof['badge'].startswith('https://'), prof
    assert prof['badge'].endswith('/racing.png'), prof
    print('PASS sigle Barcelona/Racing rezolvate (canonic întâi, https)')
finally:
    fs._http_json = orig_http

print('TOATE TESTELE 6.10.4 AU TRECUT')
