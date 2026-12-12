"""Teste mock pentru integrarea The Odds API (fără rețea, fără cheie reală).

Rulare: .venv/bin/python tests/test_ticket_odds_api.py
"""
import asyncio, json, os, sys, tempfile, unicodedata
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import ticket_odds as to

# 6.10.4: NOW dinamic — cu ora fixă, cotele mock depășeau fereastra
# de prospețime după-amiaza și testul cădea dependent de ceas.
NOW = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
KICK = (NOW + timedelta(hours=8)).isoformat()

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
    ODDS_API_KEY = 'cheie-falsa-de-test'
    AF_TOKEN = ''
    canonical_team = staticmethod(canonical)
    utc = staticmethod(utc)
    def __init__(self):
        self.cache = {}
    def cache_key(self, path, params):
        return path + ':' + json.dumps(params, sort_keys=True)
    def cache_read(self, key):
        return self.cache.get(key)
    def cache_write(self, key, data, ttl):
        self.cache[key] = data
    def context_error(self, exc):
        return 'eroare mock'

def event(eid, home, away, markets, commence=KICK):
    return {'id': eid, 'sport_key': 'x', 'commence_time': commence,
            'home_team': home, 'away_team': away,
            'bookmakers': [{'key': 'pinnacle', 'title': 'Pinnacle',
                            'last_update': NOW.isoformat(), 'markets': markets}]}

def market(key, outcomes):
    return {'key': key, 'last_update': NOW.isoformat(), 'outcomes': outcomes}

# 1) Mapare ligi -> sport keys
assert to.sport_key_for('Premier League') == 'soccer_epl'
assert to.sport_key_for('Primera División') == 'soccer_spain_la_liga'
assert to.sport_key_for('La Liga') == 'soccer_spain_la_liga'
assert to.sport_key_for('Eredivisie') == 'soccer_netherlands_eredivisie'
assert to.sport_key_for('Serie A') == 'soccer_italy_serie_a'
assert to.sport_key_for('Bundesliga') == 'soccer_germany_bundesliga'
assert to.sport_key_for('Ligue 1') == 'soccer_france_ligue_one'
assert to.sport_key_for('Primeira Liga') == 'soccer_portugal_primeira_liga'
assert to.sport_key_for('Süper Lig') == 'soccer_turkey_super_league'
assert to.sport_key_for('UEFA Champions League') == 'soccer_uefa_champs_league'
assert to.sport_key_for('UEFA Europa League') == 'soccer_uefa_europa_league'
assert to.sport_key_for('Liga necunoscută') is None
assert to.selection_market('1X') is None
print('PASS mapare ligi/piețe')

# 2) Extragere piețe + potrivire meci (echipe canonice, oră, ambiguitate)
a = FakeApp()
target = {'match_id': 7, 'home_team': 'Real Betis Balompié',
          'away_team': 'Real Racing Club de Santander', 'kickoff': KICK,
          'competition': 'Primera División', 'selection': 'Home Over 0.5'}
ev = event('ev1', 'Real Betis', 'Racing Santander', [
    market('h2h', [{'name': 'Real Betis', 'price': 1.80},
                   {'name': 'Draw', 'price': 3.60},
                   {'name': 'Racing Santander', 'price': 4.50}]),
    market('totals', [{'name': 'Over', 'price': 1.25, 'point': 1.5},
                      {'name': 'Over', 'price': 1.90, 'point': 2.5},
                      {'name': 'Under', 'price': 1.90, 'point': 2.5},
                      {'name': 'Under', 'price': 1.30, 'point': 3.5},
                      {'name': 'Over', 'price': 9.99, 'point': 4.5}]),
    market('btts', [{'name': 'Yes', 'price': 1.95}, {'name': 'No', 'price': 1.85}]),
    market('alternate_team_totals', [
        {'name': 'Over', 'price': 1.12, 'point': 0.5, 'description': 'Real Betis'},
        {'name': 'Over', 'price': 1.45, 'point': 0.5, 'description': 'Racing Santander'},
        {'name': 'Over', 'price': 1.60, 'point': 1.5, 'description': 'Real Betis'}]),
])
# varianta de nume 'Real Betis Balompié' vs 'Real Betis' se potrivește prin alias
target['away_team'] = 'Racing Santander'
quotes, matches = to.extract_odds_api(a, [ev], [target], NOW)
for sel, price in [('1', 1.80), ('X', 3.60), ('2', 4.50), ('Over 1.5', 1.25),
                   ('Over 2.5', 1.90), ('Under 2.5', 1.90), ('Under 3.5', 1.30),
                   ('BTTS Yes', 1.95), ('BTTS No', 1.85),
                   ('Home Over 0.5', 1.12), ('Away Over 0.5', 1.45)]:
    q = quotes['7:' + sel][0]
    assert q['odds'] == price and q['bookmaker'] == 'Pinnacle', (sel, q)
    assert q['bookmaker_id'] == 'oddsapi:pinnacle' and q['odds_source'] == 'The Odds API'
