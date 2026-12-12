"""Teste mock 6.10.7: completitudinea datelor, fără rețea/chei.

Crest-uri football-data.org ca sigle reale + inițiale curate; H2H/formă/
statistici din rezultate salvate + istoric football-data.co.uk reținut
în cache; ClubElo din cache în analiza servită instant la prima
apăsare; etichete de statut în arhivă; performanță pe perioade din
payload precalculat.
"""
import asyncio, os, sys, tempfile, time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
for var in ('FOOTBALL_DATA_TOKEN', 'API_FOOTBALL_KEY', 'PITCHAPI_KEY',
            'ODDS_API_KEY', 'HIGHLIGHTLY_API_KEY'):
    os.environ.pop(var, None)
import app
import free_sources as fs

assert app.APP_VERSION == '6.10.7'
app.init_db()
app.TAB_WAIT_SECONDS = 0.3
today = app.day_bounds()[0]
kickoff = (datetime.combine(today, datetime.min.time(), tzinfo=app.LOCAL_TZ)
           + timedelta(hours=20))
stamp = (kickoff - timedelta(hours=5)).astimezone(timezone.utc).isoformat()
CREST = 'https://crests.football-data.org/{}.png'


def match(mid, when, home, away, hg=None, ag=None, status='FINISHED',
          crest=True):
    return {'id': mid, 'utcDate': when.astimezone(timezone.utc).isoformat(),
            'status': status,
            'competition': {'id': 2014, 'code': 'PD',
                            'name': 'Primera División', 'type': 'LEAGUE'},
            'homeTeam': {'id': 1, 'name': home,
                         'crest': CREST.format(1) if crest else None},
            'awayTeam': {'id': 2, 'name': away,
                         'crest': CREST.format(2) if crest else None},
            'score': {'fullTime': {'home': hg, 'away': ag}}}


# Programul de azi cu crest-uri + un rezultat salvat recent.
app.remember_matches([
    match(9001, kickoff, 'Málaga CF', 'FC Barcelona', status='TIMED'),
    match(9002, kickoff, 'Real Betis Balompié',
          'Real Racing Club de Santander', status='TIMED'),
    match(101, kickoff - timedelta(days=7), 'FC Barcelona',
          'Real Betis Balompié', 3, 1),
])
with app.db() as con:
    for mid, home, away in ((9001, 'Málaga CF', 'FC Barcelona'),
                            (9002, 'Real Betis Balompié',
                             'Real Racing Club de Santander')):
        con.execute(
            "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
            "competition,market,selection,probability,confidence,rationale,"
            "source_updated,created_at,model_version,status,actual_result) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid, kickoff.astimezone(timezone.utc).isoformat(), home, away,
             'Primera División', 'Away goals', 'Away Over 0.5', 0.9, 'HIGH',
             'test', stamp, stamp, app.MODEL_VERSION, 'PENDING', None))
    # Rând vechi fără statut valid: arhiva trebuie să-l eticheteze.
    con.execute(
        "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
        "competition,market,selection,probability,confidence,rationale,"
        "source_updated,created_at,model_version,status,actual_result) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (8001, (kickoff - timedelta(days=2)).astimezone(
            timezone.utc).isoformat(), 'Elche CF', 'Sevilla FC',
         'Primera División', 'Away goals', 'Away Over 0.5', 0.85, 'HIGH',
         'test', stamp, stamp, app.MODEL_VERSION, '', None))

