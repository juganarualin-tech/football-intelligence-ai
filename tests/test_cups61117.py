# 6.11.19: cupele importante intră în program/pronosticuri/bilet.
import asyncio, os, sys, tempfile
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
for var in ('FOOTBALL_DATA_TOKEN', 'API_FOOTBALL_KEY', 'PITCHAPI_KEY',
            'ODDS_API_KEY'):
    os.environ.pop(var, None)
os.environ['HIGHLIGHTLY_API_KEY'] = 'test-key'
import app
import free_sources as fs

assert app.APP_VERSION == '6.11.19'
html = open(os.path.join(os.path.dirname(__file__), '..',
                         'static', 'index.html')).read()
assert 'AI 6.11.19' in html and 'cupele importante prin ESPN gratuit' in html

# Clasificator strict: cupe importante da, minore/tineret/feminin nu.
assert fs.important_cup('FA Cup', 'England')['fdco_league'] == 'Premier League'
assert fs.important_cup('Copa del Rey', 'Spain')['fdco_league'] == 'La Liga'
assert fs.important_cup('DFB Pokal', 'Germany')['fdco_league'] == 'Bundesliga'
assert fs.important_cup('Coppa Italia', 'Italy')['fdco_league'] == 'Serie A'
assert fs.important_cup('Coupe de France', 'France')['fdco_league'] == 'Ligue 1'
assert fs.important_cup('Cupa României', 'Romania') is not None
assert fs.important_cup('Champions League', 'Europe') is not None
assert fs.important_cup('FA Youth Cup', 'England') is None
assert fs.important_cup("Women's FA Cup", 'England') is None
assert fs.important_cup('Cup', None) is None  # generic fără țară
assert fs.important_cup('Cup', 'Romania') is not None
assert fs.important_cup('Premier League', 'England') is None
assert fs.important_cup('EFL Trophy', 'England') is None

# Parsare + conversie program: ID sintetic stabil, scor doar regulamentar.
kick = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
raw = {'id': 4242, 'date': kick, 'round': 'Quarter-finals',
       'homeTeam': {'id': 11, 'name': 'Arsenal'},
       'awayTeam': {'id': 22, 'name': 'Chelsea'},
       'league': {'id': 99, 'name': 'EFL Cup', 'season': 2026},
       'country': {'name': 'England', 'code': 'ENG'},
       'state': {'description': 'Not started',
                 'score': {'current': ''}}}
parsed = fs.parse_highlightly_match(app, raw)
assert parsed['league_id'] == 99 and parsed['country'] == 'England'
match = app.highlightly_schedule_match(
    {**parsed, 'cup': fs.important_cup('EFL Cup', 'England')})
assert match['status'] == 'TIMED' and match['id'] < -10**12
assert match['competition']['type'] == 'CUP'
assert match['competition']['code'] == 'HL_CUP_99'
assert app.important_cup_match(match)['fdco_league'] == 'Premier League'
pen = app.highlightly_schedule_match({**parsed, 'state':
    'Finished after penalties', 'finished': False,
    'finished_extra': True, 'score': [5, 4],
    'cup': fs.important_cup('EFL Cup', 'England')})
assert pen['score']['fullTime'] == {}, pen  # penalty != 90 minute

# Preluare Highlightly: filtrează doar cupe importante, cache 3h.
app.init_db()
calls = []
async def fake_json(url, params=None, headers=None, timeout=6):
    calls.append(params)
    return {'data': [raw, {**raw, 'id': 7,
                           'league': {'id': 1, 'name': 'Premier League'}}],
            'pagination': {'total': 2}}
fs._http_json = fake_json
rows, meta = asyncio.run(fs.highlightly_cup_matches(
    app, app.day_bounds()[0]))
assert len(rows) == 1 and rows[0]['league'] == 'EFL Cup', rows
assert meta['complete'] and meta['returned'] == 2
rows2, meta2 = asyncio.run(fs.highlightly_cup_matches(
    app, app.day_bounds()[0]))
assert len(calls) == 1 and meta2.get('cached'), (calls, meta2)

# Model de cupă: istoric ligă internă suficient -> pronosticuri admise;
# fără istoric -> niciun pronostic inventat.
now = datetime.now(timezone.utc)
teams = ['Arsenal', 'Chelsea', 'Liverpool', 'Man City', 'Tottenham',
         'Newcastle', 'Brighton', 'West Ham', 'Everton', 'Fulham']
results = []
day = now - timedelta(days=180)
for round_no in range(24):
    for i in range(0, 10, 2):
        home, away = teams[(i + round_no) % 10], teams[(i + 1 + round_no) % 10]
        results.append({'date': (day + timedelta(days=round_no * 7)).date()
                        .isoformat(), 'home': home, 'away': away,
                        'home_goals': 3 if home == 'Arsenal' else 1,
                        'away_goals': 0 if away == 'Chelsea' else 1,
                        'competition': 'Premier League'})
