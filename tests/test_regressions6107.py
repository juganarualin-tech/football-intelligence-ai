"""Teste mock 6.11.1: invalidare payload-uri vechi, fdco cu reîncercare,
crest servit, H2H real, procente, analiză instantă, overflow, arhivă."""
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

assert app.APP_VERSION == '6.11.4'
app.init_db()
app.TAB_WAIT_SECONDS = 0.3
today = app.day_bounds()[0]
kickoff = (datetime.combine(today, datetime.min.time(), tzinfo=app.LOCAL_TZ)
           + timedelta(hours=20))
stamp = (kickoff - timedelta(hours=5)).astimezone(timezone.utc).isoformat()
CREST = 'https://crests.football-data.org/{}.png'


def match(mid, when, home, away, hg=None, ag=None, status='FINISHED'):
    return {'id': mid, 'utcDate': when.astimezone(timezone.utc).isoformat(),
            'status': status,
            'competition': {'id': 2014, 'code': 'PD',
                            'name': 'Primera División', 'type': 'LEAGUE'},
            'homeTeam': {'id': 1, 'name': home, 'crest': CREST.format(1)},
            'awayTeam': {'id': 2, 'name': away, 'crest': CREST.format(2)},
            'score': {'fullTime': {'home': hg, 'away': ag}}}


app.remember_matches([
    match(9001, kickoff, 'Málaga CF', 'FC Barcelona', status='TIMED')])
with app.db() as con:
    con.execute(
        "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
        "competition,market,selection,probability,confidence,rationale,"
        "source_updated,created_at,model_version,status,actual_result) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (9001, kickoff.astimezone(timezone.utc).isoformat(), 'Málaga CF',
         'FC Barcelona', 'Primera División', 'Away goals',
         'Away Over 0.5', 0.9, 'HIGH', 'test', stamp, stamp,
         app.MODEL_VERSION, 'PENDING', None))
    # intrare veche fără statut + piață în engleză
    con.execute(
        "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
        "competition,market,selection,probability,confidence,rationale,"
        "source_updated,created_at,model_version,status,actual_result) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (8001, (kickoff - timedelta(days=2)).astimezone(
            timezone.utc).isoformat(), 'Elche CF', 'Sevilla FC',
         'Primera División', 'Goals', 'Over 2.5', 0.7, 'HIGH', 'test',
         stamp, stamp, app.MODEL_VERSION, '', None))

# --- 1. payload vechi invalidat la versiune nouă / câmpuri lipsă ---
old = {'matches': [{'match_id': 9001, 'teams': [
    {'team': 'Málaga CF', 'games': [],
     'summary': {'n': 10, 'over15': None}}]}]}
assert app._payload_needs_rebuild(
    f'context:{today}:h2h', old) is True  # fără versiune + fără h2h
stamped_old = {**old, '_payload_version': '6.10.6'}
assert app._payload_needs_rebuild(
    f'context:{today}:form', stamped_old) is True
incomplete = {'_payload_version': '6.11.4', 'matches': [
    {'teams': [{'team': 'X', 'games': [], 'home': {}, 'away': {},
                'summary': {'n': 10}}]}]}
assert app._payload_needs_rebuild(
    f'context:{today}:stats', incomplete) is True
assert app._payload_needs_rebuild(
    'badges:today', {'_payload_version': '6.11.4',
                     'profiles': {'FC Barcelona': {'badge': None}}}) is True
assert app._payload_needs_rebuild(
    f'analysis:{today}:9001',
    {'_payload_version': '6.11.4', 'saved_form': []}) is True
app._payload_store_sync(f'context:{today}:form', old, today)
entry = app._payload_read_sync(f'context:{today}:form')
# store ștampilează versiunea curentă; conținutul incomplet tot cere rebuild
assert entry[1]['_payload_version'] == '6.11.4'
assert app._payload_needs_rebuild(f'context:{today}:form', entry[1])
versions = app._payload_versions_sync()
assert versions[f'context:{today}:form']['needs_rebuild'] is True
print('PASS invalidare payload vechi/incomplet')

# --- 2. fdco: eșec prima strategie, reușită a doua (secvențial) ---
csv_text = ('Date,HomeTeam,AwayTeam,FTHG,FTAG\n'
            + '\n'.join(
                f'{(today - timedelta(days=d)).strftime("%d/%m/%Y")},'
                f'{h},{a},{hg},{ag}'
                for d, h, a, hg, ag in [
                    (30, 'Barcelona', 'Malaga', 3, 0),
                    (60, 'Malaga', 'Barcelona', 1, 2),
                    (90, 'Barcelona', 'Sevilla', 2, 1),
                    (120, 'Malaga', 'Sevilla', 2, 2),
                    (150, 'Sevilla', 'Barcelona', 0, 2),
                    (180, 'Sevilla', 'Malaga', 1, 0)]))
calls = {'n': 0}
orig_http_text = fs._http_text


