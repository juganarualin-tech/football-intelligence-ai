"""Teste mock 6.7.0: risc echipe de start (Highlightly) + cotă închidere/CLV.

Fără rețea, fără chei reale. Rulare: .venv/bin/python tests/test_lineup_clv.py
"""
import asyncio, json, os, sqlite3, sys, tempfile, unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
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
    HIGHLIGHTLY_API_KEY = 'cheie-falsa-de-test'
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

    def cache_write(self, key, data, ttl):
        self.cache[key] = data


fake = FakeApp()
kickoff = (NOW + timedelta(minutes=60)).isoformat()
item = {'home_team': 'Arsenal', 'away_team': 'Chelsea', 'kickoff': kickoff,
        'selection': 'Home Over 0.5'}
full = [{'team': t, 'players': [f'J{i}' for i in range(11)],
         'source': 'Highlightly'} for t in ('Arsenal', 'Chelsea')]

# --- risc: scăzut / mediu / ridicat / așteptare / necunoscut
r = fs.assess_lineup_risk(fake, item, {'lineups': full, 'injuries': []}, NOW)
assert r['level'] == 'scazut' and r['lineups_published'] == 2, r
r = fs.assess_lineup_risk(fake, item, {'lineups': full[:1], 'injuries': [
    {'team': 'Arsenal', 'player': 'Saka', 'source': 'Highlightly'}]}, NOW)
assert r['level'] == 'mediu' and 'Saka' in r['reason'], r
# accidentările echipei nerelevante nu cresc riscul selecției gazdelor
r = fs.assess_lineup_risk(fake, item, {'lineups': full, 'injuries': [
    {'team': 'Chelsea', 'player': 'Palmer', 'source': 'Highlightly'}]}, NOW)
assert r['level'] == 'scazut', r
r = fs.assess_lineup_risk(fake, item, {'lineups': full, 'injuries': [
    {'team': 'Arsenal', 'player': n, 'source': 'Highlightly'}
    for n in ('Saka', 'Odegaard', 'Saliba')]}, NOW)
assert r['level'] == 'ridicat', r
late = {**item, 'kickoff': (NOW + timedelta(hours=5)).isoformat()}
r = fs.assess_lineup_risk(fake, late, None, NOW)
assert r['level'] == 'in_asteptare', r
r = fs.assess_lineup_risk(fake, item, None, NOW)
assert r['level'] == 'necunoscut', r
soon = {**item, 'kickoff': (NOW + timedelta(minutes=30)).isoformat()}
r = fs.assess_lineup_risk(fake, soon,
                          {'lineups': [], 'injuries': [], 'status': 'unpublished', 'notice': 'nepublicate'}, NOW)
assert r['level'] == 'mediu', r  # 6.11.1: ridicat doar la <=25 min
print('PASS risc echipe de start: niveluri + motive, fără absențe inventate')

# --- adnotare: apeluri doar în fereastră, dedupe per meci, fără cheie = 0 apeluri
calls = []


async def fake_json(url, params=None, headers=None):
    calls.append(url)
    if url.endswith('/matches'):
        return {'data': [{'id': 7, 'date': kickoff,
                          'homeTeam': {'name': 'Arsenal'},
                          'awayTeam': {'name': 'Chelsea'},
                          'state': {'description': 'Not started'}}]}
    if '/lineups/' in url:
        return {'homeTeam': {'name': 'Arsenal', 'initialLineup':
                             [[{'name': f'A{i}'}] for i in range(11)]},
                'awayTeam': {'name': 'Chelsea', 'initialLineup':
                             [[{'name': f'C{i}'}] for i in range(11)]}}
    return {'id': 7}


fs._http_json = fake_json
items = [dict(item), {**item, 'selection': 'Over 1.5'}, dict(late)]
asyncio.run(fs.annotate_lineup_risk(fake, items, NOW))
assert items[0]['lineup_risk']['level'] == 'scazut', items[0]
assert items[1]['lineup_risk']['level'] == 'scazut'
assert items[2]['lineup_risk']['level'] == 'in_asteptare'
assert len(calls) == 3, calls  # meciuri + echipe + detaliu, o singură dată
asyncio.run(fs.annotate_lineup_risk(fake, [dict(item)], NOW))
assert len(calls) == 3, 'cache: fără apeluri suplimentare'
no_key = FakeApp(); no_key.HIGHLIGHTLY_API_KEY = ''
calls.clear()
out = asyncio.run(fs.annotate_lineup_risk(no_key, [dict(item)], NOW))
assert calls == [] and out[0]['lineup_risk']['level'] == 'necunoscut'
print('PASS adnotare: fereastră 90 min, dedupe, cache, fără cheie = 0 apeluri')