fs.fdco_results = lambda a: results
info = fs.important_cup('EFL Cup', 'England')
model_match, games, fit, recent_fit, label = app._cup_history(
    match, info, now)
assert len(games) >= 100 and fit and recent_fit, (len(games), label)
reasons = []
picks = app.choose_picks(model_match, games, fit, recent_fit=recent_fit,
                         rejection=reasons, cup=True, history_label=label)
assert picks and len(picks) <= 5, (picks, reasons)
assert all(p['probability'] >= 0.70 for p in picks)
assert 'Cupă importantă' in picks[0]['rationale']
# Același meci fără flag cup rămâne exclus (protecție veche intactă).
assert app.choose_picks(model_match, games, fit,
                        recent_fit=recent_fit) == []
# Cupă fără ligă mapată (România): afișată, fără rating inventat.
ro = app.highlightly_schedule_match({**parsed, 'league': 'Cupa României',
    'country': 'Romania',
    'cup': fs.important_cup('Cupa României', 'Romania')})
assert app._cup_history(ro, fs.important_cup('Cupa României', 'Romania'),
                        now)[1] == []

# ESPN gratuit (6.11.19): parsare eveniment + meci în program.
espn_event = {
    'id': '401938086', 'date': '2026-12-15T20:00Z',
    'competitions': [{
        'altGameNote': 'Carabao Cup, Quarterfinals',
        'status': {'type': {'name': 'STATUS_SCHEDULED', 'state': 'pre',
                            'completed': False}},
        'competitors': [
            {'id': '382', 'homeAway': 'home', 'score': '0',
             'team': {'displayName': 'Manchester City'}},
            {'id': '387', 'homeAway': 'away', 'score': '0',
             'team': {'displayName': 'Bradford City'}}]}]}
espn_row = fs.parse_espn_event(app, 'eng.league_cup', espn_event)
assert espn_row and espn_row['league'] == 'EFL Cup'
assert espn_row['cup']['fdco_league'] == 'Premier League'
espn_match = app.highlightly_schedule_match(espn_row)
assert espn_match['source'] == 'ESPN'
assert espn_match['competition']['code'] == 'ESPN_CUP_ENG_LEAGUE_CUP'
assert app.important_cup_match(espn_match)
# Aliasuri nume: Bradford City (ESPN) = Bradford (football-data.co.uk).
assert fs.team_key(app, 'Bradford City') == fs.team_key(app, 'Bradford')
assert fs.team_key(app, 'Real Zaragoza') == fs.team_key(app, 'Zaragoza')
# Piramidă: diviziile inferioare sunt în istoric și în etichetă.
assert ('League One', 3) in fs.FDCO_PYRAMID['England']
assert 'League Two' in fs.FDCO_LEAGUES.values()


# Integrare: programul zilei poate veni doar din cupe Highlightly când
# ligile nu joacă, iar refresh-ul salvează pronosticuri de cupă.
async def fake_cups(a, day):
    return [{**parsed, 'cup': info}], {'returned': 400, 'pages': 4,
                                       'complete': True,
                                       'configured': True}
fs.highlightly_cup_matches = fake_cups
async def fake_espn(a, day):
    return [], {'returned': 0, 'cups': 0, 'complete': True, 'failures': 0}
fs.espn_cup_matches = fake_espn
app.FD_TOKEN = ''
app.AF_TOKEN = ''
app.pitch.KEY = ''
today, start, end = app.day_bounds()
schedule = asyncio.run(app.combined_schedule(today, start, end))
assert len(schedule['matches']) == 1, schedule
assert schedule['matches'][0]['competition']['name'] == 'EFL Cup'
assert schedule['source_counts']['Highlightly cupe']['in_day'] == 1

async def fake_schedule(*a, **k):
    return schedule
async def fake_euro(*a, **k):
    return {'new': 0, 'insufficient': 0, 'notices': [], 'already_saved': 0}
async def fake_collect(_app):
    return None
import ticket_odds
app.combined_schedule = fake_schedule
app.euro_model.generate = fake_euro
ticket_odds.collect = fake_collect
result = asyncio.run(app.refresh())
assert result['ok'] and result['new_predictions'] >= 1, result
with app.db() as con:
    saved = con.execute(
        "SELECT competition, COUNT(*) n FROM predictions "
        "WHERE match_id=? GROUP BY competition",
        (match['id'],)).fetchone()
assert saved and saved['competition'] == 'EFL Cup' and saved['n'] >= 1, saved

print('cups61117 ok')