async def flaky_http_text(url, params=None, headers=None, timeout=6):
    calls['n'] += 1
    assert headers and 'User-Agent' in headers
    if timeout <= 6:  # prima strategie (paralel, timeout scurt) eșuează
        raise TimeoutError('slow')
    return csv_text


fs._http_text = flaky_http_text
try:
    rows = asyncio.run(fs.ensure_fdco_results_async(app))
finally:
    fs._http_text = orig_http_text
assert rows >= 6, rows
status = fs.fdco_status(app)
assert status['matches'] >= 6 and status['last_success'], status
assert status['last_error'] is None, status
print('PASS fdco eșec + reîncercare secvențială, diagnostic')

# --- 3. H2H real + formă consistentă + procente din istoric ---
app._fdco_mem.update(at=0.0, rows=None)
app._all_finished_mem.update(at=0.0, rows=None, key=None)
ctx = app._saved_context_sync('h2h')
m = ctx['matches'][0]
assert len(m['h2h']) == 2, m['h2h']
assert m['h2h_summary']['n'] == 2
for team in m['teams']:
    assert team['games'], team
    assert team['summary']['n'] == len(team['games'])
    assert team['summary']['over15'] is not None
    assert team['summary']['btts'] is not None
    assert team['home']['n'] + team['away']['n'] == team['summary']['n']
print('PASS H2H real, formă consistentă, procente calculate')

# --- 4. crest servit + inițiale curate ---
asyncio.run(app._build_badges_payload())
profiles = app._profiles_sync()
assert profiles['FC Barcelona']['badge'] == CREST.format(2), profiles
assert profiles['Málaga CF']['badge'] == CREST.format(1)
assert app._crest_count_sync() >= 2
assert all(p.get('initials') for p in profiles.values())
print('PASS crest football-data.org servit în payload')

# --- 5. analiză instantă din payload, cu ClubElo ---
snap = {'date': today.isoformat(), 'ratings': {
    fs.team_key(app, 'Málaga CF'): {'team': 'Malaga', 'elo': 1500},
    fs.team_key(app, 'FC Barcelona'): {'team': 'Barcelona', 'elo': 1900}}}
app.cache_write(app.cache_key('clubelo-v1', {'day': today.isoformat()}),
                snap, 86400)
# payload vechi de analiză în DB: endpoint-ul îl reconstruiește
app._payload_store_sync(f'analysis:{today}:9001',
                        {'match': {'id': 9001}, 'analysis': None}, today)
app._precomp_mem.pop(f'analysis:{today}:9001', None)
with app.db() as con:
    import json as _json
    con.execute("UPDATE tab_payloads SET payload=? WHERE payload_key=?",
                (_json.dumps({'match': {'id': 9001}, 'analysis': None,
                              '_payload_version': '6.10.6'}),
                 f'analysis:{today}:9001'))
from fastapi.testclient import TestClient
client = TestClient(app.app, raise_server_exceptions=False)
t0 = time.time()
r = client.get('/api/analysis/9001')
elapsed = time.time() - t0
assert r.status_code == 200, r.text[:300]
data = r.json()
assert elapsed < 5, elapsed
assert data['clubelo']['away']['elo'] == 1900, data.get('clubelo')
assert data['saved_predictions'], data
assert data['profiles']['FC Barcelona']['badge'] == CREST.format(2)
print(f'PASS analiză instantă ({elapsed:.2f}s) cu ClubElo + crest')

# --- 6. health diagnostic ---
health = client.get('/api/health').json()
diag = health['diagnostics']
assert diag['fdco_history']['matches'] >= 6, diag
assert diag['crests_available'] >= 2, diag
assert diag['payload_versions'], diag
print('PASS health diagnostic fdco/crest/payload-uri')

# --- 7. arhivă: etichete, piață română, ambele echipe ---
archive = app._saved_archive_sync(0, 100)
assert archive['predictions']
for item in archive['predictions']:
    assert item['status_label'] in ('Corect', 'Greșit', 'În așteptare')
    assert item['home_team'] and item['away_team']
    assert 'Over' not in item['market_ro'], item['market_ro']
assert any(i['market_ro'] == 'Peste 2,5 goluri'
           for i in archive['predictions'])
print('PASS arhivă etichete + piețe românești + ambele echipe')

# --- 8. frontend: overflow mobil, fără cercuri goale, versiune ---
home = client.get('/').text
assert '6.11.4' in home and 'AI 6.11.4' in home
assert '.context-card,.context-game,.history-card{min-width:0' in home
assert '.ticket-selection-line .prob{flex:none}' in home
assert 'team-colour' not in home.split('hydrateBadges')[1].split(
    'MutationObserver')[0]
assert 'market_ro' in home
sw = client.get('/sw.js').text
assert 'football-offline-v6114' in sw
print('PASS frontend overflow/sigle/versiune')

print('TOATE TESTELE 6.11.4 AU TRECUT')
