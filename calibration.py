"""Calibrare prudentă a probabilităților (6.6.0).

Baza empirică: calibrarea observată pe istoricul publicat (variantele
europene numărate individual, ca în Istoric):
  <80%   n=152  reușită 69,1%  probabilitate medie 73,0%  (optimist)
  80-85% n=38   reușită 78,9%  probabilitate medie 82,5%  (optimist)
  85-90% n=14   reușită 92,9%  probabilitate medie 87,1%  (eșantion mic)
  90-95% n=4    reușită 100%   probabilitate medie 92,4%  (eșantion foarte mic)

Corecția: shrinkage spre reușita observată, cu ponderea n/(n+60), deci
eșantioanele mici mișcă puțin. Asimetric și prudent: probabilitatea
calibrată NU depășește niciodată probabilitatea nominală (nu umflăm
încrederea pe baza a 14/4 rezultate), iar peste 95% se taie treptat spre
un plafon de 98,5%. Probabilitatea brută salvată nu se rescrie niciodată;
calibrata se calculează determinist la afișare/selecție.

Nicio calibrare nu elimină pierderile: chiar și la 90% per selecție,
un bilet cu 5 selecții pierde des (0,9^5 ≈ 59% reușită combinată).
"""
import math

# (limită inferioară, limită superioară, n, reușită observată, prob. medie)
BUCKETS = (
    (0.00, 0.80, 152, 0.6908, 0.7300),
    (0.80, 0.85, 38, 0.7895, 0.8251),
    (0.85, 0.90, 14, 0.9286, 0.8705),
    (0.90, 0.95, 4, 1.0000, 0.9235),
    (0.95, 1.01, 0, None, None),
)
SHRINKAGE_K = 60          # pseudo-eșantion: pondere n/(n+K)
CALIBRATED_CAP = 0.985    # plafon dur: nimic nu e „sigur”
CALIBRATED_FLOOR = 0.50


def _valid(value):
    try:
        p = float(value)
    except (TypeError, ValueError):
        return None
    return p if math.isfinite(p) and 0 < p <= 1 else None


def calibrated_probability(value):
    """Probabilitate nominală -> probabilitate calibrată prudent."""
    p = _valid(value)
    if p is None:
        return None
    if p >= 0.95:
        # Fără date peste 95%: tăiem treptat spre plafon.
        return round(min(CALIBRATED_CAP, p - 0.30 * (p - 0.95)), 4)
    for lo, hi, n, hit, mean in BUCKETS:
        if lo <= p < hi:
            if not n or hit is None:
                return round(min(p, CALIBRATED_CAP), 4)
            weight = n / (n + SHRINKAGE_K)
            adjusted = p + weight * (hit - mean)
            # Asimetric: corectăm doar optimismul, nu umflăm încrederea.
            return round(max(CALIBRATED_FLOOR, min(p, adjusted)), 4)
    return round(min(p, CALIBRATED_CAP), 4)


def market_safety(selection):
    """Bonus/malus mic de piață: piețele cu o singură condiție simplă
    (marchează / Over 1.5) sunt preferate la probabilitate apropiată;
    piețele cu două condiții sau prag înalt sunt penalizate ușor."""
    sel = str(selection or '')
    if sel in ('Over 1.5', 'Home Over 0.5', 'Away Over 0.5'):
        return 0.010
    if sel in ('Under 3.5', '1X', 'X2', '12'):
        return 0.006
    if sel in ('Over 2.5', 'BTTS Yes', '1', '2', 'X'):
        return -0.010
    return 0.0


def elo_adjustment(selection, elo_difference):
    """Ajustare mică din diferența ClubElo (gazde - oaspeți), plafonată
    la ±0,8 pp. Fără date ClubElo = 0 (nu inventăm)."""
    try:
        diff = float(elo_difference)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(diff):
        return 0.0
    sel = str(selection or '')
    if sel in ('1', '1X', 'Home Over 0.5'):
        signed = diff
    elif sel in ('2', 'X2', 'Away Over 0.5'):
        signed = -diff
    elif sel in ('Over 1.5', 'Over 2.5', 'BTTS Yes'):
        signed = min(abs(diff), 200) * 0.5   # dezechilibrul ajută golurile, slab
    elif sel in ('Under 2.5', 'Under 3.5', 'BTTS No'):
        signed = -min(abs(diff), 200) * 0.5
    else:
        signed = 0.0
    return round(max(-0.008, min(0.008, signed / 400 * 0.01)), 4)


