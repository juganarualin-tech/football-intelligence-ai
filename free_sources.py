"""Surse gratuite suplimentare (6.5.0): Highlightly, ClubElo,
football-data.co.uk și TheSportsDB.

Principii:
- Totul este gratuit, fără card. Highlightly folosește cheia din
  HIGHLIGHTLY_API_KEY (plan gratuit 100 cereri/zi; buget local 60/zi).
  ClubElo și football-data.co.uk nu cer cheie. TheSportsDB folosește
  THESPORTSDB_API_KEY dacă există, altfel cheia publică gratuită „123”.
- Nicio sursă nu rescrie pronosticuri salvate și nu schimbă pragurile
  modelului. Highlightly poate doar evalua pronosticuri/bilete rămase
  PENDING, cu scor final verificat prin potrivire strictă de echipe+oră.
- Fiecare sursă degradează grațios: fără cheie sau cu sursa picată,
  aplicația funcționează ca înainte.
- Cache agresiv în provider_cache (persistent între restarturi Render).
"""
import asyncio, csv, hashlib, io, json, math, os, re, unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

# ---------------------------------------------------------------- bugete
HIGHLIGHTLY_DAILY_LIMIT = 60      # din 100 gratuite/zi
HIGHLIGHTLY_BASE = 'https://soccer.highlightly.net'
CLUBELO_BASE = 'http://api.clubelo.com'   # furnizorul servește doar HTTP
FDCO_BASE = 'https://www.football-data.co.uk/mmz4281'
THESPORTSDB_BASE = 'https://www.thesportsdb.com/api/v1/json'
THESPORTSDB_FREE_KEY = '123'      # cheia publică gratuită documentată
THESPORTSDB_DAILY_LIMIT = 300     # mult sub ~30/min, datorită cache-ului lung


def highlightly_key(a):
    return (getattr(a, 'HIGHLIGHTLY_API_KEY', '') or os.getenv('HIGHLIGHTLY_API_KEY', '')).strip()


def thesportsdb_key(a):
    return (getattr(a, 'THESPORTSDB_API_KEY', '') or os.getenv('THESPORTSDB_API_KEY', '')).strip() or THESPORTSDB_FREE_KEY


def configured(a):
    return {
        'highlightly_configured': bool(highlightly_key(a)),
        'clubelo_configured': True,
        'football_data_co_uk_configured': True,
        'thesportsdb_configured': True,
        'thesportsdb_custom_key': bool((getattr(a, 'THESPORTSDB_API_KEY', '') or os.getenv('THESPORTSDB_API_KEY', '')).strip()),
    }


def _budget_take(a, name, limit):
    """Contor zilnic persistent în api_usage; False când bugetul e epuizat."""
    day = datetime.now(timezone.utc).date().isoformat()
    key = f'free65:{name}:{day}'
    with a.db() as con:
        row = con.execute(
            """INSERT INTO api_usage(usage_key,requests) VALUES(?,1)
               ON CONFLICT(usage_key) DO UPDATE SET requests=api_usage.requests+1
               WHERE api_usage.requests<? RETURNING requests""",
            (key, limit)).fetchone()
    return row is not None


def _budget_used(a, name):
    day = datetime.now(timezone.utc).date().isoformat()
    with a.db() as con:
        row = con.execute('SELECT requests FROM api_usage WHERE usage_key=?',
                          (f'free65:{name}:{day}',)).fetchone()
    return row['requests'] if row else 0


