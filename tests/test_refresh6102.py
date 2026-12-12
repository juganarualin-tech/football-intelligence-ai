"""Teste mock 6.11.1: refresh rapid la repetare + taburi în timpul lui.

Fără rețea, fără chei reale: meciurile deja publicate/analizate azi nu
se recalculează, taburile răspund din date salvate chiar în timpul
refresh-ului, fallback Clasament din meciuri salvate, sigle cu aliasuri
Barcelona/Betis/Racing Santander.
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
import ticket_odds

assert app.APP_VERSION == '6.11.5'
assert app.REFRESH_DEADLINE_SECONDS <= 180, app.REFRESH_DEADLINE_SECONDS
app.init_db()
app.TAB_WAIT_SECONDS = 0.3
today = app.day_bounds()[0]
# 6.11.5: kickoff la finalul zilei (cu ora fixă 20:00 testul cădea seara,
# după startul mock; mâine ar ieși din programul zilei)
kickoff = (datetime.combine(today, datetime.min.time(), tzinfo=app.LOCAL_TZ)
           + timedelta(hours=23, minutes=59))
stamp = (kickoff - timedelta(hours=5)).astimezone(timezone.utc).isoformat()
with app.db() as con:
    con.execute(
        "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
        "competition,market,selection,probability,confidence,rationale,"
        "source_updated,created_at,model_version,status,actual_result) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (9001, kickoff.astimezone(timezone.utc).isoformat(), 'FC Barcelona',
         'Chelsea FC', 'Liga Test', 'Over/Under', 'Over 1.5', 0.9,
         'HIGH', 'test', stamp, stamp, app.MODEL_VERSION, 'PENDING', None))
    con.execute(
        "INSERT INTO daily_tickets(local_date,created_at,selections) "
        "VALUES(?,?,?)",
        (today.isoformat(), stamp, json.dumps([{
            'id': 1, 'match_id': 9001, 'home_team': 'FC Barcelona',
            'away_team': 'Chelsea FC',
            'kickoff': kickoff.astimezone(timezone.utc).isoformat(),
            'market': 'Over/Under', 'selection': 'Over 1.5',
            'probability': 0.9}])))
    con.execute(
        "INSERT INTO euro_predictions(match_id,local_date,kickoff,created_at,"
        "payload) VALUES(?,?,?,?,?)",
        ('m-euro-1', today.isoformat(),
         kickoff.astimezone(timezone.utc).isoformat(), stamp,
         json.dumps({'match_id': 'm-euro-1', 'probability': 0.9})))

from fastapi.testclient import TestClient


def fixture(mid, code, ctype='LEAGUE'):
    return {'id': mid, 'utcDate': kickoff.astimezone(timezone.utc).isoformat(),
            'status': 'TIMED',
            'competition': {'id': mid, 'code': code, 'name': 'Liga ' + code,
                            'type': ctype},
            'homeTeam': {'id': mid + 100, 'name': 'Echipa H' + str(mid)},
            'awayTeam': {'id': mid + 200, 'name': 'Echipa A' + str(mid)},
            'score': {'fullTime': {'home': None, 'away': None}}}


# 9001 deja publicat, 9002 cupă (exclusă+marcată analizată),
# 9003 ligă nouă fără istoric la prima încercare.
SCHEDULE = {'matches': [fixture(9001, 'L1'), fixture(9002, 'CUP', 'CUP'),
                        fixture(9003, 'L2')],
            'context_matches': [], 'sources': ['mock'], 'notices': [],
            'source_counts': {}}
calls = {'history': 0, 'team_history': 0, 'euro': 0, 'collect': 0}


async def fake_schedule(*a, **k):
    return SCHEDULE


async def fake_history(code, day):
    calls['history'] += 1
    return []


async def failing_team_history(*a, **k):
    calls['team_history'] += 1
    raise RuntimeError('istoric indisponibil (mock)')


async def empty_team_history(*a, **k):
    calls['team_history'] += 1
    return []


async def fake_euro_generate(*a, **k):
    calls['euro'] += 1
    return {'new': 0, 'insufficient': 0, 'notices': [], 'already_saved': 1}


async def fake_collect(_app):
    calls['collect'] += 1


app.FD_TOKEN = 'mock-token'
app.combined_schedule = fake_schedule
app.competition_history = fake_history
app.team_history = failing_team_history
app.euro_model.generate = fake_euro_generate
ticket_odds.collect = fake_collect
app.publish_daily_ticket = lambda *a, **k: None

# --- refresh 1: sare publicat + cupă marcată; euro deja generat azi
t0 = time.monotonic()
r1 = asyncio.run(app.refresh())
d1 = time.monotonic() - t0
assert r1['ok'] and d1 < 5, (d1, r1)
assert r1['already_published_matches'] == 1, r1
assert calls['euro'] == 0, calls          # euro+bilet deja făcute azi
assert calls['history'] == 1, calls       # doar liga nouă 9003
print(f'PASS refresh 1 rapid ({d1:.2f}s), publicat sărit, euro sărit')

# --- refresh 2 (repetare): cupa e deja analizată, doar 9003 se reîncearcă
app.team_history = empty_team_history
t0 = time.monotonic()
r2 = asyncio.run(app.refresh())
d2 = time.monotonic() - t0
assert r2['already_attempted_matches'] == 1, r2
assert calls['history'] == 2, calls
print(f'PASS refresh 2 repetat ({d2:.2f}s), analizat sărit')

# --- refresh 3: totul publicat/analizat -> verificare ușoară, instantă
t0 = time.monotonic()
r3 = asyncio.run(app.refresh())
d3 = time.monotonic() - t0
assert r3['light_repeat'] is True, r3
assert calls['history'] == 2, calls       # zero recalculare
assert d3 < 2, d3
print(f'PASS refresh 3 ușor/instant ({d3:.2f}s), fără recalculare')

# --- taburi în timpul refresh-ului: răspuns imediat din date salvate
async def tabs_during_refresh():
    await app.refresh_lock.acquire()
    try:
        async def slow_producer():
            await asyncio.sleep(5)
            return {'matches': [{'home_team': 'Nou'}], 'updated_at': stamp}
        t0 = time.monotonic()
        data = await app.tab_response(
            'context', {'day': today.isoformat(), 'view': 'form'}, 300,
            slow_producer,
            lambda: {'matches': [{'home_team': 'Salvat'}],
                     'updated_at': stamp})
        dt = time.monotonic() - t0
        assert dt < 0.5, dt
        assert data['matches'][0]['home_team'] == 'Salvat', data
        assert data['refreshing'] is True, data
        # siglele (light) nu așteaptă refresh-ul greu
        async def badge_producer():
            return {'profiles': {'FC Barcelona': {'badge': 'x'}}}
        t0 = time.monotonic()
        data = await app.tab_response(
            'badges', {'teams': 'FC Barcelona'}, 3600, badge_producer,
            {'profiles': {}}, heavy=False)
        assert time.monotonic() - t0 < 0.5
        assert data['profiles']['FC Barcelona']['badge'] == 'x', data
        return dt
    finally:
        app.refresh_lock.release()
        for job in list(app._tab_jobs.values()):
            job.cancel()


dt = asyncio.run(tabs_during_refresh())
print(f'PASS tab în timpul refresh-ului din date salvate ({dt:.2f}s)')

# --- Clasament: producător căzut -> meciurile salvate, nu placeholder gol
async def boom(*a, **k):
    raise RuntimeError('sursă căzută (mock)')


with TestClient(app.app) as client:
    app._tab_mem.clear()
    orig = app._daily_standings_producer
    app._daily_standings_producer = boom
    try:
        d = client.get('/api/standings/today').json()
    finally:
        app._daily_standings_producer = orig
    assert d['match_count'] >= 1 and d['competitions'], d
    assert d['competitions'][0]['matches'][0]['home_team'] == 'FC Barcelona', d
    print('PASS Clasament fallback din meciuri salvate')

    home = client.get('/').text
    assert '6.11.5' in home
    for snippet in ('badgeSpan(g.team)', 'badgeSpan(m.home_team)',
                    'badgeSpan(p.home_team)'):
        assert snippet in home, snippet
    sw = client.get('/sw.js').text
    assert 'football-offline-v6115' in sw
    print('PASS frontend 6.11.5 + sigle în taburi + service worker nou')

# --- sigle alias: căutarea canonică găsește Barcelona/Betis/Racing
SEARCHED = []
PROFILES = {
    'Barcelona': 'FC Barcelona', 'Real Betis': 'Real Betis Balompié',
    'Racing Santander': 'Real Racing Club de Santander'}


async def fake_http_json(url, params=None, headers=None):
    name = (params or {}).get('t')
    SEARCHED.append(name)
    if name in PROFILES:
        return {'teams': [{'strTeam': name, 'strSport': 'Soccer',
                           'strBadge': 'https://www.thesportsdb.com/'
                                       'images/media/team/badge/x.png',
                           'strColour1': 'A50044', 'strColour2': '004D98'}]}
    return {'teams': None}


fs._http_json = fake_http_json
for wanted in ('FC Barcelona', 'Real Betis Balompié',
               'Real Racing Club de Santander'):
    profile = asyncio.run(fs.team_profile(app, wanted))
    assert profile and profile['badge'], (wanted, profile, SEARCHED)
print('PASS sigle alias Barcelona/Betis/Racing Santander:', SEARCHED)
print('TOATE TESTELE 6.11.5 AU TRECUT')
