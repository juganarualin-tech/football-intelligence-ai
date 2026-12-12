"""Teste 6.11.5: factorii nu mai apar „fără date” când datele există.

Din poza utilizatorului: în Detalii toți factorii scriau „fără date
(neutru)”, total 0.0 pp, deși formă/H2H/statistici/ClubElo se vedeau
în alte taburi. Cauza: pronosticurile salvate erau decorate fără
context, iar atașarea semnalelor se făcea doar pentru meciurile
neîncepute. Acum contextul se calculează din datele salvate pentru
toate selecțiile afișate, strict cu rezultate dinainte de start.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ.pop('DATABASE_URL', None)
import app

assert app.APP_VERSION == '6.11.5'
root = os.path.join(os.path.dirname(__file__), '..')
html = open(os.path.join(root, 'static/index.html'), encoding='utf-8').read()
sw = open(os.path.join(root, 'static/sw.js'), encoding='utf-8').read()
assert 'AI 6.11.5' in html and 'football-offline-v6115' in sw

kickoff = datetime(2026, 12, 12, 20, 0, tzinfo=timezone.utc)


def finished_match(mid, days_ago, home, away, hg, ag):
    return {'id': mid,
            'utcDate': (kickoff - timedelta(days=days_ago)).isoformat(),
            'status': 'FINISHED', 'competition': {'name': 'Liga Test'},
            'homeTeam': {'name': home}, 'awayTeam': {'name': away},
            'score': {'fullTime': {'home': hg, 'away': ag}},
            'source': 'Rezultate salvate'}


finished = []
# Gazdele acasă: victorii; oaspeții în deplasare: înfrângeri; H2H real.
for i in range(5):
    finished.append(finished_match(100 + i, 3 + i * 7, 'Gazde FC',
                                   'Adversar', 3, 0))
    finished.append(finished_match(200 + i, 4 + i * 7, 'Adversar',
                                   'Oaspeți FC', 2, 0))
finished.append(finished_match(300, 40, 'Gazde FC', 'Oaspeți FC', 2, 1))
finished.append(finished_match(301, 90, 'Oaspeți FC', 'Gazde FC', 0, 1))
# Rezultat DUPĂ start: nu trebuie să intre în context (fără scurgere).
finished.append({'id': 999,
                 'utcDate': (kickoff + timedelta(days=1)).isoformat(),
                 'status': 'FINISHED', 'competition': {'name': 'Liga Test'},
                 'homeTeam': {'name': 'Gazde FC'},
                 'awayTeam': {'name': 'Oaspeți FC'},
                 'score': {'fullTime': {'home': 0, 'away': 5}},
                 'source': 'Rezultate salvate'})

app._all_finished_matches = lambda: finished
app._standings_rows_by_team = lambda: {
    app.free_sources.team_key(app, 'Gazde FC'):
        {'team': 'Gazde FC', 'position': 2, 'table_size': 18,
         'playedGames': 15, 'points': 34},
    app.free_sources.team_key(app, 'Oaspeți FC'):
        {'team': 'Oaspeți FC', 'position': 12, 'table_size': 18,
         'playedGames': 15, 'points': 17},
}
future = [{'utcDate': (kickoff + timedelta(days=2)).isoformat(),
           'homeTeam': {'name': 'Gazde FC'},
           'awayTeam': {'name': 'Altul'}}]
# Programul viitor + ClubElo din cache, fără rețea.
_orig_db = app.db


class _FakeCon:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=()):
        class R(list):
            def fetchall(self):
                return list(self)
        if 'saved_matches' in sql:
            import json
            return R([{'payload': json.dumps(m)} for m in future])
        return R([])


app.db = lambda: _FakeCon()
app.cache_read_stale = lambda key: {
    'date': '2026-12-12',
    'ratings': {
        app.free_sources.team_key(app, 'Gazde FC'):
            {'team': 'Gazde FC', 'elo': 1750},
        app.free_sources.team_key(app, 'Oaspeți FC'):
            {'team': 'Oaspeți FC', 'elo': 1550},
    }}

# Pronostic salvat, meci început, context gol vechi (exact poza).
p = {'match_id': 42, 'kickoff': kickoff.isoformat(),
     'home_team': 'Gazde FC', 'away_team': 'Oaspeți FC',
     'competition': 'Liga Test', 'market': 'Home goals',
     'selection': 'Home Over 0.5', 'probability': 0.894,
     'scenario_min': 0.85, 'status': 'PENDING', 'factor_context': {}}
app.attach_cached_signals([p])
by = {f['key']: f for f in p['factors']}
for key in ('forma_acasa_deplasare', 'motivatie', 'ofensiva_defensiva',
            'program', 'h2h', 'oboseala', 'clubelo', 'alte_riscuri'):
    assert by[key]['has_data'], (key, by[key])
    assert by[key]['source'] != 'fără date', by[key]
assert by['forma_acasa_deplasare']['effect_pp'] > 0, by['forma_acasa_deplasare']
assert by['motivatie']['effect_pp'] > 0, by['motivatie']
assert by['clubelo']['effect_pp'] > 0, by['clubelo']
assert by['h2h']['detail'].startswith('2 întâlniri'), by['h2h']
assert p['factors_total_pp'] != 0.0, p['factors']
assert abs(p['factors_total_pp']) <= 3.0
# Fără scurgere: eșantionul nu include meciul de după start.
assert p['factor_context']['sample'] == [7, 7], p['factor_context']['sample']
print('PASS factori din date salvate la meci început, context gol recalculat')

# Fără date reale: rămâne neutru marcat, nimic inventat.
q = {'match_id': 43, 'kickoff': kickoff.isoformat(),
     'home_team': 'Necunoscut A', 'away_team': 'Necunoscut B',
     'competition': 'Liga Test', 'market': 'Home goals',
     'selection': 'Home Over 0.5', 'probability': 0.89,
     'scenario_min': 0.85, 'status': 'PENDING'}
app.attach_cached_signals([q])
assert all(not f['has_data'] for f in q['factors']), q['factors']
assert q['factors_total_pp'] == 0.0
print('PASS fără date reale = neutru marcat, nimic inventat')

# Căile de afișare atașează contextul (nu doar candidații biletului).
src = open(os.path.join(root, 'app.py'), encoding='utf-8').read()
assert 'return attach_cached_signals(result)' in src
assert "attach_cached_signals(t['selections'])" in src
assert 'attach_cached_signals(items)' in src
assert 'attach_cached_signals(variants)' in src
assert 'attach_cached_signals(predictions)' in src
assert 'attach_cached_signals(_attach_items)' in src
print('PASS pronosticuri/bilet/euro/istoric/arhivă atașează factorii')
print('TOATE TESTELE 6.11.5 AU TRECUT')