# ---------------------------------------------------------------- potrivire echipe
# Aliasuri între denumirile furnizorilor și numele din programul salvat.
# Cheia și valoarea sunt deja canonicalizate (fără FC/CF/SC, fără diacritice).
ALIASES = {
    'man city': 'manchester city', 'manchester city': 'manchester city',
    'man united': 'manchester united', 'man utd': 'manchester united',
    'manchester utd': 'manchester united',
    'spurs': 'tottenham hotspur', 'tottenham': 'tottenham hotspur',
    'wolves': 'wolverhampton wanderers', 'wolverhampton': 'wolverhampton wanderers',
    'brighton': 'brighton and hove albion', 'brighton hove albion': 'brighton and hove albion',
    'west ham': 'west ham united', 'newcastle': 'newcastle united',
    'leeds': 'leeds united', 'sheffield utd': 'sheffield united',
    'nottm forest': 'nottingham forest', 'forest': 'nottingham forest',
    'atletico': 'atletico madrid', 'atletico de madrid': 'atletico madrid',
    'athletic club': 'athletic bilbao', 'athletic': 'athletic bilbao',
    'betis': 'real betis', 'real betis balompie': 'real betis',
    'sociedad': 'real sociedad', 'celta': 'celta vigo',
    'inter': 'internazionale', 'inter milan': 'internazionale',
    'milan': 'milan', 'roma': 'roma', 'napoli': 'napoli',
    'bayern': 'bayern munchen', 'bayern munich': 'bayern munchen',
    'dortmund': 'borussia dortmund', 'leverkusen': 'bayer leverkusen',
    'bayer': 'bayer leverkusen', 'leipzig': 'rb leipzig',
    'psg': 'paris saint germain', 'paris sg': 'paris saint germain',
    'marseille': 'olympique marseille', 'lyon': 'olympique lyon',
    'ajax': 'ajax amsterdam', 'psv': 'psv eindhoven',
    'feyenoord': 'feyenoord rotterdam',
    'sporting': 'sporting cp', 'sporting lisbon': 'sporting cp',
    'benfica': 'benfica', 'porto': 'porto',
    'celtic': 'celtic', 'rangers': 'rangers',
    'galatasaray': 'galatasaray', 'fenerbahce': 'fenerbahce', 'besiktas': 'besiktas',
}


def team_key(a, name):
    base = a.canonical_team(name)
    # canonical_team păstrează '&'/'and' diferit între surse; uniformizăm.
    base = ' '.join(base.replace('&', ' and ').split())
    return ALIASES.get(base, base)


def _same_match(a, home1, away1, home2, away2):
    return (team_key(a, home1) and team_key(a, home1) == team_key(a, home2)
            and team_key(a, away1) and team_key(a, away1) == team_key(a, away2))


# ---------------------------------------------------------------- HTTP (injectabil în teste)
async def _http_get(url, params=None, headers=None, timeout=20):
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        r = await client.get(url, params=params or {}, headers=headers or {})
    r.raise_for_status()
    return r


async def _http_json(url, params=None, headers=None):
    r = await _http_get(url, params, headers)
    return r.json()


async def _http_text(url, params=None, headers=None):
    r = await _http_get(url, params, headers)
    if len(r.content) > 5_000_000:
        raise ValueError('Răspuns prea mare')
    return r.content.decode('utf-8-sig', errors='replace')


# ================================================================ Highlightly
def _hl_rows(data):
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for k in ('data', 'matches', 'results'):
            if isinstance(data.get(k), list):
                return [x for x in data[k] if isinstance(x, dict)]
    return []


def parse_highlightly_match(a, raw):
    """Normalizează un meci Highlightly; None dacă nu e verificabil."""
    if not isinstance(raw, dict):
        return None
    home = (raw.get('homeTeam') or {}).get('name')
    away = (raw.get('awayTeam') or {}).get('name')
    kickoff_raw = str(raw.get('date') or '').strip().strip('"')
    kickoff = a.utc(kickoff_raw)
    if not home or not away or not kickoff:
        return None
    state = raw.get('state') or {}
    description = str(state.get('description') or '')
    score = None
    current = str((state.get('score') or {}).get('current') or '')
    m = re.fullmatch(r'\s*(\d+)\s*[-:]\s*(\d+)\s*', current)
    if m:
        score = (int(m.group(1)), int(m.group(2)))
    return {'id': raw.get('id'), 'home_team': home, 'away_team': away,
            'kickoff': kickoff.isoformat(), 'state': description,
            'finished': description == 'Finished',
            'finished_extra': description in ('Finished after extra time',
                                              'Finished after penalties'),
            'score': list(score) if score else None,
            'league': (raw.get('league') or {}).get('name')}


