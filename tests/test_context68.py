"""Teste mock 6.8.0: vreme Open-Meteo, oboseală, arbitru, viteză/cache,
sigle/culori, backup istoric. Fără rețea, fără chei reale.
"""
import asyncio, json, os, sqlite3, sys, tempfile, unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
import calibration
import free_sources as fs

NOW = datetime(2026, 12, 12, 16, 0, tzinfo=timezone.utc)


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


class FakeApp:
    HIGHLIGHTLY_API_KEY = ''
    THESPORTSDB_API_KEY = ''
    LOCAL_TZ = ZoneInfo('Europe/Bucharest')
    canonical_team = staticmethod(canonical)
    utc = staticmethod(utc)

    def __init__(self):
        self.cache = {}
        fd, self.db_path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        with self.db() as con:
            con.execute('CREATE TABLE api_usage(usage_key TEXT PRIMARY KEY, '
                        'requests INTEGER NOT NULL DEFAULT 0)')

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

    def cache_read_stale(self, key):
        return self.cache.get('stale:' + key)

    def cache_write(self, key, data, ttl):
        self.cache[key] = data


fake = FakeApp()
kickoff = (NOW + timedelta(hours=3)).isoformat()
item = {'home_team': 'Arsenal', 'away_team': 'Chelsea', 'kickoff': kickoff,
        'selection': 'Over 1.5'}

# --- profil echipă: siglă + culori + stadion, culori invalide respinse
profile_data = {'teams': [{'strTeam': 'Arsenal', 'strSport': 'Soccer',
                           'strBadge': 'https://r2.thesportsdb.com/a.png',
                           'strColour1': 'EF0107', 'strColour2': '#9C824A',
                           'strStadium': 'Emirates Stadium',
                           'strStadiumLocation': 'London, England',
                           'strCountry': 'England'}]}
profile = fs.parse_team_profile(fake, profile_data, 'Arsenal FC')
assert profile['badge'].endswith('a.png')
assert profile['colour1'] == '#EF0107' and profile['colour2'] == '#9C824A'
assert profile['stadium_location'] == 'London, England'
bad = fs.parse_team_profile(fake, {'teams': [
    {'strTeam': 'Arsenal', 'strColour1': 'red;evil'}]}, 'Arsenal')
assert bad['colour1'] is None
print('PASS profil echipă: siglă, culori validate, stadion/localitate')

# --- vreme: geocodare + prognoză + risc + cache, fără locație = None
calls = []


async def fake_json(url, params=None, headers=None, timeout=6):
    calls.append(url)
    if 'searchteams' in url:
        return profile_data
    if 'geocoding' in url:
        return {'results': [{'name': 'London', 'latitude': 51.5,
                             'longitude': -0.12}]}
    if 'forecast' in url:
        hour = (NOW + timedelta(hours=3)).strftime('%Y-%m-%dT%H:00')
        return {'hourly': {'time': [hour], 'temperature_2m': [8.0],
                           'precipitation': [6.0],
                           'precipitation_probability': [90],
                           'wind_speed_10m': [35.0],
                           'wind_gusts_10m': [55.0]}}
    raise AssertionError(url)


fs._http_json = fake_json
items = [dict(item), {**item, 'selection': 'Under 2.5'}]
asyncio.run(fs.annotate_weather(fake, items))
assert items[0]['weather']['precipitation_mm'] == 6.0, items[0]
assert items[0]['weather_risk']['level'] == 'ridicat'
assert items[0]['weather_risk']['adjustment'] == -0.012
assert items[1]['weather_risk']['adjustment'] == 0.004
n_calls = len(calls)
asyncio.run(fs.annotate_weather(fake, [dict(item)]))
assert len(calls) == n_calls, 'cache vreme: fără apeluri suplimentare'
unknown = {'home_team': 'Echipă Fără Stadion', 'away_team': 'Chelsea',
           'kickoff': kickoff, 'selection': 'Over 1.5'}
asyncio.run(fs.annotate_weather(fake, [unknown]))
assert unknown['weather'] is None and unknown['weather_risk'] is None
print('PASS vreme Open-Meteo: locație sigură, risc, cache, fără ghicire')

# --- oboseală + vreme în scorul de selecție
base = {'selection': 'Home Over 0.5', 'probability': 0.9, 'scenario_min': 0.85}
tired = {**base, 'fatigue': {'home': {'rest_days': 1.5, 'games_7d': 3},
                             'away': {'rest_days': 7, 'games_7d': 1}}}
