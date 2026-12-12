"""Teste 6.11.3: text încadrat pe mobil + formă ultimele 5 meciuri.

Din poza utilizatorului: în Analiză avansată textul era tăiat la
dreapta (titlu meci, tabel Probabilități salvate, surse) și forma
arăta 10 insigne V/E/Î cu sinteză pe 10 meciuri. Acum forma
afișată (insigne, sinteză, acasă/deplasare, medii) e pe ultimele
5, iar CSS-ul împiedică depășirea orizontală a cardurilor.
Modelul intern de predicție nu se schimbă.
"""
import json, os, subprocess, sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ.pop('DATABASE_URL', None)
import app

assert app.APP_VERSION == '6.11.3'
root = os.path.join(os.path.dirname(__file__), '..')
html = open(os.path.join(root, 'static/index.html'), encoding='utf-8').read()
sw = open(os.path.join(root, 'static/sw.js'), encoding='utf-8').read()
assert 'AI 6.11.3' in html and 'football-offline-v6113' in sw

# --- CSS anti-tăiere ---
for needle in ('grid-template-columns:minmax(0,1fr)',
               '.stack>*,.panel>*,.context-card>*',
               'overflow-wrap:anywhere',
               '.analysis-table,.context-table{table-layout:fixed',
               'white-space:normal',
               '.table-scroll,.context-scroll,.standings-table-scroll'):
    assert needle in html, needle
print('PASS CSS: grid minmax(0,1fr), text rupt pe rânduri, tabele fixe')

# --- Backend: forma salvată pe ultimele 5 ---
cutoff = datetime(2026, 12, 12, 22, 0, tzinfo=timezone.utc)
finished = []
for i in range(12):  # 12 rezultate, cel mai recent primul după sortare
    day = cutoff - timedelta(days=i + 1)
    home = i % 2 == 0
    finished.append({
        'id': 100 + i, 'utcDate': day.isoformat(), 'status': 'FINISHED',
        'competition': {'name': 'Eredivisie'},
        'homeTeam': {'name': 'SC Heerenveen' if home else 'Adversar'},
        'awayTeam': {'name': 'Adversar' if home else 'SC Heerenveen'},
        'score': {'fullTime': {'home': 2 if home else 0,
                               'away': 0 if home else 1}},
        'source': 'football-data.co.uk'})
block = app._saved_team_block(finished, 'SC Heerenveen', cutoff, 5)
assert len(block['games']) == 5, block
assert block['summary']['n'] == 5, block['summary']
assert block['home']['n'] + block['away']['n'] == 5, block
assert block['sample'] == 5
print('PASS backend: bloc formă = 5 meciuri, sinteză + acasă/deplasare pe 5')

# Fallback din analiza salvată: fereastra de 5, nu cea de 10
analysis_team = {'windows': {'5': {'n': 5, 'wins': 4, 'draws': 1,
                                   'losses': 0, 'gf': 2.4, 'ga': 0.6},
                             '10': {'n': 10, 'wins': 8, 'draws': 1,
                                    'losses': 1, 'gf': 2.4, 'ga': 1.0}},
                 'form': 'VVVVVVVVÎV'}
fb = app._saved_team_block([], 'SC Heerenveen', cutoff, 5, analysis_team)
assert fb['summary']['n'] == 5 and fb['summary']['won'] == 4, fb
assert len(fb['form']) == 5, fb['form']
print('PASS fallback analiză: fereastră 5 + formă tăiată la 5')

# Limitele din cod: avansat + context salvat formă/H2H = 5, statistici = 10
src = open(os.path.join(root, 'app.py'), encoding='utf-8').read()
assert '_saved_team_block(finished, home, cutoff, 5,' in src
assert "_saved_team_block(finished, away, cutoff, 5," in src
assert "limit = 5 if view in ('form', 'h2h') else 10" in src
assert "item['h2h'] = direct[:5]" in src
print('PASS limite: formă/H2H 5, statistici comparative rămân 10')

# --- Frontend: payload vechi cu 10 -> afișare 5 ---
lines = html.splitlines()
def fn(name):
    for line in lines:
        if line.startswith(f'function {name}('):
            return line
    raise AssertionError(name)

js = """
const esc=s=>String(s??'');
const pct=p=>p==null?'—':(Number(p)*100).toFixed(1)+'%';
const badgeSpan=()=>'';
const dateText=s=>s||'';
""" + '\n'.join(fn(n) for n in
                ('cxNumber', 'cxAverage', 'cxScore', 'cxBadge', 'cxBalance',
                 'cxGames', 'cxSummaryFromGames', 'cxLast5', 'cxFormTeam',
                 'cxCompare')) + """
const games=Array.from({length:10},(_,i)=>({date:'2026-12-01',
 competition:'Eredivisie',venue:i%2?'Deplasare':'Acasă',
 home:'SC Heerenveen',away:'Go Ahead Eagles',home_goals:2,away_goals:0,
 gf:2,ga:0,result:i===7?'Î':'V'}));
const team={team:'SC Heerenveen',games,source:'football-data.co.uk',
 summary:{n:10,won:8,draw:1,lost:1,gf:24,ga:10},
 home:{n:5,won:4,draw:1,lost:0,gf:12,ga:4},
 away:{n:5,won:4,draw:0,lost:1,gf:12,ga:6}};
console.log(JSON.stringify({form:cxFormTeam(team),
 compare:cxCompare([team,team],5)}));
"""
out = subprocess.run(['node', '-e', js], capture_output=True, text=True,
                     timeout=30)
assert out.returncode == 0, out.stderr
d = json.loads(out.stdout)
strip=d['form'].split('</div>')[0]
assert strip.count('class="form-badge') == 5, d['form']
assert d['form'].count('class="context-game"') == 5, d['form']
assert '5 meciuri' in d['form'] and '10 meciuri' not in d['form'], d['form']
assert 'eșantion: SC Heerenveen 5 meciuri' in d['compare'], d['compare']
print('PASS frontend: payload vechi de 10 afișat pe ultimele 5')
print('TOATE TESTELE 6.11.3 AU TRECUT')
