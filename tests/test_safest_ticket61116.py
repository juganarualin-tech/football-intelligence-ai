# 6.11.16: biletul zilei = cele mai sigure selecții, procente calibrate mari întâi.
import os, sys, tempfile
from datetime import datetime, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
import app
assert app.APP_VERSION == '6.11.16'
assert app.TICKET_MIN_PROBABILITY >= 0.82 and app.TICKET_MIN_STRESS >= 0.76

def cand(mid, prob, stress, selection='Over 1.5', odds=None):
    return {'match_id': mid, 'kickoff': '2026-12-14T20:00:00+00:00',
            'home_team': f'H{mid}', 'away_team': f'A{mid}', 'competition': 'L',
            'market': 'Over/Under', 'selection': selection,
            'probability': prob, 'scenario_min': stress, 'odds': odds}

# Procentul calibrat mare câștigă chiar cu piață mai grea și cotă mică;
# aceeași partidă nu intră de două ori.
pool = [cand(1, 0.89, 0.88, 'Over 1.5', 2.0),
        cand(2, 0.90, 0.84, 'Over 2.5', 1.05),
        cand(2, 0.91, 0.89, 'Over 1.5', 1.03),
        cand(3, 0.88, 0.86, 'Under 3.5', 1.10)]
chosen = app._ticket_selection_set(pool)
assert [p['match_id'] for p in chosen] == [2, 1, 3], chosen
assert [p['probability'] for p in chosen] == [0.91, 0.89, 0.88]

# Un candidat MEDIUM (84,9% nominal) dar eligibil strict nu mai e omis.
app.init_db()
now = datetime.now(timezone.utc)
day, start, end = app.day_bounds(now)
kick = (now + (end - now) / 2).isoformat()
with app.db() as con:
    con.execute('DELETE FROM predictions')
    con.execute("""INSERT INTO predictions(match_id,kickoff,home_team,away_team,competition,
                   market,selection,probability,confidence,rationale,source_updated,
                   status,created_at,model_version) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (777, kick, 'H777', 'A777', 'L', 'Over/Under', 'Over 1.5', 0.849,
                 'MEDIUM', 'minim în scenariile testate 83.0%', now.isoformat(),
                 'PENDING', now.isoformat(), app.MODEL_VERSION))
    rows = app.regular_ticket_candidates(con, day, start, end, now)
assert len(rows) == 1 and rows[0]['eligible'] is True, rows
print('safest_ticket61116 ok')
