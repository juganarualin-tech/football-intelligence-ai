import os
os.environ.setdefault('DB_PATH', '/tmp/football-test-espn.db')
import app
import free_sources

# 6.11.27: ESPN ligi gratuit, fără cheie, implicit activ.
assert app.APP_VERSION == '6.11.27'
assert free_sources.configured(app)['espn_configured'] is True
ev = {'id': '123', 'date': '2026-12-21T20:00Z', 'competitions': [{
    'date': '2026-12-21T20:00Z',
    'status': {'type': {'name': 'STATUS_SCHEDULED', 'state': 'pre',
                        'completed': False}},
    'competitors': [
        {'homeAway': 'home', 'id': '1',
         'team': {'displayName': 'Chelsea'}},
        {'homeAway': 'away', 'id': '2',
         'team': {'displayName': 'Aston Villa'}}]}]}
row = free_sources.parse_espn_event(app, 'eng.1', ev)
assert row['espn_league'] == 'Premier League' and row['cup'] is None
match = app.highlightly_schedule_match(row)
assert match['competition']['type'] == 'LEAGUE'
assert match['competition']['code'] == 'ESPN_ENG_1'
assert match['status'] == 'TIMED'
print('espn leagues 6.11.27 ok')
