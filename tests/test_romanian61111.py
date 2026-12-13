# 6.11.11: niciun cod tehnic englez pe ecran + versiune sincronizata
# + biletul 2026-12-13 seed insert-only.
import re, sqlite3, sys
sys.path.insert(0, '.')
html = open('static/index.html').read()
app = open('app.py').read()
sw = open('static/sw.js').read()

# versiune peste tot
assert 'APP_VERSION = "6.11.11"' in app
assert 'FOOTBALL INTELLIGENCE AI · 6.11.11' in html and 'AI 6.11.11' in html
assert '· 6.11.9' not in html and 'AI 6.11.9' not in html
assert 'v61111' in sw

# traduceri client pentru codurile din istoric / stari / tari
for ro in ['Gazdele marchează', 'Oaspeții marchează', 'Peste 1,5 goluri',
           "'Netherlands':'Olanda'", "'Italy':'Italia'", 'statusRo',
           'countryLabel(m.competition?.area?.name']:
    assert ro in html, ro
# niciun fallback brut de stare / cheie schedule_statuses / tara pitch
assert 'cxStatuses[m.status]||m.status' not in html
assert 'cxStatuses[l.status]||l.status' not in html
assert "schedule_statuses).map(([k,v])=>statusRo(k)" in html
assert 'esc(l.country_code)' not in html and '[l.name,l.country_code' not in html
assert 'esc(p.market_ro||marketLabel(p))' not in html

# traduceri server
import importlib.util
spec = importlib.util.spec_from_file_location('app61111', 'app.py')
# nu importam tot app-ul (efecte la pornire); extragem functia _market_ro
src = app[app.index('_MARKET_RO = {'):app.index('def _saved_archive_sync')]
ns = {}
exec(src, ns)
mr = ns['_market_ro']
cases = {
    ('AWAY_TEAM_TOTAL', 'OVER_0.5'): 'Oaspeții marchează',
    ('HOME_TEAM_TOTAL', 'OVER_0.5'): 'Gazdele marchează',
    ('TOTAL_GOALS', 'OVER_1.5'): 'Peste 1,5 goluri',
    ('OVER_UNDER', 'OVER_1.5'): 'Peste 1,5 goluri',
    ('Home goals', 'Home Over 0.5'): 'Gazdele marchează',
    ('Over/Under', 'Over 1.5'): 'Peste 1,5 goluri',
    ('HOME_TEAM_TOTAL', None): 'Goluri gazde',
    ('AWAY_TEAM_TOTAL', None): 'Goluri oaspeți',
}
for (m, s), want in cases.items():
    got = mr(m, s)
    assert got == want, (m, s, got)
    for raw in ['AWAY_TEAM_TOTAL', 'HOME_TEAM_TOTAL', 'OVER_UNDER', 'OVER_']:
        assert raw not in got

# seed bilet azi: insert-only, 5 selectii exacte, fara cote inventate
assert 'ON CONFLICT(local_date) DO NOTHING' in app
for mid in ['558805', '558495', '558803', '558801', '564780']:
    assert mid in app, mid
seed = app[app.index('_today=['):app.index('# Cache permanent')]
assert '"odds":None' in seed and 'ESTIMATIV_FARA_COTA_REALA' in seed
assert 'DO UPDATE' not in seed.split('_tsels')[1]
print('ok')