async def highlightly_matches(a, day, force=False):
    """Meciurile unei zile (cache 15 min), în bugetul local de 60/zi."""
    if not highlightly_key(a):
        return []
    key = a.cache_key('highlightly-matches-v1', {'day': day.isoformat()})
    if not force:
        cached = a.cache_read(key)
        if cached is not None:
            return cached
    rows, offset, fetched = [], 0, False
    for _ in range(4):  # maximum 4 pagini x 100, doar în buget
        if not _budget_take(a, 'highlightly', HIGHLIGHTLY_DAILY_LIMIT):
            break
        fetched = True
        data = await _http_json(HIGHLIGHTLY_BASE + '/matches',
                                {'date': day.isoformat(), 'timezone': 'Europe/Bucharest',
                                 'limit': 100, 'offset': offset},
                                {'x-rapidapi-key': highlightly_key(a)})
        batch = _hl_rows(data)
        rows.extend(x for x in (parse_highlightly_match(a, r) for r in batch) if x)
        if len(batch) < 100:
            break
        offset += 100
    if fetched:  # bugetul epuizat nu trebuie să otrăvească cache-ul
        a.cache_write(key, rows, 900)
    return rows


def find_highlightly(a, rows, home, away, kickoff):
    """Potrivire strictă echipe + start ±2h; ambiguu => None."""
    start = a.utc(kickoff) if isinstance(kickoff, str) else kickoff
    found = []
    for r in rows or []:
        t = a.utc(r.get('kickoff'))
        if not t or not start or abs((t - start).total_seconds()) > 2 * 3600:
            continue
        if _same_match(a, home, away, r.get('home_team'), r.get('away_team')):
            found.append(r)
    return found[0] if len(found) == 1 else None


def _hl_players(block):
    players = []
    for row in block or []:
        if isinstance(row, list):
            players.extend(_hl_players(row))
        elif isinstance(row, dict) and row.get('name'):
            players.append(str(row['name']))
    return players


def parse_lineups(data):
    rows = _hl_rows(data) or ([data] if isinstance(data, dict) else [])
    out = []
    for item in rows:
        for side in ('homeTeam', 'awayTeam'):
            team = item.get(side) or {}
            if not isinstance(team, dict) or not team.get('name'):
                continue
            players = _hl_players(team.get('initialLineup'))
            if players:
                out.append({'team': team['name'], 'formation': team.get('formation'),
                            'coach': (team.get('coach') or {}).get('name')
                            if isinstance(team.get('coach'), dict) else team.get('coach'),
                            'players': players, 'confirmed': True,
                            'source': 'Highlightly'})
    return out


def parse_injuries(data, home=None, away=None):
    """Extrage accidentări din payload-uri Highlightly, defensiv.

    Formatul documentat pentru fotbal le pune în profilul jucătorului;
    dacă detaliul meciului le conține (ca la alte sporturi), le citim de
    acolo. Nu inventăm nimic când câmpul lipsește.
    """
    out = []

    def walk(node, team_hint=None):
        if isinstance(node, dict):
            team = node.get('team') if isinstance(node.get('team'), str) else (
                node.get('name') if isinstance(node.get('name'), str)
                and 'injuries' in node else team_hint)
            if isinstance(node.get('team'), dict):
                team = node['team'].get('name') or team
            for k, v in node.items():
                if k == 'injuries' and isinstance(v, list):
                    for entry in v:
                        if not isinstance(entry, dict):
                            continue
                        player = entry.get('player')
                        name = player.get('name') if isinstance(player, dict) else (
                            entry.get('name') or entry.get('playerName'))
                        if name:
                            out.append({'team': team, 'player': name,
                                        'type': entry.get('status') or entry.get('type'),
                                        'reason': entry.get('reason'),
                                        'source': 'Highlightly'})
                else:
                    walk(v, team)
        elif isinstance(node, list):
            for v in node:
                walk(v, team_hint)

    walk(data)
    # Deduplicare stabilă.
    seen, unique = set(), []
    for x in out:
        k = (x['team'], x['player'], x['reason'])
        if k not in seen:
            seen.add(k); unique.append(x)
    return unique


