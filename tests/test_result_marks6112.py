"""Teste 6.11.2: marcaje mari ✓ verde / ✕ roșu la selecții.

La cererea utilizatorului (poză cu X roșu mare și ✓ verde mare),
selecțiile Corect arată un ✓ verde mare, cele Greșit un ✕ roșu mare,
lângă statut/scor, în Biletul zilei, Pronosticuri și Istoric.
În așteptare rămâne fără marcaj. Randare reală prin node.
"""
import json, os, subprocess, sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ.pop('DATABASE_URL', None)
import app

assert app.APP_VERSION == '6.11.2'
root = os.path.join(os.path.dirname(__file__), '..')
html = open(os.path.join(root, 'static/index.html'), encoding='utf-8').read()
sw = open(os.path.join(root, 'static/sw.js'), encoding='utf-8').read()
assert 'AI 6.11.2' in html and 'football-offline-v6112' in sw
# CSS: marcaj mare, culori clare, mobil fără depășire
assert '.result-mark{' in html and 'width:36px' in html
assert '.result-mark.won{color:#35e065' in html
assert '.result-mark.lost{color:#ff4038' in html
assert '@media(max-width:640px){.result-mark{width:34px' in html
# toate locurile cerute folosesc marcajul
for needle in ('resultStatus(p.status,p.actual_result)',   # bilet + bilet istoric
               'resultStatus(v.status,v.actual_result)',   # pronosticuri Europa/variante istoric
               'resultStatus(x.status,x.actual_result)',   # pronosticuri selective
               'resultMark(p.status)'):                    # istoric + arhivă + detalii bilet
    assert needle in html, needle

lines = html.splitlines()
def fn(name):
    for line in lines:
        if line.startswith(f'function {name}('):
            return line
    raise AssertionError(name)

js = """
const esc=s=>String(s??'');
const pct=p=>p==null?'—':(Number(p)*100).toFixed(1)+'%';
const width=p=>Math.max(0,Math.min(100,Number(p)*100||0));
const marketLabel=p=>p.selection;
const badgeSpan=()=>'';
const dateText=s=>s||'';
const lineupRiskHtml=()=>'';
const weatherHtml=()=>'';
const fatigueHtml=()=>'';
const clvHtml=()=>'';
""" + '\n'.join(fn(n) for n in
                 ('factorsHtml', 'selDetails', 'resultMark', 'resultStatus',
                  'ticketProbLine', 'ticketCard', 'optionLine')) + """
const base={competition:'Premier League',kickoff:'2026-12-12T19:30:00',
 model_version:'4.4.0',home_team:'Manchester City FC',away_team:'Chelsea FC',
 selection:'Gazdele marchează',probability:0.90,calibrated_probability:0.889,
 odds:null,fair_odds:1.12};
const won={...base,status:'WON',actual_result:'3-3'};
const lost={...base,selection:'Oaspeții marchează',status:'LOST',actual_result:'1-0'};
const pending={...base,selection:'Peste 1,5 goluri',status:'PENDING'};
const ticket={local_date:'2026-12-12',status:'LOST',
 created_at:'2026-12-12T11:46:00',calibrated_probability_product:0.637,
 selections:[won,lost,pending]};
console.log(JSON.stringify({
 card:ticketCard(ticket),
 optionWon:optionLine(won), optionLost:optionLine(lost),
 optionPending:optionLine(pending),
 markWon:resultMark('WON'), markLost:resultMark('LOST'),
 markPending:resultMark('PENDING'), markNone:resultMark(undefined)}));
"""
out = subprocess.run(['node', '-e', js], capture_output=True, text=True,
                     timeout=30)
assert out.returncode == 0, out.stderr
d = json.loads(out.stdout)

assert d['markWon'] == '<span class="result-mark won" aria-hidden="true">✓</span>'
assert d['markLost'] == '<span class="result-mark lost" aria-hidden="true">✕</span>'
assert d['markPending'] == '' and d['markNone'] == ''

card = d['card']
# bilet: câte un marcaj mare per selecție evaluată (+ unul în detalii), niciunul la pending
assert card.count('class="result-mark won"') == 2, card  # linie + detalii
assert card.count('class="result-mark lost"') == 2, card
assert 'Corect · 3-3' in card and 'Greșit · 1-0' in card
assert 'În așteptare' in card
# procentul și dunga verde rămân neacoperite, câte una per selecție
assert card.count('class="prob"') == 3 and card.count('class="track"') == 3
assert '88.9%' in card

assert 'class="result-mark won"' in d['optionWon'] and 'Corect · 3-3' in d['optionWon']
assert 'class="result-mark lost"' in d['optionLost'] and 'Greșit · 1-0' in d['optionLost']
assert 'result-mark' not in d['optionPending'] and 'În așteptare' in d['optionPending']
print('PASS marcaje: ✓ verde mare Corect, ✕ roșu mare Greșit, fără marcaj în așteptare')
print('TOATE TESTELE 6.11.2 AU TRECUT')