# Istoric football-data.co.uk reținut în cache (ca după descărcare).
fdco_rows = [
    {'date': (today - timedelta(days=d)).isoformat(), 'home': h,
     'away': a, 'home_goals': hg, 'away_goals': ag,
     'competition': 'La Liga'}
    for d, h, a, hg, ag in [
        (30, 'Barcelona', 'Betis', 2, 0),
        (200, 'Betis', 'Barcelona', 1, 1),
        (400, 'Barcelona', 'Betis', 4, 2),
        (10, 'Malaga', 'Barcelona', 0, 3),
        (17, 'Barcelona', 'Sevilla', 2, 1),
        (24, 'Ath Madrid', 'Barcelona', 1, 2),
        (12, 'Racing Santander', 'Betis', 0, 2),
        (300, 'Betis', 'Racing Santander', 3, 1),
        (500, 'Racing Santander', 'Betis', 1, 1),
        (320, 'Barcelona', 'Malaga', 2, 0),
        (19, 'Betis', 'Getafe', 1, 0),
        (26, 'Vallecano', 'Betis', 2, 2),
        (14, 'Malaga', 'Elche', 1, 1),
        (21, 'Alaves', 'Malaga', 2, 0),
    ]]
app.cache_write(fs.fdco_results_key(app), fdco_rows, 7 * 86400)

# ClubElo în cache (snapshot de ieri).
app.cache_write(
    app.cache_key('clubelo-v1',
                  {'day': (today - timedelta(days=1)).isoformat()}),
    {'date': (today - timedelta(days=1)).isoformat(),
     'ratings': {'barcelona': {'team': 'Barcelona', 'elo': 1950},
                 'malaga': {'team': 'Malaga', 'elo': 1500},
                 'real betis': {'team': 'Betis', 'elo': 1650}},
     'source': 'ClubElo'}, 86400)

from fastapi.testclient import TestClient

# 1. Inițiale curate: maximum 2 litere, fără cifre/sufixe.
assert app.clean_initials('Málaga CF') == 'MA'
assert app.clean_initials('FC Barcelona') == 'BA'
assert app.clean_initials('Real Betis Balompié') == 'RB'
assert app.clean_initials('Real Racing Club de Santander') == 'RR'
assert app.clean_initials('P0 Team') == 'PT' or \
    app.clean_initials('P0 Team') == 'P'[:2]
for dirty in ('S0E', 'C1', 'B1', 'SB2', 'RRD'):
    got = app.clean_initials(dirty + ' United')
    assert len(got) <= 2 and got.isalpha(), (dirty, got)
print('PASS inițiale curate (max 2 litere, fără cifre)')

# 2. Crest-uri din payload, prioritate peste inițiale stocate.
profiles = app._crest_profiles_from_matches(
    [match(1, kickoff, 'Málaga CF', 'FC Barcelona', status='TIMED')])
assert profiles['FC Barcelona']['badge'] == CREST.format(2), profiles
assert profiles['FC Barcelona']['source'] == 'football-data.org'
assert app._crest_url('https://evil.example/x.png') is None
assert app._crest_url('http://crests.football-data.org/1.png') is None
print('PASS crest-uri football-data.org validate')