assert '7:Over 4.5' not in quotes
# ambiguitate: două evenimente identice pentru același meci -> respins
quotes2, _ = to.extract_odds_api(a, [ev, dict(ev, id='ev2')], [target], NOW)
assert quotes2 == {}
# oră prea diferită -> fără potrivire
late = event('ev3', 'Real Betis', 'Racing Santander', ev['bookmakers'][0]['markets'],
             commence=(NOW + timedelta(hours=14)).isoformat())
assert to.extract_odds_api(a, [late], [target], NOW)[0] == {}
print('PASS extragere piețe + potrivire strictă')

# 3) Economie credite: bilet salvat 5 selecții „marchează”, 3 ligi
calls = []
async def fake_get(app_, path, params):
    markets = params['markets'].split(',')
    calls.append((path, len(markets)))  # cost = piețe × 1 regiune
    if '/events/' in path:
        eid = path.split('/events/')[1].split('/')[0]
        home, away = TEAMS[eid]
        return event(eid, home, away, [market('alternate_team_totals', [
            {'name': 'Over', 'price': 1.10, 'point': 0.5, 'description': home},
            {'name': 'Over', 'price': 1.15, 'point': 0.5, 'description': away}])])
    sport = path.split('/sports/')[1].split('/')[0]
    return [event(eid, h, aw, [market('h2h', [{'name': h, 'price': 2.0},
                                              {'name': 'Draw', 'price': 3.2},
                                              {'name': aw, 'price': 3.8}])])
            for eid, (h, aw) in TEAMS.items() if SPORT_OF[eid] == sport]

TEAMS = {'e1': ('Malaga', 'Barcelona'), 'e2': ('Heerenveen', 'Go Ahead Eagles'),
         'e3': ('Real Betis', 'Racing Santander'), 'e4': ('Manchester City', 'Chelsea'),
         'e5': ('Utrecht', 'Fortuna Sittard')}
SPORT_OF = {'e1': 'soccer_spain_la_liga', 'e3': 'soccer_spain_la_liga',
            'e2': 'soccer_netherlands_eredivisie', 'e5': 'soccer_netherlands_eredivisie',
            'e4': 'soccer_epl'}