async def highlightly_context(a, match):
    """Echipe de start + accidentări pentru un meci din programul zilei."""
    if not highlightly_key(a):
        return None
    kickoff = a.utc(match.get('utcDate'))
    home = (match.get('homeTeam') or {}).get('name')
    away = (match.get('awayTeam') or {}).get('name')
    if not kickoff or not home or not away:
        return None
    day = kickoff.astimezone(a.LOCAL_TZ).date()
    try:
        rows = await highlightly_matches(a, day)
    except Exception:
        return {'source': 'Highlightly', 'lineups': [], 'injuries': [],
                'notice': 'Highlightly momentan indisponibil.'}
    found = find_highlightly(a, rows, home, away, kickoff)
    if not found or not found.get('id'):
        return {'source': 'Highlightly', 'lineups': [], 'injuries': [],
                'notice': 'Meciul nu a fost asociat unic în Highlightly.'}
    mid = found['id']
    result = {'source': 'Highlightly', 'lineups': [], 'injuries': [], 'notice': None}
    # Echipe de start: disponibile de regulă cu ~40 min înainte de start.
    key = a.cache_key('highlightly-lineups-v1', {'id': mid})
    cached = a.cache_read(key)
    if cached is None and _budget_take(a, 'highlightly', HIGHLIGHTLY_DAILY_LIMIT):
        try:
            cached = parse_lineups(await _http_json(
                f'{HIGHLIGHTLY_BASE}/lineups/{mid}', {},
                {'x-rapidapi-key': highlightly_key(a)}))
        except Exception:
            cached = []
        a.cache_write(key, cached, 900 if cached else 1800)
    result['lineups'] = cached or []
    # Accidentări din detaliul meciului, dacă furnizorul le include.
    key = a.cache_key('highlightly-detail-v1', {'id': mid})
    cached = a.cache_read(key)
    if cached is None and _budget_take(a, 'highlightly', HIGHLIGHTLY_DAILY_LIMIT):
        try:
            detail = await _http_json(f'{HIGHLIGHTLY_BASE}/matches/{mid}', {},
                                      {'x-rapidapi-key': highlightly_key(a)})
            cached = parse_injuries(detail, home, away)
        except Exception:
            cached = []
        a.cache_write(key, cached, 3600)
    result['injuries'] = cached or []
    if not result['lineups'] and not result['injuries']:
        result['notice'] = ('Highlightly: echipele de start/accidentările nu sunt încă '
                            'publicate pentru acest meci.')
    return result


