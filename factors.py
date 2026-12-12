"""Factori de context pentru pronosticuri (6.11.0).

Fiecare factor cerut de utilizator intră real în probabilitatea
calibrată și în scorul de selecție, dar numai din date gratuite reale
(rezultate salvate + istoric football-data.co.uk, clasamente, program,
Highlightly, Open-Meteo, ClubElo, oboseală). Fără date, factorul este
neutru (0 pp) și marcat „fără date” — niciodată inventat.

Ajustările sunt mărginite per factor și total plafonat la ±3 pp, ca
modelul de bază să rămână dominant. Fiecare factor e transparent:
nume, efect în puncte procentuale, sursă și detaliu, în română.
"""
import math

TOTAL_CAP = 0.03          # ±3 pp total, toți factorii la un loc
CAPS = {
    'forma_acasa_deplasare': 0.010,
    'motivatie': 0.008,
    'ofensiva_defensiva': 0.010,
    'program': 0.006,
    'h2h': 0.008,
    'absente': 0.012,
    'formatii': 0.006,
    'arbitru': 0.004,
    'meteo': 0.012,
    'oboseala': 0.010,
    'clubelo': 0.008,
    'alte_riscuri': 0.006,
}
LABELS = {
    'forma_acasa_deplasare': 'Formă acasă/deplasare',
    'motivatie': 'Motivație (clasament)',
    'ofensiva_defensiva': 'Statistică ofensivă/defensivă',
    'program': 'Programul echipelor',
    'h2h': 'Întâlniri directe (H2H)',
    'absente': 'Jucători absenți/accidentați',
    'formatii': 'Formații probabile/publicate',
    'arbitru': 'Arbitru',
    'meteo': 'Condiții meteo',
    'oboseala': 'Oboseală/repaus',
    'clubelo': 'ClubElo',
    'alte_riscuri': 'Alte riscuri',
}


