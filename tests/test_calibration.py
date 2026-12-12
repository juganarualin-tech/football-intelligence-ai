"""Teste mock 6.6.0: calibrare, praguri bilet, revizuire cu audit.

Rulare: .venv/bin/python tests/test_calibration.py
"""
import json, os, sys, tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
import calibration as cal
import free_sources as fs

# 1) Calibrare: corectează optimismul sub 85%, nu umflă peste, plafon 98,5%
assert cal.calibrated_probability(0.73) < 0.73
assert abs(cal.calibrated_probability(0.73) - 0.7019) < 0.001
assert cal.calibrated_probability(0.825) < 0.825
assert cal.calibrated_probability(0.87) == 0.87          # eșantion mic: fără umflare
assert cal.calibrated_probability(0.9867) <= 0.985
assert cal.calibrated_probability(0.999) <= 0.985
assert cal.calibrated_probability(None) is None
assert cal.calibrated_probability(1.5) is None
# monotonie
vals = [cal.calibrated_probability(x / 100) for x in range(55, 100)]
assert vals == sorted(vals), vals
print('PASS calibrare prudentă (shrinkage, asimetrică, plafon)')

# 2) Scor compozit: piață simplă > piață grea la egalitate; Elo; prudență; valoare
base = {'probability': 0.88, 'scenario_min': 0.82}
easy = cal.selection_score({**base, 'selection': 'Over 1.5'})
hard = cal.selection_score({**base, 'selection': 'Over 2.5'})
assert easy > hard
assert cal.selection_score({**base, 'selection': '1', 'clubelo_difference': 200}) > \
       cal.selection_score({**base, 'selection': '1', 'clubelo_difference': -200})
assert cal.selection_score({**base, 'selection': 'Over 1.5',
                            'highlightly_injuries': [{'player': 'X'}]}) < easy
assert cal.selection_score({**base, 'selection': 'Over 1.5', 'odds': 1.30}) > \
       cal.selection_score({**base, 'selection': 'Over 1.5', 'odds': 1.05})
assert cal.elo_adjustment('1', None) == 0.0
assert cal.caution_penalty({}) == 0.0
reasons = cal.selection_reasons({**base, 'selection': 'Over 1.5'})
assert any('calibrat' in r for r in reasons)
print('PASS scor compozit + motive')

# 3) Backtest praguri pe rânduri mock football-data.co.uk
rows = []
for i in range(100):
    # favorit clar câștigă 85% din timp la cotă implicită ~83%
    rows.append({'HomeTeam': 'A', 'AwayTeam': 'B',
                 'FTHG': 2 if i < 85 else 0, 'FTAG': 0 if i < 85 else 1,
                 'AvgCH': 1.10, 'AvgCD': 8.0, 'AvgCA': 14.0,
                 'AvgC>2.5': 2.0, 'AvgC<2.5': 2.0})
stats = fs.fdco_market_stats(rows)
bt = {r['threshold']: r for r in stats['threshold_backtest']}
assert bt[0.80]['n'] == 100 and abs(bt[0.80]['hit_rate'] - 0.85) < 1e-9, bt
assert bt[0.85]['n'] == 0
print('PASS backtest praguri fdco (mock):', stats['threshold_backtest'])

# 4) Aplicația: praguri stricte + revizuire unică înainte de start, cu audit
import app
assert app.APP_VERSION == '6.11.5'
assert app.TICKET_MIN_PROBABILITY >= 0.82 and app.TICKET_MIN_STRESS >= 0.76
# 0.81 nominal / 0.78 stress trecea vechiul prag, nu trece calibrat strict
assert not app.ticket_eligible({'probability': 0.81, 'scenario_min': 0.78})
assert app.ticket_eligible({'probability': 0.90, 'scenario_min': 0.85})

app.init_db()
now = datetime.now(timezone.utc)
day, start, end = app.day_bounds(now)
kick = (now + (end - now) / 2).isoformat()  # în aceeași zi locală, la orice oră

def seed_ticket(probs):
    sels = [{'id': f'p{i}', 'match_id': 1000 + i, 'kickoff': kick,
             'home_team': f'H{i}', 'away_team': f'A{i}', 'competition': 'L',
             'market': 'Over/Under', 'selection': 'Over 1.5',
             'probability': p, 'scenario_min': p - 0.06,
             'odds': None, 'bookmaker': None} for i, p in enumerate(probs)]
    with app.db() as con:
        con.execute('DELETE FROM daily_tickets')
        con.execute('INSERT INTO daily_tickets(local_date,created_at,selections) VALUES(?,?,?)',
                    (day.isoformat(), now.isoformat(), json.dumps(sels)))
    return sels

def seed_candidates(probs, offset=2000):
    with app.db() as con:
        con.execute('DELETE FROM predictions')
        for i, p in enumerate(probs):
            con.execute(
                """INSERT INTO predictions(match_id,kickoff,home_team,away_team,competition,
                   market,selection,probability,confidence,rationale,source_updated,
                   status,created_at,model_version)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (offset + i, kick, f'CH{i}', f'CA{i}', 'L', 'Over/Under', 'Over 1.5',
                 p, 'HIGH', f'minim în scenariile testate {(p-0.06)*100:.1f}%',
                 now.isoformat(), 'PENDING', now.isoformat(), app.MODEL_VERSION))

# Bilet slab (0.86) + candidați mult mai buni (0.95) -> revizuire cu audit
seed_ticket([0.86] * 5)
seed_candidates([0.95] * 6)
with app.db() as con:
    assert app.maybe_revise_ticket(con, day, start, end, now) is True
    row = con.execute('SELECT selections,revision FROM daily_tickets WHERE local_date=?',
                      (day.isoformat(),)).fetchone()
rev = json.loads(row['revision'])
assert len(rev['original_selections']) == 5 and rev['revised_at'] and rev['reason']
assert rev['new_combined_calibrated'] > rev['old_combined_calibrated'] + 0.015
assert all(p['probability'] == 0.95 for p in json.loads(row['selections']))
# A doua revizuire: interzisă
with app.db() as con:
    assert app.maybe_revise_ticket(con, day, start, end, now) is False
print('PASS revizuire unică înainte de start, cu audit')

# Selecțiile actuale sunt cele mai bune -> nimic nu se schimbă
seed_ticket([0.96] * 5)
seed_candidates([0.90] * 6)
with app.db() as con:
    assert app.maybe_revise_ticket(con, day, start, end, now) is False
    row = con.execute('SELECT revision FROM daily_tickets WHERE local_date=?',
                      (day.isoformat(),)).fetchone()
assert row['revision'] is None
print('PASS fără revizuire când biletul actual rămâne cel mai bun')

# După startul unui meci din bilet: interzisă
past = (now - timedelta(minutes=10)).isoformat()
sels = seed_ticket([0.86] * 5)
sels[0]['kickoff'] = past
with app.db() as con:
    con.execute('UPDATE daily_tickets SET selections=? WHERE local_date=?',
                (json.dumps(sels), day.isoformat()))
seed_candidates([0.95] * 6)
with app.db() as con:
    assert app.maybe_revise_ticket(con, day, start, end, now) is False
print('PASS fără revizuire după începerea unui meci din bilet')
print('TOATE TESTELE 6.6.0 AU TRECUT')