with TestClient(app.app) as client:
    # Sigle reale din crest, fără TheSportsDB.
    d = client.get('/api/badges?teams=Málaga CF,FC Barcelona,'
                   'Real Betis Balompié').json()
    for name in ('Málaga CF', 'FC Barcelona', 'Real Betis Balompié'):
        assert d['profiles'][name]['badge'], (name, d['profiles'][name])
        assert d['badges'][name].startswith(
            'https://crests.football-data.org/'), d['badges']
    print('PASS /api/badges servește crest-uri reale')

    # 3+4. H2H/formă/statistici din salvate + istoric fdco.
    h2h = client.get('/api/context/today?view=h2h').json()
    by_home = {m['home_team']: m for m in h2h['matches']}
    betis_h2h = by_home['Real Betis Balompié']
    assert len(betis_h2h['h2h']) >= 3, betis_h2h['h2h']
    assert betis_h2h['h2h_summary']['n'] == len(betis_h2h['h2h'])
    assert all(g['date'] and g['home_goals'] is not None
               for g in betis_h2h['h2h'])
    assert 'întâlniri directe reale' in betis_h2h['scope']
    malaga_h2h = by_home['Málaga CF']
    assert len(malaga_h2h['h2h']) >= 1, malaga_h2h
    print('PASS H2H real cu date/scoruri/bilanț din istoric')

    form = client.get('/api/context/today?view=form').json()
    for m in form['matches']:
        for team in m['teams']:
            assert team['games'], (m['home_team'], team)
            assert team['summary']['n'] == len(team['games']), team
            assert team['home']['n'] + team['away']['n'] == \
                team['summary']['n'], team
    print('PASS formă detaliată consistentă cu sinteza + Acasă/Deplasare')

    stats = client.get('/api/context/today?view=stats').json()
    for m in stats['matches']:
        for team in m['teams']:
            s = team['summary']
            assert s['n'] >= 3, (team['team'], s)
            for key in ('over15', 'over25', 'btts', 'clean'):
                assert s[key] is not None, (team['team'], key, s)
    print('PASS statistici Peste/BTTS/clean sheet calculate, cu eșantion')

    # 5. Analiză instant la prima apăsare + ClubElo din cache.
    app._precomp_mem.pop(f'analysis:{today.isoformat()}:9001', None)
    with app.db() as con:
        con.execute('DELETE FROM tab_payloads WHERE payload_key=?',
                    (f'analysis:{today.isoformat()}:9001',))
    t0 = time.monotonic()
    d = client.get('/api/analysis/9001').json()
    dt = time.monotonic() - t0
    assert dt < 2.0, dt
    assert d['match']['homeTeam']['name'] == 'Málaga CF', d['match']
    assert d['clubelo']['home']['elo'] == 1500, d.get('clubelo')
    assert d['clubelo']['away']['elo'] == 1950, d.get('clubelo')
    assert d['badges']['FC Barcelona'] == CREST.format(2), d['badges']
    print(f'PASS analiză instant prima apăsare ({dt:.2f}s) + ClubElo')

    # 6. Arhivă: etichetă pe toate intrările, inclusiv statut lipsă.
    d = client.get('/api/archive/saved?limit=100').json()
    assert d['predictions'], d
    for p in d['predictions']:
        assert p['status'] in ('WON', 'LOST', 'PENDING'), p
        assert p['status_label'] in ('Corect', 'Greșit', 'În așteptare'), p
    print('PASS arhivă cu etichete de statut pe toate intrările')

    # Performanță pe perioade din payload, fără mesaj de timeout.
    asyncio.run(app._build_history_stats_payload())
    app._precomp_mem.clear()
    t0 = time.monotonic()
    d = client.get('/api/history/stats').json()
    assert time.monotonic() - t0 < 2.0
    assert d['periods']['90']['predictions']['pending'] >= 2, d['periods']
    assert 'notice' not in d or 'timeout' not in str(d.get('notice')), d
    print('PASS performanță pe perioade din payload precalculat')

    home = client.get('/').text
    assert '6.10.7' in home and 'payloadEmpty' in home
    assert 'status_label' in home
    assert 'Nicio întâlnire directă găsită' in home
    assert 'eșantion:' in home
    sw = client.get('/sw.js').text
    assert 'football-offline-v6107' in sw
    print('PASS frontend 6.10.7')

# fdco: rezultatele se rețin la calcul și se citesc din cache.
rows = [{'Date': '12/12/2026', 'HomeTeam': 'Barcelona',
         'AwayTeam': 'Betis', 'FTHG': '2', 'FTAG': '1'}]
compact = fs.fdco_results_rows(rows, 'La Liga')
assert compact == [{'date': '2026-12-12', 'home': 'Barcelona',
                    'away': 'Betis', 'home_goals': 2, 'away_goals': 1,
                    'competition': 'La Liga'}], compact
assert fs.fdco_results(app), 'rezultate fdco din cache'
print('PASS rezultate football-data.co.uk reținute în cache')

print('TOATE TESTELE 6.10.7 AU TRECUT')