async def highlightly_settle(a):
    """Evaluează pronosticuri/bilete PENDING cu scor final Highlightly.

    Sursă de rezervă: atinge doar rânduri PENDING publicate înainte de
    start, cu meci încheiat în timpul regulamentar („Finished”, fără
    prelungiri/penalty-uri, unde scorul nu e cel de 90 de minute).
    """
    if not highlightly_key(a):
        return 0
    now = datetime.now(timezone.utc)
    with a.db() as con:
        pending = [dict(r) for r in con.execute(
            """SELECT id,match_id,kickoff,home_team,away_team,market,selection
               FROM predictions WHERE status='PENDING'
               AND julianday(kickoff)<=julianday('now')
               AND julianday(created_at)<julianday(kickoff)
               AND julianday(source_updated)<julianday(kickoff)
               ORDER BY kickoff LIMIT 200""")]
        euro = [dict(r) for r in con.execute(
            """SELECT match_id,kickoff,created_at,payload FROM euro_predictions
               WHERE status='PENDING' AND julianday(kickoff)<=julianday('now')
               ORDER BY kickoff LIMIT 100""")]
    if not pending and not euro:
        return 0
    days = sorted({a.utc(p['kickoff']).astimezone(a.LOCAL_TZ).date()
                   for p in pending + euro if a.utc(p['kickoff'])})[-7:]
    changed = 0
    for day in days:
        try:
            rows = await highlightly_matches(a, day)
        except Exception:
            continue
        finished = [r for r in rows if r.get('finished') and r.get('score')]
        if not finished:
            continue
        with a.db() as con:
            for p in pending:
                if a.utc(p['kickoff']).astimezone(a.LOCAL_TZ).date() != day:
                    continue
                found = find_highlightly(a, finished, p['home_team'],
                                        p['away_team'], p['kickoff'])
                if not found:
                    continue
                hg, ag = found['score']
                won = a.prediction_won(p['market'], p['selection'], hg, ag)
                if won is None:
                    continue
                changed += con.execute(
                    "UPDATE predictions SET status=?,actual_result=? "
                    "WHERE id=? AND status='PENDING'",
                    ('WON' if won else 'LOST', f'{hg}-{ag}', p['id'])).rowcount
            for row in euro:
                if a.utc(row['kickoff']).astimezone(a.LOCAL_TZ).date() != day:
                    continue
                if not a.utc(row['created_at']) or a.utc(row['created_at']) >= a.utc(row['kickoff']):
                    continue
                payload = json.loads(row['payload'])
                found = find_highlightly(a, finished, payload.get('home_team'),
                                        payload.get('away_team'), row['kickoff'])
                if not found:
                    continue
                hg, ag = found['score']
                actual = '1' if hg > ag else '2' if hg < ag else 'X'
                changed += con.execute(
                    "UPDATE euro_predictions SET status=?,actual_result=? "
                    "WHERE match_id=? AND status='PENDING'",
                    ('WON' if payload.get('selection') == actual else 'LOST',
                     f'{hg}-{ag}', row['match_id'])).rowcount
    return changed


# ================================================================ ClubElo
def parse_clubelo(a, text):
    ratings = {}
    for row in csv.DictReader(io.StringIO(text or '')):
        club = (row.get('Club') or '').strip()
        try:
            elo = float(row.get('Elo'))
        except (TypeError, ValueError):
            continue
        if club and math.isfinite(elo) and 500 < elo < 3000:
            ratings[team_key(a, club)] = {'team': club, 'elo': round(elo),
                                          'country': (row.get('Country') or '').strip() or None}
    return ratings


async def clubelo_ratings(a, day=None):
    """Snapshot zilnic ClubElo, cache 24h; fallback până la 7 zile în urmă."""
    day = day or datetime.now(timezone.utc).date()
    key = a.cache_key('clubelo-v1', {'day': day.isoformat()})
    cached = a.cache_read(key)
    if cached is not None:
        return cached
    for back in range(0, 8):
        d = day - timedelta(days=back)
        try:
            text = await _http_text(f'{CLUBELO_BASE}/{d.isoformat()}')
        except Exception:
            continue
        ratings = parse_clubelo(a, text)
        if len(ratings) >= 50:
            result = {'date': d.isoformat(), 'ratings': ratings, 'source': 'ClubElo'}
            a.cache_write(key, result, 86400)
            return result
    result = {'date': None, 'ratings': {}, 'source': 'ClubElo'}
    a.cache_write(key, result, 3600)  # nu lovim sursa la fiecare cerere
    return result


async def clubelo_context(a, home, away):
    try:
        snap = await clubelo_ratings(a)
    except Exception:
        return None
    ratings = snap.get('ratings') or {}
    h, v = ratings.get(team_key(a, home)), ratings.get(team_key(a, away))
    if not h and not v:
        return None
    return {'source': 'ClubElo', 'date': snap.get('date'),
            'home': {'team': home, 'elo': h['elo'] if h else None},
            'away': {'team': away, 'elo': v['elo'] if v else None},
            'difference': (h['elo'] - v['elo']) if h and v else None,
            'note': ('Rating Elo ClubElo (context de forță, comparabil între ligi). '
                     'Nu modifică probabilitățile sau pragurile modelului.')}


