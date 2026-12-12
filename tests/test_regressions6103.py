"""Teste mock 6.11.1: prima actualizare, context salvat, analiză, sigle.

Fără rețea/chei: estimările opționale se amână (nu eșec) când
pronosticurile+biletul există; Formă/H2H/Statistici și Analiză avansată
servesc date salvate; siglele Barcelona/Racing se reîncearcă.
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

assert app.APP_VERSION == '6.11.3'
app.init_db()
app.TAB_WAIT_SECONDS = 0.3
today = app.day_bounds()[0]
# 6.11.3: kickoff la finalul zilei (cu ora fixă 20:00 testul cădea seara,
# după startul mock; mâine ar ieși din programul zilei)
kickoff = (datetime.combine(today, datetime.min.time(), tzinfo=app.LOCAL_TZ)
           + timedelta(hours=23, minutes=59))
stamp = (kickoff - timedelta(hours=5)).astimezone(timezone.utc).isoformat()


def saved_match(mid, days_ago, home, away, hg, ag, comp='Primera División'):
    when = kickoff - timedelta(days=days_ago)
    return {'id': mid, 'utcDate': when.astimezone(timezone.utc).isoformat(),
            'status': 'FINISHED',
            'competition': {'id': 2014, 'code': 'PD', 'name': comp,
                            'type': 'LEAGUE'},
            'homeTeam': {'id': 1, 'name': home},
            'awayTeam': {'id': 2, 'name': away},
            'score': {'fullTime': {'home': hg, 'away': ag}}}


# Rezultate salvate: formă + H2H Málaga–Barcelona.
app.remember_matches([
    saved_match(101, 7, 'FC Barcelona', 'Real Betis Balompié', 3, 1),
    saved_match(102, 14, 'Málaga CF', 'FC Barcelona', 0, 2),
    saved_match(103, 21, 'Málaga CF', 'Sevilla FC', 1, 1),
    saved_match(104, 28, 'Real Racing Club de Santander', 'Málaga CF', 0, 1),
    {'id': 9001, 'utcDate': kickoff.astimezone(timezone.utc).isoformat(),
     'status': 'TIMED',
     'competition': {'id': 2014, 'code': 'PD', 'name': 'Primera División',
                     'type': 'LEAGUE'},
     'homeTeam': {'id': 10, 'name': 'Málaga CF'},
     'awayTeam': {'id': 11, 'name': 'FC Barcelona'},
     'score': {'fullTime': {'home': None, 'away': None}}},
])
with app.db() as con:
    con.execute(
        "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
        "competition,market,selection,probability,confidence,rationale,"
        "source_updated,created_at,model_version,status,actual_result) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (9001, kickoff.astimezone(timezone.utc).isoformat(), 'Málaga CF',
         'FC Barcelona', 'Primera División', 'Away goals', 'Away Over 0.5',
         0.9867, 'HIGH', 'test', stamp, stamp, app.MODEL_VERSION,
         'PENDING', None))
    con.execute(
        "INSERT INTO daily_tickets(local_date,created_at,selections) "
        "VALUES(?,?,?)",
        (today.isoformat(), stamp, json.dumps([{
            'id': 1, 'match_id': 9001, 'home_team': 'Málaga CF',
            'away_team': 'FC Barcelona',
            'kickoff': kickoff.astimezone(timezone.utc).isoformat(),
            'market': 'Away goals', 'selection': 'Away Over 0.5',
            'probability': 0.9867}])))
    con.execute(
        "INSERT INTO match_analysis(match_id,updated_at,payload) VALUES(?,?,?)",
        (9001, stamp, json.dumps({'teams': [
            {'name': 'Málaga CF', 'elo': 1450, 'n': 20, 'form': 'EÎVEE',
             'windows': {'5': {'n': 5, 'wins': 1, 'draws': 3, 'losses': 1,
                               'gf': 0.8, 'ga': 1.2},
                         '10': {'n': 10, 'wins': 3, 'draws': 4, 'losses': 3,
                                'gf': 1.0, 'ga': 1.1},
                         '20': {'n': 20, 'wins': 6, 'draws': 7, 'losses': 7,
                                'gf': 1.1, 'ga': 1.2}},
             'home': {'n': 10, 'gf': 1.2, 'ga': 1.0},
             'away': {'n': 10, 'gf': 0.9, 'ga': 1.3},
             'all': {'n': 20, 'gf': 1.1, 'ga': 1.2},
             'rest_days': 5.8, 'games_7d': 1, 'games_14d': 2},
            {'name': 'FC Barcelona', 'elo': 1700, 'n': 20, 'form': 'VVVEV',
             'windows': {'5': {'n': 5, 'wins': 4, 'draws': 1, 'losses': 0,
                               'gf': 2.6, 'ga': 0.6},
                         '10': {'n': 10, 'wins': 8, 'draws': 2, 'losses': 0,
                                'gf': 2.4, 'ga': 0.7},
                         '20': {'n': 20, 'wins': 16, 'draws': 3, 'losses': 1,
                                'gf': 2.5, 'ga': 0.8}},
             'home': {'n': 10, 'gf': 2.8, 'ga': 0.5},
             'away': {'n': 10, 'gf': 2.2, 'ga': 0.9},
             'all': {'n': 20, 'gf': 2.5, 'ga': 0.8},
             'rest_days': 5.0, 'games_7d': 1, 'games_14d': 3}],
            'sample': 200, 'mixed': False, 'national': False,
            'as_of': stamp, 'h2h_count': 3, 'note': 'ELO local test'})))
# ClubElo + siglă Barcelona doar în cache (fallback fără rețea).
app.cache_write(app.cache_key('clubelo-v1', {'day': today.isoformat()}),
                {'date': today.isoformat(), 'source': 'ClubElo',
                 'ratings': {'barcelona': {'team': 'Barcelona',
                                           'elo': 1900},
                             'malaga': {'team': 'Malaga', 'elo': 1500}}},
                86400)
app.cache_write(app.cache_key('thesportsdb-profile-v4',
                              {'team': 'barcelona'}),
                {'profile': {'badge': 'https://www.thesportsdb.com/'
                                      'images/media/team/badge/b.png',
                             'colour1': '#A50044', 'colour2': '#004D98'}},
                86400)

from fastapi.testclient import TestClient

# --- context salvat: formă/H2H/statistici cu date reale, instant
for view in ('form', 'h2h', 'stats'):
    t0 = time.monotonic()
    data = app._saved_context_sync(view)
    dt = time.monotonic() - t0
    assert dt < 2, (view, dt)
    assert data['matches'], (view, data)
    m = data['matches'][0]
    assert m['home_team'] == 'Málaga CF', m
    teams = m['teams']
    assert teams[1]['summary']['n'] >= 2, (view, teams)   # Barcelona
    assert teams[1]['games'], (view, teams)
    if view == 'h2h':
        assert m['h2h'] and m['h2h'][0]['home_goals'] == 0, m
        assert m['h2h_summary']['n'] >= 1, m
    if view == 'stats':
        assert 'live' in m and teams[0]['summary']['avg_gf'] is not None, m
    print(f'PASS context salvat {view} ({dt:.2f}s) cu date reale')

# titles-only nu e valid când există date salvate
titles = {'matches': [{'home_team': 'Málaga CF', 'away_team': 'FC Barcelona',
                       'teams': [], 'error': 'Serverul nu a răspuns la timp'}],
          'updated_at': stamp}
assert app._context_has_data(titles) is False
print('PASS titles-only respins la validare context')

# --- analiză avansată salvată: probabilități + formă + ClubElo + siglă
with TestClient(app.app) as client:
    app._tab_mem.clear()

    async def boom(mid):
        raise RuntimeError('furnizor căzut (mock)')

    orig = app._advanced_analysis_producer
    app._advanced_analysis_producer = boom
    try:
        d = client.get('/api/analysis/9001').json()
    finally:
        app._advanced_analysis_producer = orig
    assert d['saved_predictions'][0]['probability'] == 0.9867, d
    assert d['saved_predictions'][0]['status'] == 'PENDING', d
    assert d['analysis']['teams'][1]['elo'] == 1700, d
    assert d['clubelo']['away']['elo'] == 1900, d
    assert d['badges']['FC Barcelona'], d
    assert any((t['summary'] or {}).get('n') for t in d['saved_form']), d
    print('PASS analiză avansată din date salvate (nu goală)')

    # context endpoint cu producător căzut -> date salvate
    app._tab_mem.clear()
    orig_ctx = app._daily_context_producer

    async def boom_ctx(view='form'):
        raise RuntimeError('sursă căzută (mock)')

    app._daily_context_producer = boom_ctx
    try:
        for view in ('form', 'h2h', 'stats'):
            d = client.get(f'/api/context/today?view={view}').json()
            assert d['matches'][0]['teams'][1]['summary']['n'] >= 2, (view, d)
    finally:
        app._daily_context_producer = orig_ctx
    print('PASS /api/context/today fallback salvat pentru toate vederile')

    home = client.get('/').text
    assert '6.11.3' in home and 'AI 6.11.3' in home
    assert 'AI 6.10.1' not in home and 'AI 6.10.2' not in home
    for snippet in ('badgeSpan(r.team)', 'badgeSpan(t.team)',
                    'badgeSpan(m.homeTeam?.name)', 'În așteptare',
                    'se reîncearcă automat', 'Probabilități salvate',
                    'Formă și medii · ultimele 5 meciuri'):
        assert snippet in home, snippet
    assert 'Server indisponibil' not in home
    sw = client.get('/sw.js').text
    assert 'football-offline-v6113' in sw
    print('PASS frontend 6.11.3: versiune, sigle, reîncercări, etichete')

# --- prima apăsare: estimări lente + esențial existent -> amânare, nu eșec
def fixture(mid, code):
    return {'id': mid, 'utcDate': kickoff.astimezone(timezone.utc).isoformat(),
            'status': 'TIMED',
            'competition': {'id': mid, 'code': code, 'name': 'Liga ' + code,
                            'type': 'LEAGUE'},
            'homeTeam': {'id': mid + 100, 'name': 'Echipa H' + str(mid)},
            'awayTeam': {'id': mid + 200, 'name': 'Echipa A' + str(mid)},
            'score': {'fullTime': {'home': None, 'away': None}}}


SCHEDULE = {'matches': [fixture(9001, 'PD')] +
            [fixture(9100 + i, 'L' + str(i)) for i in range(20)],
            'context_matches': [], 'sources': ['mock'], 'notices': [],
            'source_counts': {}}
history_calls = []


async def fake_schedule(*a, **k):
    return SCHEDULE


async def slow_history(code, day):
    history_calls.append(code)
    await asyncio.sleep(30)   # sursă foarte lentă (mock)
    return []


async def fake_collect(_app):
    return None


app.FD_TOKEN = 'mock-token'
app.combined_schedule = fake_schedule
app.competition_history = slow_history
ticket_odds.collect = fake_collect
app.publish_daily_ticket = lambda *a, **k: None
old_deadline = app.REFRESH_DEADLINE_SECONDS
old_budget = app.REFRESH_ESSENTIAL_BUDGET_SECONDS
app.REFRESH_DEADLINE_SECONDS = 30.0
app.REFRESH_ESSENTIAL_BUDGET_SECONDS = 15.0
try:
    t0 = time.monotonic()
    r = asyncio.run(app.refresh())
    dt = time.monotonic() - t0
finally:
    app.REFRESH_DEADLINE_SECONDS = old_deadline
    app.REFRESH_ESSENTIAL_BUDGET_SECONDS = old_budget
assert r['ok'] is True, r
assert dt < 30, dt
assert r.get('deferred_matches') or r.get('partial'), r
assert len(history_calls) <= app.REFRESH_ESSENTIAL_MAX_COMPETITIONS, history_calls
print(f'PASS prima apăsare cu estimări lente: gata cu amânări ({dt:.1f}s), '
      f'competiții încercate={len(history_calls)}')

# deadline depășit + esențial existent -> succes parțial, nu HTTPException
async def hanging_refresh():
    await asyncio.sleep(30)


orig_once = app._refresh_once
app._refresh_once = hanging_refresh
app.REFRESH_DEADLINE_SECONDS = 1.0
try:
    t0 = time.monotonic()
    r = asyncio.run(app.refresh())
    dt = time.monotonic() - t0
finally:
    app._refresh_once = orig_once
    app.REFRESH_DEADLINE_SECONDS = old_deadline
assert r['ok'] is True and r['partial'] is True and dt < 5, (r, dt)
assert 'amânate' in r['deferred_note'], r
print(f'PASS deadline cu esențial existent: succes parțial ({dt:.1f}s)')

# --- sigle: căutare explicită Barcelona/Racing, negativul nu otrăvește
SEARCHED = []


async def fake_http_json(url, params=None, headers=None):
    name = (params or {}).get('t')
    SEARCHED.append(name)
    if name == 'Racing Santander':
        return {'teams': [{'strTeam': 'Racing Santander', 'strSport': 'Soccer',
                           'strBadge': 'https://www.thesportsdb.com/'
                                       'images/media/team/badge/r.png',
                           'strColour1': '009B3A', 'strColour2': 'FFFFFF'}]}
    return {'teams': None}


fs._http_json = fake_http_json
profile = asyncio.run(fs.team_profile(app, 'Real Racing Club de Santander'))
assert profile and profile['badge'], (profile, SEARCHED)
assert 'Racing Santander' in SEARCHED, SEARCHED
# răspuns gol nu se cache-uiește negativ: a doua cerere reîncearcă
SEARCHED.clear()
profile = asyncio.run(fs.team_profile(app, 'Echipă Necunoscută XYZ'))
assert profile is None and SEARCHED, SEARCHED
first = len(SEARCHED)
profile = asyncio.run(fs.team_profile(app, 'Echipă Necunoscută XYZ'))
assert len(SEARCHED) > first, SEARCHED
print('PASS sigle Racing Santander + negativul gol nu otrăvește cache-ul')
print('TOATE TESTELE 6.11.3 AU TRECUT')
