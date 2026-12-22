# 6.11.36: instanta noua (SQLite gol) afiseaza meciurile zilei,
# pronosticurile, biletul zilei si istoricul evaluat, fara refresh.
import os, tempfile
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
import app
app.init_db()
with app.db() as con:
    preds = con.execute("SELECT COUNT(*) c FROM predictions").fetchone()['c']
    today = con.execute(
        "SELECT COUNT(*) c FROM predictions WHERE kickoff LIKE '2026-12-22%'"
    ).fetchone()['c']
    tickets = {r['local_date'] for r in con.execute(
        "SELECT local_date FROM daily_tickets")}
    matches = con.execute(
        "SELECT COUNT(*) c FROM saved_matches WHERE local_date='2026-12-22'"
    ).fetchone()['c']
    won18 = con.execute(
        "SELECT COUNT(*) c FROM predictions WHERE kickoff LIKE '2026-12-18%'"
        " AND status='WON'").fetchone()['c']
assert app.APP_VERSION == '6.11.36'
assert today == 5, today
assert matches == 4, matches
assert won18 == 2, won18
assert {'2026-12-12','2026-12-13','2026-12-14','2026-12-15',
        '2026-12-17','2026-12-18','2026-12-22'} <= tickets, tickets
# idempotent: a doua initializare nu dubleaza
app.init_db()
with app.db() as con:
    assert con.execute("SELECT COUNT(*) c FROM predictions").fetchone()['c'] == preds
print('coldstart61136 ok', preds, sorted(tickets))