def _num(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clamp(value, cap):
    return round(max(-cap, min(cap, value)), 4)


def _sides(selection):
    sel = str(selection or '').strip()
    if sel in ('Home Over 0.5', '1', '1X'):
        return ('home',)
    if sel in ('Away Over 0.5', '2', 'X2'):
        return ('away',)
    return ('home', 'away')


def _direction(selection):
    """+1 dacă selecția favorizează gazdele, -1 oaspeții, 0 goluri."""
    sel = str(selection or '').strip()
    if sel in ('Home Over 0.5', '1', '1X'):
        return 1
    if sel in ('Away Over 0.5', '2', 'X2'):
        return -1
    return 0


def _goals_direction(selection):
    sel = str(selection or '').strip()
    if sel in ('Over 1.5', 'Over 2.5', 'BTTS Yes',
               'Home Over 0.5', 'Away Over 0.5'):
        return 1
    if sel in ('Under 2.5', 'Under 3.5', 'BTTS No'):
        return -1
    return 0


def _ppg(games):
    if not games:
        return None
    pts = sum(3 if g.get('result') == 'V' else 1 if g.get('result') == 'E'
              else 0 for g in games)
    return pts / len(games)


def _factor(key, effect, source, detail, has_data=True):
    return {'key': key, 'label': LABELS[key],
            'effect_pp': round(_clamp(effect, CAPS[key]) * 100, 2),
            'source': source if has_data else 'fără date',
            'detail': detail, 'has_data': bool(has_data)}


def _no_data(key, detail='date gratuite indisponibile pentru acest meci'):
    return _factor(key, 0.0, 'fără date', detail, has_data=False)


def compute_factors(p):
    """Lista factorilor pentru o selecție, din `p['factor_context']`
    plus semnalele deja atașate (vreme, oboseală, ClubElo, Highlightly).
    """
    ctx = p.get('factor_context') if isinstance(
        p.get('factor_context'), dict) else {}
    sel = p.get('selection')
    direction = _direction(sel)
    goals_dir = _goals_direction(sel)
    sides = _sides(sel)
    factors = []

    # 1. Forma acasă / deplasare (rezultate salvate + fdco).
    home_venue = ctx.get('home_venue_games') or []
    away_venue = ctx.get('away_venue_games') or []
    hp, ap = _ppg(home_venue), _ppg(away_venue)
    if hp is not None and ap is not None and direction:
        effect = direction * (hp - ap) / 3 * CAPS['forma_acasa_deplasare']
        factors.append(_factor(
            'forma_acasa_deplasare', effect,
            ctx.get('results_source') or 'Rezultate salvate + football-data.co.uk',
            f"gazde acasă {hp:.2f} pct/meci ({len(home_venue)} meciuri), "
            f"oaspeți în deplasare {ap:.2f} pct/meci ({len(away_venue)})"))
    elif (hp is not None or ap is not None) and goals_dir:
        vals = [v for v in (hp, ap) if v is not None]
        effect = goals_dir * (sum(vals) / len(vals) - 1.35) / 3 * 0.006
        factors.append(_factor(
            'forma_acasa_deplasare', effect,
            ctx.get('results_source') or 'Rezultate salvate + football-data.co.uk',
            'forma recentă acasă/deplasare, raportată la media ligii'))
    else:
        factors.append(_no_data('forma_acasa_deplasare'))

    # 2. Motivația din clasament.
    mot = ctx.get('motivation') or {}
    mh, ma = _num(mot.get('home')), _num(mot.get('away'))
    if mh is not None and ma is not None and direction:
        factors.append(_factor(
            'motivatie', direction * (mh - ma) * CAPS['motivatie'],
            mot.get('source') or 'Clasament (football-data.org)',
            mot.get('detail') or 'miză din poziția în clasament'))
    elif mh is not None and ma is not None:
        factors.append(_factor(
            'motivatie', goals_dir * (mh + ma) / 2 * 0.004,
            mot.get('source') or 'Clasament (football-data.org)',
            mot.get('detail') or 'miză din poziția în clasament'))
    else:
        factors.append(_no_data('motivatie',
                                'clasament indisponibil pentru competiție'))

    # 3. Statistică ofensivă/defensivă.
    off = ctx.get('attack_defence') or {}
    vals = [off.get(s) for s in ('home', 'away')]
    if all(isinstance(v, dict) and v.get('n') for v in vals):
        h, a = vals
        if sel == 'Home Over 0.5':
            signal = (h['avg_gf'] - 1.35) + (a['avg_ga'] - 1.35)
        elif sel == 'Away Over 0.5':
            signal = (a['avg_gf'] - 1.35) + (h['avg_ga'] - 1.35)
        elif goals_dir:
            signal = goals_dir * ((h['avg_gf'] + a['avg_gf']
                                   + h['avg_ga'] + a['avg_ga']) / 2 - 2.7) / 2
        elif direction:
            signal = direction * ((h['avg_gf'] - h['avg_ga'])
                                  - (a['avg_gf'] - a['avg_ga'])) / 2
        else:
            signal = 0.0
        factors.append(_factor(
            'ofensiva_defensiva', signal * 0.006,
            off.get('source') or 'Rezultate salvate + football-data.co.uk',
            f"gazde {h['avg_gf']:.2f} marcate / {h['avg_ga']:.2f} primite, "
            f"oaspeți {a['avg_gf']:.2f} / {a['avg_ga']:.2f} "
            f"(eșantion {h['n']}+{a['n']})"))
    else:
        factors.append(_no_data('ofensiva_defensiva'))

    # 4. Programul echipelor (meci următor apropiat / aglomerare).
    sched = ctx.get('schedule') or {}
    effects, details = [], []
    for side in sides:
        row = sched.get(side) or {}
        nxt = _num(row.get('days_to_next'))
        if nxt is not None and nxt <= 3:
            effects.append(-0.003)
            details.append(f"{side}: meci următor în {nxt:.0f} zile")
        elif nxt is not None:
            effects.append(0.0)
            details.append(f"{side}: meci următor în {nxt:.0f} zile")
    if details:
        factors.append(_factor(
            'program', sum(effects),
            sched.get('source') or 'Program salvat',
            '; '.join(details).replace('home', 'gazde')
            .replace('away', 'oaspeți')))
    else:
        factors.append(_no_data('program',
                                'programul următor nu e cunoscut gratuit'))

    # 5. Întâlniri directe.
    h2h = ctx.get('h2h') or []
    if h2h:
        if direction:
            wins = sum(1 for g in h2h
                       if (g.get('home_goals', 0) > g.get('away_goals', 0))
                       == (direction > 0)
                       and g.get('home_goals') != g.get('away_goals'))
            draws = sum(1 for g in h2h
                        if g.get('home_goals') == g.get('away_goals'))
            share = (wins + 0.5 * draws) / len(h2h)
            effect = (share - 0.5) * 2 * CAPS['h2h'] * 0.7
        elif goals_dir:
            avg = sum(g.get('home_goals', 0) + g.get('away_goals', 0)
                      for g in h2h) / len(h2h)
            effect = goals_dir * (avg - 2.7) * 0.004
        else:
            effect = 0.0
        factors.append(_factor(
            'h2h', effect,
            ctx.get('h2h_source') or 'Istoric football-data.co.uk + rezultate salvate',
            f'{len(h2h)} întâlniri directe reale în istoric'))
    else:
        factors.append(_no_data('h2h', 'nicio întâlnire directă în istoricul gratuit'))

    # 6. Absenți/accidentați (Highlightly).
    risk = p.get('lineup_risk') or {}
    injuries = risk.get('injuries') or p.get('highlightly_injuries') or []
    if injuries:
        factors.append(_factor(
            'absente', -min(CAPS['absente'], 0.004 * len(injuries)),
            'Highlightly',
            f"{len(injuries)} accidentări raportate la echipa relevantă"))
    elif risk.get('level') in ('scazut', 'mediu', 'ridicat'):
        factors.append(_factor(
            'absente', 0.0, 'Highlightly',
            'nicio accidentare raportată la echipele relevante'))
    else:
        factors.append(_no_data('absente',
                                'accidentările nu sunt publicate/verificabile gratuit'))

    # 7. Formații probabile/publicate.
    formations = risk.get('formations') or {}
    published = risk.get('lineups_published') or len(formations)
    if published >= 2:
        bits = [f"{f.get('team')}: {f.get('formation') or 'formație'} "
                f"({f.get('starters')} titulari)"
                for f in formations.values() if isinstance(f, dict)]
        factors.append(_factor(
            'formatii', 0.002, 'Highlightly (publicate)',
            '; '.join(bits) or 'ambele echipe de start publicate'))
    elif ctx.get('probable_formations'):
        factors.append(_factor(
            'formatii', 0.0, ctx.get('probable_source') or 'Highlightly',
            'formații probabile: ' + '; '.join(
                str(x) for x in ctx['probable_formations'])))
    else:
        factors.append(_no_data(
            'formatii', 'formațiile se publică de regulă cu ~40 min înainte'))

    # 8. Arbitru: nume real când există; tendințe doar cu date reale.
    referee = ctx.get('referee') or p.get('referee')
    trend = _num(ctx.get('referee_goals_trend'))
    if referee and trend is not None and goals_dir:
        factors.append(_factor(
            'arbitru', goals_dir * trend * CAPS['arbitru'],
            ctx.get('referee_source') or 'Sursă gratuită',
            f'arbitru {referee}, tendință goluri din date reale'))
    elif referee:
        factors.append(_factor(
            'arbitru', 0.0, ctx.get('referee_source') or 'Sursă gratuită',
            f'arbitru {referee}; fără statistici gratuite de tendință, neutru'))
    else:
        factors.append(_no_data('arbitru', 'arbitrul nu e publicat în sursele gratuite'))

    # 9. Meteo (Open-Meteo, deja calculat în weather_risk).
    wr = p.get('weather_risk') or {}
    adj = _num(wr.get('adjustment')) if isinstance(wr, dict) else None
    if adj is not None:
        factors.append(_factor(
            'meteo', adj, 'Open-Meteo',
            wr.get('label') or 'prognoză la ora meciului'))
    else:
        factors.append(_no_data('meteo', 'coordonate/prognoză indisponibile'))

    # 10. Oboseală/repaus.
    fatigue = p.get('fatigue') or {}
    pen, fdetails = 0.0, []
    for side in sides:
        row = fatigue.get(side) if isinstance(fatigue, dict) else None
        if not isinstance(row, dict):
            continue
        rest, g7 = _num(row.get('rest_days')), _num(row.get('games_7d'))
        if rest is not None:
            fdetails.append(f"{'gazde' if side == 'home' else 'oaspeți'} "
                            f"repaus {rest:.1f} zile")
            if rest < 3:
                pen += 0.005 if rest < 2 else 0.003
        if g7 is not None and g7 >= 3:
            pen += 0.004
        elif g7 is not None and g7 == 2:
            pen += 0.002
    if fdetails:
        factors.append(_factor('oboseala', -pen, 'Analiză salvată + program',
                               '; '.join(fdetails)))
    else:
        factors.append(_no_data('oboseala'))

    # 11. ClubElo.
    diff = _num(p.get('clubelo_difference'))
    if diff is not None:
        if direction:
            signed = direction * diff
        elif goals_dir:
            signed = goals_dir * min(abs(diff), 200) * 0.5
        else:
            signed = 0.0
        factors.append(_factor(
            'clubelo', signed / 400 * 0.01, 'ClubElo',
            f'diferență Elo gazde-oaspeți {diff:+.0f}'))
    else:
        factors.append(_no_data('clubelo'))

    # 12. Alte riscuri: eșantion mic / scenarii adverse / surse lipsă.
    sample = ctx.get('sample') or []
    small = [s for s in sample if isinstance(s, (int, float)) and 0 < s < 8]
    if small:
        factors.append(_factor(
            'alte_riscuri', -0.004, 'Istoric disponibil',
            f'eșantion mic de rezultate ({min(small)} meciuri) — prudență'))
    elif sample and any(isinstance(s, (int, float)) and s >= 8 for s in sample):
        factors.append(_factor(
            'alte_riscuri', 0.0, 'Istoric disponibil',
            'eșantion suficient, fără risc suplimentar identificat'))
    else:
        factors.append(_no_data('alte_riscuri'))

    total = _clamp(sum(f['effect_pp'] for f in factors) / 100, TOTAL_CAP)
    return factors, total