# --- CLV: calcul, provizoriu, estimativ exclus, agregat
import app

assert app.APP_VERSION == '6.11.1'
past = (NOW - timedelta(hours=2)).isoformat()
before = (NOW - timedelta(hours=3)).isoformat()
sel = {'kickoff': past, 'probability': 0.9, 'odds': 1.20,
       'first_odds': 1.20, 'last_odds': 1.10, 'odds_updated_at': before,
       'bookmaker': 'Operator'}
app.decorate_selection_value(sel)
# decorate folosește now real; kickoff 2026 e în trecut față de ceasul de test
# doar dacă rulăm după acea dată, deci verificăm direct decorate_clv cu now fix.
sel2 = {'kickoff': past, 'first_odds': 1.20, 'last_odds': 1.10,
        'odds': 1.10, 'odds_updated_at': before}
app.decorate_clv(sel2, NOW)
assert sel2['closing_odds'] == 1.10 and sel2['beat_closing'] is True, sel2
assert abs(sel2['clv_percent'] - 9.09) < 0.01, sel2
prov = {'kickoff': kickoff, 'first_odds': 1.20, 'last_odds': 1.15,
        'odds': 1.15, 'odds_updated_at': NOW.isoformat()}
app.decorate_clv(prov, NOW)
assert prov['clv'] is None and prov['clv_provisional_percent'] is not None, prov
est = {'kickoff': past, 'odds': None, 'first_odds': None, 'last_odds': None,
       'fair_odds': 1.11}
app.decorate_clv(est, NOW)
assert est['clv'] is None and 'estimativ' in est['clv_label'], est
# cotă actualizată după start: nu devine cotă de închidere
late_odds = {'kickoff': past, 'first_odds': 1.20, 'last_odds': 1.05,
             'odds': 1.05, 'odds_updated_at': NOW.isoformat()}
app.decorate_clv(late_odds, NOW)
assert late_odds['closing_odds'] is None and late_odds['clv'] is None, late_odds
summary = app.clv_summary([
    {'kickoff': past, 'first_odds': 1.20, 'last_odds': 1.10,
     'odds': 1.10, 'odds_updated_at': before},
    {'kickoff': past, 'first_odds': 1.10, 'last_odds': 1.20,
     'odds': 1.20, 'odds_updated_at': before},
    est,
], NOW)
assert summary['count'] == 2 and summary['beat_closing'] == 1, summary
assert summary['estimative_excluded'] == 1, summary
assert summary['average_clv_percent'] is not None
print('PASS CLV: calcul, provizoriu, estimativ exclus, agregat')

# --- înghețarea cotei de închidere + enrich per selecție după primul start
app.init_db()
with app.db() as con:
    con.execute('CREATE TABLE IF NOT EXISTS daily_tickets('
                'local_date TEXT PRIMARY KEY, created_at TEXT, selections TEXT, revision TEXT)')
    started_sel = {'match_id': 1, 'home_team': 'Arsenal', 'away_team': 'Chelsea',
                   'kickoff': past, 'selection': 'Home Over 0.5', 'probability': 0.9,
                   'odds': 1.10, 'first_odds': 1.20, 'last_odds': 1.10,
                   'odds_updated_at': before, 'bookmaker': 'Op', 'bookmaker_id': 'op'}
    con.execute('INSERT OR REPLACE INTO daily_tickets VALUES(?,?,?,NULL)',
                ('2026-12-12', before, json.dumps([started_sel])))
    changed = app._enrich_ticket_odds(con, NOW.date(), NOW)
    row = con.execute("SELECT selections FROM daily_tickets WHERE local_date='2026-12-12'").fetchone()
saved = json.loads(row['selections'])[0]
assert changed and saved['closing_odds'] == 1.10, saved
assert saved['clv_percent'] is not None and saved['beat_closing'] is True, saved
print('PASS înghețare cotă de închidere după start, selecție neschimbată')
print('TOATE TESTELE 6.7.0 AU TRECUT')
