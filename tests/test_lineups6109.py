"""Teste mock 6.11.0: echipe de start Highlightly citite robust.

Cazul raportat: Málaga–Barcelona, echipele oficiale deja afișate cu
~41 min înainte de start, dar site-ul scria „nepublicate / Risc
ridicat”. Endpoint-ul Highlightly /lineups e disponibil doar de la
T-40, răspunsul gol era cache-uit 10 minute și orice eșec de
verificare era tratat ca „nepublicate”.
Fără rețea, fără chei reale. Rulare: .venv/bin/python tests/test_lineups6109.py
"""
import asyncio, json, os, sqlite3, sys, tempfile, unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
import free_sources as fs

NOW = datetime(2026, 12, 12, 17, 49, tzinfo=timezone.utc)  # T-41 pt. 19:30 RO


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
    HIGHLIGHTLY_API_KEY = 'cheie-falsa-de-test'
    THESPORTSDB_API_KEY = ''
    LOCAL_TZ = ZoneInfo('Europe/Bucharest')
    canonical_team = staticmethod(canonical)
    utc = staticmethod(utc)

    def __init__(self):
        self.cache = {}
        self.ttls = {}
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

    def cache_write(self, key, data, ttl):
        self.cache[key] = data
        self.ttls[key] = ttl


fake = FakeApp()
kickoff = (NOW + timedelta(minutes=41)).isoformat()
item = {'home_team': 'Málaga CF', 'away_team': 'FC Barcelona',
        'kickoff': kickoff, 'selection': 'Away Over 0.5'}
xi = lambda p: [[{'name': f'{p}{i}'}] for i in range(11)]

# --- formate plauzibile de răspuns Highlightly
formats = [
    # documentat: homeTeam/awayTeam + initialLineup (grilă)
    {'homeTeam': {'name': 'Malaga', 'formation': '4-2-3-1', 'initialLineup': xi('M')},
     'awayTeam': {'name': 'Barcelona', 'formation': '4-3-3', 'initialLineup': xi('B')}},
    # înveliș data + chei home/away + startingXI plat, jucători șiruri
    {'data': {'home': {'name': 'Málaga CF', 'formation': '4-4-2',
                       'startingXI': [f'M{i}' for i in range(11)]},
              'away': {'name': 'FC Barcelona', 'formation': '4-3-3',
                       'startingXI': [f'B{i}' for i in range(11)]}}},
    # lineups.home/away + startXI cu player.name
    {'lineups': {'home': {'teamName': 'Malaga', 'formation': '4-2-3-1', 'startXI':
                          [{'player': {'name': f'M{i}'}} for i in range(11)]},
                 'away': {'teamName': 'Barcelona', 'formation': '4-3-3', 'startXI':
                          [{'player': {'name': f'B{i}'}} for i in range(11)]}}},
    # nume-echipă URL de logo (bug raportat la Highlightly) + hint pe parte
    {'homeTeam': {'name': 'https://example.com/logo/1.png', 'formation': '4-2-3-1',
                  'initialLineup': xi('M')},
     'awayTeam': {'name': 'https://example.com/logo/2.png', 'formation': '4-3-3',
                  'initialLineup': xi('B')}},
    # listă de echipe
    [{'team': {'name': 'Malaga'}, 'formation': '4-2-3-1',
      'players': [{'shortName': f'M{i}'} for i in range(11)]},
     {'team': {'name': 'Barcelona'}, 'formation': '4-3-3',
      'players': [{'shortName': f'B{i}'} for i in range(11)]}],
]
for i, payload in enumerate(formats):
    rows = fs.parse_lineups(payload, 'Málaga CF', 'FC Barcelona')
    assert len(rows) == 2, (i, rows)
    assert all(len(r['players']) == 11 for r in rows), (i, rows)
    r = fs.assess_lineup_risk(fake, item,
                              {'lineups': rows, 'injuries': [],
                               'status': 'published'}, NOW)
    assert r['level'] == 'scazut' and r['lineups_published'] == 2, (i, r)
    assert '11 titulari' in r['reason'], (i, r)
    assert r['formations']['away']['formation'], (i, r)
print('PASS formate alternative: echipele publicate sunt citite, risc scăzut')

# --- fără risc ridicat fals: unverified / înainte de T-40 / nepublicate real
r = fs.assess_lineup_risk(fake, item, {'lineups': [], 'injuries': [],
                                       'status': 'unverified'}, NOW)