assert calibration.fatigue_penalty(tired) == 0.009
assert calibration.selection_score(tired) < calibration.selection_score(base)
assert any('oboseală' in r for r in calibration.selection_reasons(tired))
wet = {**base, 'weather_risk': {'adjustment': -0.012}}
assert calibration.weather_adjustment(wet) == -0.012
assert calibration.selection_score(wet) < calibration.selection_score(base)
assert calibration.fatigue_penalty(base) == 0.0
assert calibration.weather_adjustment(base) == 0.0
print('PASS oboseală/vreme: penalizări mici documentate, fără date = 0')

# --- arbitru: nume fără statistici inventate; statistici doar cu eșantion
ref = fs.parse_referee({'referee': 'Michael Oliver'})
assert ref['name'] == 'Michael Oliver' and ref['stats'] is None
assert 'nu sunt disponibile' in ref['note']
ref2 = fs.parse_referee({'fixture': {'referee': {
    'name': 'Michael Oliver', 'matches': 20,
    'yellow_cards_per_match': 4.2, 'penalties_per_match': 0.3}}})
assert ref2['stats']['yellow_cards_per_match'] == 4.2
assert fs.parse_referee({'id': 1}) is None
print('PASS arbitru defensiv: fără statistici inventate')

# --- backtest stale-while-revalidate + paralel
async def fdco_text(url, params=None, headers=None, timeout=6):
    return ('Date,HomeTeam,AwayTeam,FTHG,FTAG,AvgCH,AvgCD,AvgCA\n'
            '12/12/2026,A,B,2,1,2.0,3.4,3.8\n')


fs._http_text = fdco_text
fake2 = FakeApp()
async def fdco_first():
    # 6.11.1: primul calcul rulează în fundal, răspunsul e placeholder rapid
    first = await fs.fdco_backtest(fake2)
    assert first.get('refreshing'), first
    for _ in range(50):
        await asyncio.sleep(0.1)
        out = await fs.fdco_backtest(fake2)
        if out['total']['matches'] == 33:
            return out
    return out
result = asyncio.run(fdco_first())
assert result['total']['matches'] == 33, result['total']
key = fake2.cache_key('fdco-backtest-v3',
                      {'seasons': ','.join(fs.fdco_seasons())})
fake2.cache.pop(key)
fake2.cache['stale:' + key] = {**result, 'note': 'vechi'}

async def stale_check():
    out = await fs.fdco_backtest(fake2)
    assert out.get('stale') is True and 'fundal' in out['note'], out
    await asyncio.sleep(0.2)  # lasă reîmprospătarea din fundal să termine
    assert fake2.cache.get(key) is not None


asyncio.run(stale_check())
print('PASS viteză: backtest paralel + stale-while-revalidate')

# --- app: versiune, backup complet, stats cache, badges profiles
import app

assert app.APP_VERSION == '6.11.3'
app.init_db()
with app.db() as con:
    con.execute("INSERT INTO daily_tickets(local_date,created_at,selections) "
                "VALUES('2026-12-12',?,?)",
                (NOW.isoformat(), json.dumps([{'id': 1, 'match_id': 1, 'home_team': 'Arsenal', 'away_team': 'Chelsea', 'kickoff': NOW.isoformat(), 'selection': 'Over 1.5', 'market': 'Over/Under', 'probability': 0.9}])))
from fastapi.testclient import TestClient

with TestClient(app.app) as client:
    health = client.get('/api/health').json()
    assert health['version'] == '6.11.3'
    backup = client.get('/api/history/backup.json')
    assert backup.status_code == 200
    data = backup.json()
    assert data['format'] == 'football-history-backup-v2'
    assert data['counts']['daily_tickets'] >= 1
    assert data['checksum_sha256'] and 'restaurare' in data['instructions']
    assert 'tables' in data and 'predictions' in data['tables']
    stats1 = client.get('/api/history/stats').json()
    stats2 = client.get('/api/history/stats').json()
    assert stats1 == stats2 and 'clv' in stats1['periods']['90']['tickets']
    home = client.get('/').text
    assert '6.11.3' in home and 'backup.json' in home
    assert 'weatherHtml' in home and 'team-colour' in home
print('PASS backup istoric complet + stats cache + UI 6.8.0')
print('TOATE TESTELE 6.8.0 AU TRECUT')
