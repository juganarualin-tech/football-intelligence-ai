"""Teste 6.11.1: selecțiile biletului ca pronosticurile.

Fiecare selecție din Biletul zilei și biletul din Istoric (același
ticketCard) arată procentul mare. Rubrica „Variante de bilet din
selecțiile existente” (Sigur/Echilibrat/Cotă mare) a fost eliminată
din interfață la cererea utilizatorului (6.11.1); backend-ul păstrează
datele în API pentru compatibilitate, dar UI-ul nu le afișează.
vizibil (.prob) și dunga verde de progres (.track) sub el, ca în
Pronosticuri, fără a pierde cota teoretică/reală, operatorul sau
semnalele. Randare reală a funcțiilor JS prin node, cu stub-uri.
"""
import json, os, subprocess, sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ.pop('DATABASE_URL', None)
import app

assert app.APP_VERSION == '6.11.5'
root = os.path.join(os.path.dirname(__file__), '..')
html = open(os.path.join(root, 'static/index.html'), encoding='utf-8').read()
sw = open(os.path.join(root, 'static/sw.js'), encoding='utf-8').read()
assert 'AI 6.11.5' in html and 'football-offline-v6115' in sw
assert '.ticket-selection-line .track{height:7px}' in html
assert '.ticket-selection-line .prob{font-size:21px}' in html
# 6.11.1: rubrica de variante nu mai există în frontend
assert 'ticketVariantsHtml' not in html
assert 'Variante de bilet din selecțiile existente' not in html
assert 'd.variants' not in html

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
const lineupRiskHtml=()=>'[lineup]';
const weatherHtml=()=>'[weather]';
const fatigueHtml=()=>'[fatigue]';
const clvHtml=()=>'';
""" + '\n'.join(fn(n) for n in
                 ('factorsHtml', 'selDetails', 'resultMark', 'resultStatus', 'ticketProbLine', 'ticketCard')) + """
const sel={competition:'Primera Division',kickoff:'2026-12-12T19:30:00',
 model_version:'4.4.0',home_team:'Málaga CF',away_team:'FC Barcelona',
 selection:'Oaspeții marchează',probability:0.987,
 calibrated_probability:0.986,calibrated_stress:0.95,status:'PENDING',
 odds:null,fair_odds:1.02};
const selReal={...sel,selection:'Peste 1,5 goluri',probability:0.92,
 calibrated_probability:0.915,status:'WON',actual_result:'2-1',
 odds:1.09,bookmaker:'Operator X',edge_percent:0.0};
const ticket={local_date:'2026-12-12',status:'PENDING',
 created_at:'2026-12-12T11:46:00',calibrated_probability_product:0.637,
 selections:[sel,selReal]};
console.log(JSON.stringify({card:ticketCard(ticket)}));
"""
out = subprocess.run(['node', '-e', js], capture_output=True, text=True,
                     timeout=30)
assert out.returncode == 0, out.stderr
data = json.loads(out.stdout)
for name, rendered in data.items():
    # procent mare + dungă verde pentru fiecare dintre cele 2 selecții
    assert rendered.count('class="ticket-selection-line"') == 2, name
    assert rendered.count('class="prob"') == 2, name
    assert rendered.count('class="track"') == 2, name
    assert '98.6%' in rendered and 'width:98.6%' in rendered, name
    assert '91.5%' in rendered and 'width:91.5%' in rendered, name
    assert 'Oaspeții marchează</b> <span class="result-status">· În așteptare</span>' in rendered, name
    assert 'class="result-mark won"' in rendered and 'Corect · 2-1' in rendered, name
card = data['card']
# restul cardului rămâne: cotă teoretică, cotă reală + operator, semnale
assert 'cotă teoretică 1.02' in card and 'estimativ' in card
assert 'Cotă reală 1.09 (Operator X)' in card
assert '[lineup][weather][fatigue]' in card
assert 'Probabilitate combinată calibrată' in card and '63.7%' in card
assert 'nominal 98.7%' in card
print('PASS bilet/istoric: procent mare + dungă verde; variante eliminate din UI')
print('TOATE TESTELE 6.11.5 AU TRECUT')
