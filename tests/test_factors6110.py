"""Teste mock 6.11.1: factori de context + detalii pliabile, fără rețea."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ.setdefault('DATABASE_URL', '')

import calibration
import factors


def games(results, venue='Acasă'):
    return [{'result': r, 'venue': venue, 'gf': 2, 'ga': 0}
            for r in results]


def base(**over):
    p = {'selection': 'Home Over 0.5', 'probability': 0.90,
         'scenario_min': 0.84, 'home_team': 'Gazde', 'away_team': 'Oaspeți'}
    p.update(over)
    return p


# Fără date: toți factorii neutri, marcați „fără date”, total 0.
p = base()
calibration.decorate(p)
assert p['factors_total_pp'] == 0.0, p['factors']
assert all(not f['has_data'] and f['effect_pp'] == 0
           for f in p['factors']), p['factors']
assert p['calibrated_probability'] == p['calibrated_base_probability']
print('PASS fără date = neutru marcat')

ctx = {
    'home_venue_games': games('VVVVV'),
    'away_venue_games': games('ÎÎÎÎÎ', 'Deplasare'),
    'attack_defence': {'home': {'n': 10, 'avg_gf': 2.4, 'avg_ga': 0.8},
                       'away': {'n': 10, 'avg_gf': 0.9, 'avg_ga': 2.2}},
    'h2h': [{'home_goals': 3, 'away_goals': 1},
            {'home_goals': 2, 'away_goals': 0},
            {'home_goals': 1, 'away_goals': 1}],
    'motivation': {'home': 0.9, 'away': 0.3,
                   'detail': 'gazde: locul 2; oaspeți: locul 12'},
    'schedule': {'home': {'days_to_next': 2}, 'away': {'days_to_next': 7}},
    'referee': 'Arbitru Test',
    'sample': [10, 10],
}
p = base(factor_context=ctx, clubelo_difference=150,
         fatigue={'home': {'rest_days': 5, 'games_7d': 1},
                  'away': {'rest_days': 2, 'games_7d': 3}},
         weather={'temperature_c': 10},
         weather_risk={'adjustment': -0.006, 'label': 'ploaie'},
         lineup_risk={'level': 'scazut', 'lineups_published': 2,
                      'formations': {
                          'home': {'team': 'Gazde', 'formation': '4-3-3',
                                   'starters': 11},
                          'away': {'team': 'Oaspeți', 'formation': '4-4-2',
                                   'starters': 11}},
                      'injuries': []})
calibration.decorate(p)
by = {f['key']: f for f in p['factors']}
for key in factors.CAPS:
    assert key in by, key
    assert abs(by[key]['effect_pp']) <= factors.CAPS[key] * 100 + 1e-9, by[key]
assert by['forma_acasa_deplasare']['effect_pp'] > 0
assert by['motivatie']['effect_pp'] > 0
assert by['ofensiva_defensiva']['effect_pp'] > 0
assert by['h2h']['effect_pp'] > 0
assert by['program']['effect_pp'] < 0
assert by['formatii']['effect_pp'] > 0
assert by['arbitru']['has_data'] and by['arbitru']['effect_pp'] == 0
assert by['meteo']['effect_pp'] < 0
assert by['clubelo']['effect_pp'] > 0
assert abs(p['factors_total_pp']) <= 3.0
assert p['calibrated_probability'] != p['calibrated_base_probability']
print('PASS factori cu date, plafoane respectate')

# Absențe: penalizare mărginită.
p = base(lineup_risk={'level': 'ridicat',
                      'injuries': [{'player': 'A'}, {'player': 'B'},
                                   {'player': 'C'}, {'player': 'D'}]})
calibration.decorate(p)
by = {f['key']: f for f in p['factors']}
assert by['absente']['effect_pp'] == -1.2, by['absente']
print('PASS absențe plafonate')

# Total plafonat chiar cu toți factorii extremi.
p = base(factor_context=ctx, clubelo_difference=900)
calibration.decorate(p)
assert p['factors_total_pp'] <= 3.0
print('PASS total plafonat ±3 pp')

# Frontend: detalii pliabile cu săgeată, factori în interior.
root = os.path.join(os.path.dirname(__file__), '..')
home = open(os.path.join(root, 'static/index.html'), encoding='utf-8').read()
assert '6.11.1' in home and 'AI 6.11.1' in home
assert 'selDetails' in home and 'sel-details' in home
assert 'aria-label="Arată sau ascunde detaliile selecției"' in home
assert 'factorsHtml' in home and 'Factori luați în calcul' in home
assert '<details class="sel-details">' in home
sw = open(os.path.join(root, 'static/sw.js'), encoding='utf-8').read()
assert 'football-offline-v6111' in sw
print('PASS frontend detalii pliabile + factori')
# Responsive: încadrare mobil/desktop fără depășire orizontală.
for needle in ('overflow-x:hidden', 'max-width:100%',
               '@media(max-width:640px)', '@media(max-width:360px)',
               '@media(min-width:900px)', 'scroll-snap-type:x proximity',
               'overflow-x:auto', 'minmax(min(140px,100%),1fr)',
               'overflow-wrap:anywhere'):
    assert needle in home, needle
print('PASS responsive mobil/desktop (CSS, lățimi 360/640/900+)')
print('TOATE TESTELE 6.11.1 AU TRECUT')