assert r['level'] == 'necunoscut' and 'Nu am putut verifica' in r['reason'], r
r = fs.assess_lineup_risk(fake, item, {'lineups': [], 'injuries': [],
                                       'status': 'unpublished'}, NOW)
assert r['level'] == 'in_asteptare', r  # T-41: endpoint-ul încă nu publică
soon = {**item, 'kickoff': (NOW + timedelta(minutes=20)).isoformat()}
r = fs.assess_lineup_risk(fake, soon, {'lineups': [], 'injuries': [],
                                       'status': 'unpublished'}, NOW)
assert r['level'] == 'ridicat', r  # T-20, sursa a răspuns gol: risc real
r = fs.assess_lineup_risk(fake, {**item, 'kickoff': (NOW + timedelta(minutes=35)).isoformat()},
                          {'lineups': [], 'injuries': [], 'status': 'unpublished'}, NOW)
assert r['level'] == 'mediu', r
print('PASS distincție nepublicate vs neverificat, fără risc fals la T-41')

# --- cache gol scurt în ultimele 60 min; eroare != nepublicate
assert fs._lineup_empty_ttl(NOW + timedelta(minutes=41), NOW) == 180
assert fs._lineup_empty_ttl(NOW + timedelta(minutes=75), NOW) == 300

calls = []
state = {'lineups': {}}


async def fake_json(url, params=None, headers=None):
    calls.append(url)
    if url.endswith('/matches'):
        return {'data': [{'id': 99, 'date': kickoff,
                          'homeTeam': {'name': 'Malaga'},
                          'awayTeam': {'name': 'Barcelona'},
                          'state': {'description': 'Not started'}}]}
    if '/lineups/' in url:
        if state['lineups'] == 'error':
            raise RuntimeError('sursa picata')
        return state['lineups']
    return {'id': 99}


fs._http_json = fake_json
# T-41: endpoint gol -> unpublished, cache 180s, risc așteptare
ctx = asyncio.run(fs.highlightly_context(fake, item, NOW))
assert ctx['status'] == 'unpublished' and ctx['lineups'] == [], ctx
lineup_ttls = [v for k, v in fake.ttls.items() if 'lineups-v2' in k]
assert lineup_ttls == [180], fake.ttls
r = fs.assess_lineup_risk(fake, item, ctx, NOW)
assert r['level'] == 'in_asteptare', r
# după expirarea cache-ului scurt, echipele apărute sunt citite
fake.cache.clear()
state['lineups'] = formats[0]
ctx = asyncio.run(fs.highlightly_context(fake, item, NOW + timedelta(minutes=4)))
assert ctx['status'] == 'published' and len(ctx['lineups']) == 2, ctx
r = fs.assess_lineup_risk(fake, item, ctx, NOW + timedelta(minutes=4))
assert r['level'] == 'scazut' and 'Barcelona' in r['reason'], r
# sursă picată -> unverified, nu nepublicate
fake.cache.clear()
state['lineups'] = 'error'
ctx = asyncio.run(fs.highlightly_context(fake, item, NOW))
assert ctx['status'] == 'unverified', ctx
r = fs.assess_lineup_risk(fake, item, ctx, NOW)
assert r['level'] == 'necunoscut', r
print('PASS cache gol 3 min în ultima oră, eroare = neverificat, recuperare')

# --- echipele din detaliul meciului, dacă /lineups e gol
fake.cache.clear()
state['lineups'] = {}


async def fake_json_detail(url, params=None, headers=None):
    calls.append(url)
    if url.endswith('/matches'):
        return {'data': [{'id': 99, 'date': kickoff,
                          'homeTeam': {'name': 'Malaga'},
                          'awayTeam': {'name': 'Barcelona'},
                          'state': {'description': 'Not started'}}]}
    if '/lineups/' in url:
        return {}
    return {'id': 99, 'lineups': {'home': {'name': 'Malaga', 'formation': '4-2-3-1',
                                           'initialLineup': xi('M')},
                                  'away': {'name': 'Barcelona', 'formation': '4-3-3',
                                           'initialLineup': xi('B')}}}


fs._http_json = fake_json_detail
ctx = asyncio.run(fs.highlightly_context(fake, item, NOW))
assert ctx['status'] == 'published' and len(ctx['lineups']) == 2, ctx
print('PASS echipe citite și din detaliul meciului')

import app
assert app.APP_VERSION == '6.11.0'
home = open(os.path.join(os.path.dirname(__file__), '..', 'static', 'index.html'),
            encoding='utf-8').read()
assert '6.11.0' in home and 'AI 6.11.0' in home
print('TOATE TESTELE 6.11.0 AU TRECUT')
