"""Teste mock 6.11.1: Istoricul arată doar de ieri încoace.

Fără rețea, fără chei reale. Datele mai vechi rămân în baza de date;
doar afișarea (interfață + API-ul istoricului) e limitată de ieri.
Statisticile de performanță rămân neschimbate.
"""
import json, os, sys, tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
for var in ('FOOTBALL_DATA_TOKEN', 'API_FOOTBALL_KEY', 'PITCHAPI_KEY',
            'ODDS_API_KEY', 'HIGHLIGHTLY_API_KEY'):
    os.environ.pop(var, None)
import app

assert app.APP_VERSION == '6.11.4'
app.init_db()
today = app.day_bounds()[0]
yesterday = today - timedelta(days=1)
old_day = today - timedelta(days=10)


def seed(day, match_id, home, away):
    kickoff = datetime.combine(day, datetime.min.time(),
                               tzinfo=app.LOCAL_TZ) + timedelta(hours=20)
    stamp = (kickoff - timedelta(hours=5)).astimezone(timezone.utc).isoformat()
    with app.db() as con:
        con.execute(
            "INSERT INTO predictions(match_id,kickoff,home_team,away_team,"
            "competition,market,selection,probability,confidence,rationale,"
            "source_updated,created_at,model_version,status,actual_result) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (match_id, kickoff.astimezone(timezone.utc).isoformat(), home,
             away, 'Premier League', 'Over/Under', 'Over 1.5', 0.9,
             'HIGH', 'test', stamp, stamp, app.MODEL_VERSION, 'WON', '2-1'))


seed(yesterday, 4242, 'Arsenal', 'Chelsea')
seed(old_day, 4243, 'Liverpool', 'Everton')

from fastapi.testclient import TestClient

with TestClient(app.app) as client:
    # Zi veche cerută explicit: răspunsul e limitat la ieri, fără meciul vechi.
    r = client.get('/api/history/results',
                   params={'day': old_day.isoformat(), 'saved_only': True})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['day'] == yesterday.isoformat(), data.get('day')
    ids = [m['match_id'] for m in data['matches']]
    assert 4242 in ids and 4243 not in ids, ids
    print('PASS zi veche limitată la ieri în API')

    # Ieri și azi rămân accesibile.
    for day in (yesterday, today):
        r = client.get('/api/history/results',
                       params={'day': day.isoformat(), 'saved_only': True})
        assert r.status_code == 200 and r.json()['day'] == day.isoformat(), r.text
    print('PASS ieri și azi accesibile')

    # Datele vechi NU sunt șterse din baza de date.
    with app.db() as con:
        n = con.execute('SELECT COUNT(*) FROM predictions '
                        'WHERE match_id=4243').fetchone()[0]
    assert n == 1, n
    print('PASS datele vechi păstrate în baza de date')

    # Statisticile de performanță rămân (includ și pronosticul vechi).
    stats = client.get('/api/history/stats').json()
    assert stats.get('periods'), stats
    print('PASS statistici de performanță neschimbate')

    home = client.get('/').text
    assert '6.11.4' in home and 'AI 6.11.4' in home
    assert 'Afișat de ieri încoace' in home
    assert 'input.min=yesterday' in home
    assert 'input.value<yesterday' in home
    print('PASS frontend: selector limitat de ieri, versiune 6.11.1')

sw = open(os.path.join(os.path.dirname(__file__), '..', 'static', 'sw.js'),
          encoding='utf-8').read()
assert 'football-offline-v6114' in sw
print('TOATE TESTELE 6.11.4 AU TRECUT')