saved = [
    {'match_id': 1, 'home_team': 'Malaga', 'away_team': 'Barcelona', 'kickoff': KICK,
     'competition': 'Primera División', 'selection': 'Away Over 0.5', 'probability': .98},
    {'match_id': 2, 'home_team': 'Heerenveen', 'away_team': 'Go Ahead Eagles', 'kickoff': KICK,
     'competition': 'Eredivisie', 'selection': 'Home Over 0.5', 'probability': .91},
    {'match_id': 3, 'home_team': 'Real Betis', 'away_team': 'Racing Santander', 'kickoff': KICK,
     'competition': 'Primera División', 'selection': 'Home Over 0.5', 'probability': .91},
    {'match_id': 4, 'home_team': 'Manchester City', 'away_team': 'Chelsea', 'kickoff': KICK,
     'competition': 'Premier League', 'selection': 'Home Over 0.5', 'probability': .88},
    {'match_id': 5, 'home_team': 'Utrecht', 'away_team': 'Fortuna Sittard', 'kickoff': KICK,
     'competition': 'Eredivisie', 'selection': 'Away Over 0.5', 'probability': .87},
]
orig = to._odds_http_get
to._odds_http_get = fake_get
try:
    a = FakeApp(); quotes = {}
    from datetime import date
    notice = asyncio.run(to._collect_odds_api(a, date(2026, 12, 12), NOW, saved, [], quotes))
    credits = sum(c for _, c in calls)
    assert credits == 13, (credits, calls)          # 3 bulk h2h + 5 evenimente x 2 piețe
    assert credits <= to.ODDS_DAILY_CREDIT_CAP
    for p in saved:
        q = list(quotes[f"{p['match_id']}:{p['selection']}"].values())[0]
        assert q['odds'] > 1 and q['bookmaker_id'] == 'oddsapi:pinnacle'
    assert 'The Odds API' in notice and '13 credite' in notice
    # throttle: al doilea ciclu imediat nu consumă nimic
    calls.clear()
    assert asyncio.run(to._collect_odds_api(a, date(2026, 12, 12), NOW, saved, [], {})) is None
    assert calls == []
    # buget zilnic: cu 13 credite deja consumate, maximum 1 credit
    a = FakeApp()
    a.cache[a.cache_key('odds-api-credits', {'day': '2026-12-12'})] = 13
    calls.clear()
    asyncio.run(to._collect_odds_api(a, date(2026, 12, 12), NOW, saved, [], {}))
    assert sum(c for _, c in calls) <= 1, calls
    # fallback fără cheie: niciun apel
    a = FakeApp(); a.ODDS_API_KEY = ''
    calls.clear()
    with __import__('unittest.mock', fromlist=['patch']).patch.dict(os.environ, {}, clear=True):
        assert asyncio.run(to._collect_odds_api(a, date(2026, 12, 12), NOW, saved, [], {})) is None
    assert calls == []
finally:
    to._odds_http_get = orig
print('PASS economie credite (13/ciclu tipic, cap 14/zi, throttle, fără cheie = 0 apeluri)')

# 4) Integrare: bilet estimativ salvat -> cote reale prin enrich existent
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
os.environ['ODDS_API_KEY'] = 'cheie-falsa-de-test'
os.chdir(os.path.join(os.path.dirname(__file__), '..'))
import app
assert app.APP_VERSION == '6.10.4' and app.ODDS_API_KEY
app.init_db()
day, start, end = app.day_bounds(NOW)
kick = KICK if datetime.fromisoformat(KICK) > datetime.now(timezone.utc) else (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat()  # aliniat cu evenimentele mock
sels = []
for i, p in enumerate(saved[:2]):
    sels.append({**p, 'id': i + 1, 'kickoff': kick, 'market': 'Home goals',
                 'model_version': app.MODEL_VERSION, 'scenario_min': .9,
                 'odds': None, 'bookmaker': None, 'bookmaker_id': None,
                 'odds_status': 'ESTIMATIV_FARA_COTA_REALA', 'fair_odds': 1.1})
# echipele din bilet trebuie să se potrivească strict cu evenimentele mock
sels[0]['home_team'], sels[0]['away_team'] = 'Malaga', 'Barcelona'
sels[1]['home_team'], sels[1]['away_team'] = 'Heerenveen', 'Go Ahead Eagles'
today = app.day_bounds()[0]
with app.db() as con:
    con.execute("INSERT INTO daily_tickets(local_date,created_at,selections) VALUES(?,?,?)",
                (today.isoformat(), datetime.now(timezone.utc).isoformat(), json.dumps(sels)))
calls.clear()
# evenimentele mock folosesc ora de start din KICK; aliniem prin patch de timp în extract
orig_extract = to.extract_odds_api
to._odds_http_get = fake_get
try:
    asyncio.run(to.collect(app))
finally:
    to._odds_http_get = orig
data = to.read(app, today)
assert 'The Odds API' in data['notice'], data['notice']
with app.db() as con:
    changed = app._enrich_ticket_odds(con, today, datetime.now(timezone.utc))
    row = con.execute("SELECT selections FROM daily_tickets WHERE local_date=?",
                      (today.isoformat(),)).fetchone()
    enriched = json.loads(row['selections'])
assert changed, enriched
assert all(p['odds'] and p['odds'] > 1 and p['odds_status'] == 'REAL' for p in enriched), enriched
assert all(p['odds_source'] == 'The Odds API' for p in enriched)
assert len({p['bookmaker_id'] for p in enriched}) == 1  # același operator
print('PASS enrich bilet estimativ -> cote reale The Odds API, același operator')
print('TOATE TESTELE AU TRECUT')