# ================================================================ football-data.co.uk
FDCO_LEAGUES = {
    'E0': 'Premier League', 'SP1': 'La Liga', 'D1': 'Bundesliga',
    'I1': 'Serie A', 'F1': 'Ligue 1', 'N1': 'Eredivisie',
    'P1': 'Primeira Liga', 'B1': 'Belgian Pro League',
    'T1': 'Süper Lig', 'SC0': 'Scottish Premiership', 'G1': 'Super League Grecia',
}


def fdco_seasons(today=None, count=3):
    today = today or datetime.now(timezone.utc).date()
    start = today.year if today.month >= 7 else today.year - 1
    return [f'{(y % 100):02d}{((y + 1) % 100):02d}'
            for y in range(start - count + 1, start + 1)]


def _fdco_date(value):
    for fmt in ('%d/%m/%Y', '%d/%m/%y'):
        try:
            return datetime.strptime(str(value or '').strip(), fmt).date()
        except ValueError:
            continue
    return None


def fdco_market_stats(rows):
    """Rate de bază + calibrare față de cotele de închidere, unde există.

    rows: dict-uri CSV football-data.co.uk. Pur, testabil fără rețea.
    """
    markets = {
        'Over 1.5': lambda h, v: h + v >= 2,
        'Over 2.5': lambda h, v: h + v >= 3,
        'Under 2.5': lambda h, v: h + v <= 2,
        'Under 3.5': lambda h, v: h + v <= 3,
        'BTTS Yes': lambda h, v: h > 0 and v > 0,
        'Gazdele marchează': lambda h, v: h > 0,
        'Oaspeții marchează': lambda h, v: v > 0,
        'Victorie gazde (1)': lambda h, v: h > v,
        'Egal (X)': lambda h, v: h == v,
        'Victorie oaspeți (2)': lambda h, v: h < v,
    }
    counts = {k: [0, 0] for k in markets}       # [n, reușite]
    brier = {'1X2': [0, 0.0], 'Over 2.5': [0, 0.0]}
    favourite = [0, 0]
    matches = 0
    for r in rows or []:
        try:
            hg, ag = int(r['FTHG']), int(r['FTAG'])
        except (KeyError, TypeError, ValueError):
            continue
        if min(hg, ag) < 0 or not (r.get('HomeTeam') and r.get('AwayTeam')):
            continue
        matches += 1
        for name, fn in markets.items():
            counts[name][0] += 1
            counts[name][1] += bool(fn(hg, ag))
        # Calibrare 1X2 față de media cotelor de închidere (AvgC*), fără marjă.
        try:
            odds = [float(r[c]) for c in ('AvgCH', 'AvgCD', 'AvgCA')]
        except (KeyError, TypeError, ValueError):
            odds = None
        if odds and all(o > 1 for o in odds):
            raw = [1 / o for o in odds]
            total = sum(raw)
            probs = [x / total for x in raw]
            actual = [hg > ag, hg == ag, hg < ag]
            brier['1X2'][0] += 1
            brier['1X2'][1] += sum((p - float(y)) ** 2 for p, y in zip(probs, actual))
            favourite[0] += 1
            favourite[1] += actual[probs.index(max(probs))]
        try:
            over_odds = float(r.get('AvgC>2.5') or r.get('Avg>2.5'))
        except (TypeError, ValueError):
            over_odds = None
        if over_odds and over_odds > 1:
            try:
                under_odds = float(r.get('AvgC<2.5') or r.get('Avg<2.5'))
            except (TypeError, ValueError):
                under_odds = None
            if under_odds and under_odds > 1:
                p_over = (1 / over_odds) / (1 / over_odds + 1 / under_odds)
                brier['Over 2.5'][0] += 1
                brier['Over 2.5'][1] += (p_over - float(hg + ag >= 3)) ** 2
    return {
        'matches': matches,
        'markets': [{'market': name, 'n': n, 'yes': yes,
                     'rate': round(yes / n, 4) if n else None}
                    for name, (n, yes) in counts.items()],
        'closing_odds_calibration': {
            k: {'n': n, 'brier': round(total / n, 4) if n else None}
            for k, (n, total) in brier.items()},
        'favourite_1x2': {'n': favourite[0],
                          'rate': round(favourite[1] / favourite[0], 4)
                          if favourite[0] else None},
    }