def caution_penalty(p):
    """Semnal de prudență Highlightly: accidentări publicate sau echipe
    de start lipsă când ar trebui să existe. Doar din date prezente în
    payload; lipsa datelor nu penalizează și nu se inventează."""
    penalty = 0.0
    injuries = p.get('highlightly_injuries')
    if isinstance(injuries, (list, tuple)) and injuries:
        penalty += min(0.012, 0.004 * len(injuries))
    if p.get('highlightly_lineup_missing') is True:
        penalty += 0.006
    return round(penalty, 4)


def value_adjustment(p, calibrated):
    """Cota reală vs probabilitate: edge pozitiv mic = bonus de rang,
    edge negativ = malus. Plafonat ±1 pp; fără cotă reală = 0."""
    odds = _valid_odds(p.get('odds'))
    if not odds or not calibrated:
        return 0.0
    edge = calibrated * odds - 1
    return round(max(-0.01, min(0.01, edge * 0.05)), 4)


def _valid_odds(value):
    try:
        odds = float(value)
    except (TypeError, ValueError):
        return None
    return odds if math.isfinite(odds) and odds > 1 else None


def selection_score(p):
    """Scor compozit de rang: 65% probabilitate calibrată + 35% stress
    calibrat + siguranța pieței + ClubElo + valoare - prudență."""
    cal = calibrated_probability(p.get('probability'))
    if cal is None:
        return None
    stress_raw = _valid(p.get('scenario_min'))
    stress = calibrated_probability(stress_raw) if stress_raw else cal
    score = (0.65 * cal + 0.35 * stress
             + market_safety(p.get('selection'))
             + elo_adjustment(p.get('selection'), p.get('clubelo_difference'))
             + value_adjustment(p, cal)
             - caution_penalty(p))
    return round(score, 4)


def selection_reasons(p):
    """Motive scurte, în română, pentru selecție (fără promisiuni)."""
    reasons = []
    cal = calibrated_probability(p.get('probability'))
    raw = _valid(p.get('probability'))
    if cal is not None and raw is not None and cal < raw - 0.001:
        reasons.append(f'probabilitate calibrată prudent {cal:.0%} '
                       f'(nominal {raw:.0%})')
    elif cal is not None:
        reasons.append(f'probabilitate calibrată {cal:.0%}')
    stress_raw = _valid(p.get('scenario_min'))
    if stress_raw:
        reasons.append(f'minim în scenarii adverse '
                       f'{calibrated_probability(stress_raw):.0%}')
    if market_safety(p.get('selection')) > 0:
        reasons.append('piață mai simplă (o singură condiție)')
    elo = elo_adjustment(p.get('selection'), p.get('clubelo_difference'))
    if elo > 0.001:
        reasons.append('ClubElo favorabil')
    elif elo < -0.001:
        reasons.append('ClubElo nefavorabil, luat în calcul')
    if caution_penalty(p) > 0:
        reasons.append('prudență: accidentări/echipe de start Highlightly')
    odds = _valid_odds(p.get('odds'))
    if odds and cal and cal * odds - 1 > 0.02:
        reasons.append('cotă reală peste valoarea estimată')
    return reasons


def decorate(p):
    """Adaugă câmpurile calibrate pe o copie logică (dict existent)."""
    cal = calibrated_probability(p.get('probability'))
    p['calibrated_probability'] = cal
    stress_raw = _valid(p.get('scenario_min'))
    p['calibrated_stress'] = (calibrated_probability(stress_raw)
                              if stress_raw else None)
    p['selection_score'] = selection_score(p)
    p['selection_reasons'] = selection_reasons(p)
    return p


def combined_probability(selections):
    """Produsul probabilităților calibrate (selecții din meciuri diferite)."""
    total = 1.0
    seen = False
    for p in selections or []:
        cal = calibrated_probability(p.get('probability'))
        if cal is None:
            continue
        total *= cal
        seen = True
    return round(total, 4) if seen else None
