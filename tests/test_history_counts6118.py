"""6.11.8: ieri 12.12 counts nu mai sunt 0 (seed salvat înainte de meci)."""
import os, sys, tempfile
from datetime import date, datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['DB_PATH'] = tempfile.mktemp(suffix='.db')
os.environ.pop('DATABASE_URL', None)
for v in ('FOOTBALL_DATA_TOKEN','API_FOOTBALL_KEY','PITCHAPI_KEY','ODDS_API_KEY','HIGHLIGHTLY_API_KEY'):
    os.environ.pop(v, None)
import app
assert app.APP_VERSION == '6.11.8'
app.init_db(); app.init_db()  # idempotent
# simulează rândul vechi stricat (source=created=kickoff) apoi reseed repară
with app.db() as con:
    con.execute("UPDATE predictions SET source_updated=kickoff, created_at=kickoff WHERE match_id=564779")
    app.seed_known_history(con)
    r = con.execute("SELECT source_updated,created_at,kickoff,status FROM predictions WHERE match_id=564779").fetchone()
assert r['source_updated'] < r['kickoff'] and r['created_at'] < r['kickoff'], dict(r)
sel = date(2026,12,12)
_, start, end = app.day_bounds(datetime.combine(sel, datetime.min.time(), tzinfo=app.LOCAL_TZ))
payload = app._history_saved_payload(sel, start, end, ['test'], [])
s = payload['summary']
print('summary', {k:s[k] for k in ('matches','predictions_total','won','lost','pending','ticket_status')})
assert s['won'] == 4 and s['lost'] == 1 and s['pending'] == 0, s
assert s['ticket_status'] == 'LOST'
picks = [p for m in payload['matches'] for p in m['predictions']]
assert len(picks) == 5, picks
# payload vechi inconsistent -> needs rebuild
old = {'_payload_version':'6.11.8','matches':[],'summary':{'won':0,'lost':0,'pending':0,
       'ticket':{'selections':[{'status':'WON'}]}}}
assert app._payload_needs_rebuild('history:2026-12-12', old)
html = open(os.path.join(os.path.dirname(__file__),'..','static','index.html')).read()
assert 'useFallback' in html and '6.11.8' in html
print('OK test_history_counts6118')