async def fdco_backtest(a):
    """Calibrare istorică pe ultimele 3 sezoane, cache săptămânal."""
    seasons = fdco_seasons()
    key = a.cache_key('fdco-backtest-v1', {'seasons': ','.join(seasons)})
    cached = a.cache_read(key)
    if cached is not None:
        return cached
    per_league, all_rows, failures = [], [], []
    for code, name in FDCO_LEAGUES.items():
        rows = []
        for season in seasons:
            try:
                text = await _http_text(f'{FDCO_BASE}/{season}/{code}.csv')
                rows.extend(csv.DictReader(io.StringIO(text)))
            except Exception:
                failures.append(f'{name} {season}')
        stats = fdco_market_stats(rows)
        if stats['matches']:
            per_league.append({'code': code, 'league': name, **stats})
            all_rows.extend(rows)
    result = {'source': 'football-data.co.uk', 'seasons': seasons,
              'leagues': per_league, 'total': fdco_market_stats(all_rows),
              'failures': failures,
              'updated_at': datetime.now(timezone.utc).isoformat(),
              'note': ('Calibrare pe rezultate istorice (CSV gratuite), separat de '
                       'istoricul real al pronosticurilor publicate. Rata pieței = '
                       'frecvența istorică; Brier față de cotele medii de închidere '
                       'arată cât de bine erau calibrate cotele (mai mic = mai bine). '
                       'Nu dovedește performanța viitoare.')}
    # Cache săptămânal doar dacă am obținut date; altfel reîncercăm mai devreme.
    a.cache_write(key, result, 7 * 86400 if all_rows else 3600)
    return result


# ================================================================ TheSportsDB
def _badge_url(value):
    if not isinstance(value, str):
        return None
    parts = urlsplit(value.strip())
    if parts.scheme != 'https' or not (parts.netloc.endswith('thesportsdb.com')):
        return None
    return value.strip()


def parse_badge(a, data, wanted):
    teams = data.get('teams') if isinstance(data, dict) else None
    for team in teams or []:
        if not isinstance(team, dict):
            continue
        if str(team.get('strSport') or 'Soccer').casefold() not in ('soccer', 'football'):
            continue
        names = [team.get('strTeam')] + str(team.get('strTeamAlternate') or '').split(',')
        if any(team_key(a, n) == team_key(a, wanted) for n in names if n):
            return _badge_url(team.get('strBadge'))
    return None


async def team_badge(a, name):
    """Sigla echipei, cache 30 zile (negativ 7 zile), buget zilnic propriu."""
    clean = ' '.join(str(name or '').split())[:80]
    if not clean:
        return None
    key = a.cache_key('thesportsdb-badge-v1', {'team': team_key(a, clean)})
    cached = a.cache_read(key)
    if cached is not None:
        return cached.get('badge')
    if not _budget_take(a, 'thesportsdb', THESPORTSDB_DAILY_LIMIT):
        return None
    badge = None
    try:
        data = await _http_json(
            f'{THESPORTSDB_BASE}/{thesportsdb_key(a)}/searchteams.php', {'t': clean})
        badge = parse_badge(a, data, clean)
    except Exception:
        badge = None
    a.cache_write(key, {'badge': badge}, 30 * 86400 if badge else 7 * 86400)
    return badge


async def badges(a, names):
    out = {}
    for name in list(dict.fromkeys(names or []))[:40]:
        out[name] = await team_badge(a, name)
    return out


def quota(a):
    return {
        'highlightly': {'configured': bool(highlightly_key(a)),
                        'used_today': _budget_used(a, 'highlightly'),
                        'local_limit': HIGHLIGHTLY_DAILY_LIMIT,
                        'provider_limit': 100},
        'thesportsdb': {'used_today': _budget_used(a, 'thesportsdb'),
                        'local_limit': THESPORTSDB_DAILY_LIMIT,
                        'custom_key': configured(a)['thesportsdb_custom_key']},
    }
