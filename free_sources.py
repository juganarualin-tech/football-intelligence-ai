"""Surse gratuite suplimentare (6.5.0, extins 6.7.0): Highlightly, ClubElo,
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
import asyncio, csv, hashlib, io, json, math, os, re, time, unicodedata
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
        'espn_configured': True,  # gratuit, fără cheie, implicit activ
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
    'barcelona': 'barcelona', 'fc barcelona': 'barcelona',
    'barca': 'barcelona',
    'racing santander': 'racing santander',
    'real racing santander': 'racing santander',
    'real racing de santander': 'racing santander',
    'racing de santander': 'racing santander',
    'real madrid': 'real madrid', 'sevilla': 'sevilla',
    'malaga': 'malaga', 'heerenveen': 'heerenveen',
    'go ahead eagles': 'go ahead eagles',
    'utrecht': 'utrecht', 'fortuna sittard': 'fortuna sittard',
    'chelsea': 'chelsea', 'arsenal': 'arsenal', 'liverpool': 'liverpool',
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
    # 6.10.5: denumiri football-data.co.uk / ClubElo -> nume din program.
    'ath madrid': 'atletico madrid', 'ath bilbao': 'athletic bilbao',
    'espanol': 'espanyol', 'vallecano': 'rayo vallecano',
    'alaves': 'deportivo alaves', 'mallorca': 'mallorca',
    'aston villa': 'aston villa', 'bournemouth': 'bournemouth',
    'crystal palace': 'crystal palace', 'ipswich': 'ipswich town',
    'leicester': 'leicester city', 'luton': 'luton town',
    'mgladbach': 'borussia monchengladbach',
    'monchengladbach': 'borussia monchengladbach',
    'eintracht frankfurt': 'eintracht frankfurt', 'frankfurt': 'eintracht frankfurt',
    'freiburg': 'freiburg', 'hoffenheim': 'hoffenheim', 'mainz': 'mainz',
    'augsburg': 'augsburg', 'wolfsburg': 'wolfsburg', 'stuttgart': 'stuttgart',
    'werder bremen': 'werder bremen', 'union berlin': 'union berlin',
    'heidenheim': 'heidenheim', 'st pauli': 'st pauli', 'bochum': 'bochum',
    'holstein kiel': 'holstein kiel', 'darmstadt': 'darmstadt',
    'cologne': 'cologne', 'koln': 'cologne',
    'atalanta': 'atalanta', 'bologna': 'bologna', 'como': 'como',
    'empoli': 'empoli', 'fiorentina': 'fiorentina', 'genoa': 'genoa',
    'juventus': 'juventus', 'lazio': 'lazio', 'lecce': 'lecce',
    'monza': 'monza', 'parma': 'parma', 'torino': 'torino',
    'udinese': 'udinese', 'venezia': 'venezia', 'verona': 'verona',
    'cagliari': 'cagliari', 'sassuolo': 'sassuolo',
    'monaco': 'monaco', 'lille': 'lille', 'nice': 'nice', 'lens': 'lens',
    'rennes': 'rennes', 'reims': 'reims', 'toulouse': 'toulouse',
    'brest': 'brest', 'nantes': 'nantes', 'strasbourg': 'strasbourg',
    'montpellier': 'montpellier', 'le havre': 'le havre',
    'auxerre': 'auxerre', 'angers': 'angers',
    'saint etienne': 'saint etienne',
    'az alkmaar': 'az alkmaar', 'twente': 'twente',
    'groningen': 'groningen', 'heracles': 'heracles almelo',
    'nac breda': 'nac breda', 'nec nijmegen': 'nec nijmegen',
    'pec zwolle': 'pec zwolle', 'rkc waalwijk': 'rkc waalwijk',
    'sparta rotterdam': 'sparta rotterdam', 'willem ii': 'willem ii',
    'almere city': 'almere city',
    # Cupe (6.11.19): nume ESPN/Highlightly vs football-data.co.uk.
    'bradford city': 'bradford', 'real zaragoza': 'zaragoza',
    'real betis': 'betis', 'real sociedad': 'sociedad',
    'real valladolid': 'valladolid', 'celta vigo': 'celta',
    'deportivo la coruna': 'la coruna', 'deportivo alaves': 'alaves',
    'athletic club': 'athletic bilbao', 'atletico madrid': 'athletico madrid',
    # 6.11.37: ESPN vs football-data.co.uk (Grecia) — fără alias meciul
    # Olympiacos–AEK Athens rămânea fără rating/pronostic.
    'olympiacos': 'olympiakos', 'aek athens': 'aek',
}


_team_key_cache = {}


def team_key(a, name):
    # 6.10.5: cache pe nume — indexarea a ~9.000 de rezultate istorice
    # recalcula normalizarea per meci și bloca răspunsurile.
    cached = _team_key_cache.get(name)
    if cached is not None:
        return cached
    base = a.canonical_team(name)
    # canonical_team păstrează '&'/'and' diferit între surse; uniformizăm.
    base = ' '.join(base.replace('&', ' and ').split())
    result = ALIASES.get(base, base)
    if len(_team_key_cache) < 5000:
        _team_key_cache[name] = result
    return result


def _same_match(a, home1, away1, home2, away2):
    return (team_key(a, home1) and team_key(a, home1) == team_key(a, home2)
            and team_key(a, away1) and team_key(a, away1) == team_key(a, away2))


# ---------------------------------------------------------------- HTTP (injectabil în teste)
_shared_client = {'loop': None, 'client': None}


def _client():
    # 6.10.5: client partajat. Crearea unui AsyncClient per cerere
    # încarcă contextul SSL sincron pe bucla de evenimente și bloca
    # răspunsurile taburilor câteva secunde la descărcările în lot.
    loop = asyncio.get_running_loop()
    if _shared_client['client'] is None or \
            _shared_client['loop'] is not loop or \
            _shared_client['client'].is_closed:
        _shared_client.update(
            loop=loop,
            client=httpx.AsyncClient(timeout=6, follow_redirects=True,
                                     trust_env=False))
    return _shared_client['client']


async def _http_get(url, params=None, headers=None, timeout=6):
    r = await _client().get(url, params=params or {},
                            headers=headers or {}, timeout=timeout)
    r.raise_for_status()
    return r


async def _http_json(url, params=None, headers=None):
    r = await _http_get(url, params, headers)
    return r.json()


async def _http_text(url, params=None, headers=None, timeout=6):
    r = await _http_get(url, params, headers, timeout=timeout)
    if len(r.content) > 5_000_000:
        raise ValueError('Răspuns prea mare')
    return r.content.decode('utf-8-sig', errors='replace')


LINEUP_WINDOW_MINUTES = 90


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
    league = raw.get('league') or {}
    country = raw.get('country') or {}
    if isinstance(country, str):
        country = {'name': country}
    return {'id': raw.get('id'), 'home_team': home, 'away_team': away,
            'home_id': (raw.get('homeTeam') or {}).get('id'),
            'away_id': (raw.get('awayTeam') or {}).get('id'),
            'kickoff': kickoff.isoformat(), 'state': description,
            'finished': description == 'Finished',
            'finished_extra': description in ('Finished after extra time',
                                              'Finished after penalties'),
            'score': list(score) if score else None,
            'league': league.get('name'), 'league_id': league.get('id'),
            'league_season': league.get('season'),
            'country': country.get('name') or league.get('country'),
            'country_code': country.get('code') or league.get('country_code'),
            'round': raw.get('round')}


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
        try:
            data = await _http_json(HIGHLIGHTLY_BASE + '/matches',
                                    {'date': day.isoformat(), 'timezone': 'Europe/Bucharest',
                                     'limit': 100, 'offset': offset},
                                    {'x-rapidapi-key': highlightly_key(a)})
        except Exception as exc:
            status = getattr(getattr(exc, 'response', None),
                             'status_code', None)
            if status in (401, 403):
                a.cache_write(key, [], 21600)
                return []
            raise
        batch = _hl_rows(data)
        rows.extend(x for x in (parse_highlightly_match(a, r) for r in batch) if x)
        if len(batch) < 100:
            break
        offset += 100
    if fetched:  # bugetul epuizat nu trebuie să otrăvească cache-ul
        a.cache_write(key, rows, 900)
    return rows


# Cupe importante (6.11.17): nume exacte normalizate + țară, ca să nu
# intre cupe de tineret/feminin/rezerve sau cupe minore cu nume generic.
# fdco = liga internă din football-data.co.uk folosită ca istoric gratuit
# pentru model; None = meciul se afișează, dar fără pronostic inventat.
IMPORTANT_CUPS = (
    # Europa / internațional cluburi
    (('champions league', 'uefa champions league'), None, None),
    (('europa league', 'uefa europa league'), None, None),
    (('conference league', 'uefa conference league',
      'uefa europa conference league'), None, None),
    (('uefa super cup', 'super cup uefa'), None, None),
    (('copa libertadores', 'libertadores'), None, None),
    (('copa sudamericana', 'sudamericana'), None, None),
    (('afc champions league', 'caf champions league',
      'concacaf champions cup', 'concacaf champions league',
      'fifa club world cup', 'club world cup',
      'fifa intercontinental cup', 'intercontinental cup'), None, None),
    # Anglia / Scoția / Țara Galilor / Irlanda
    (('fa cup',), ('england', 'gb eng', 'eng'), 'Premier League'),
    (('efl cup', 'league cup', 'carabao cup'),
     ('england', 'gb eng', 'eng'), 'Premier League'),
    (('community shield', 'fa community shield'),
     ('england', 'gb eng', 'eng'), 'Premier League'),
    (('scottish cup',), ('scotland', 'gb sct', 'sco'),
     'Scottish Premiership'),
    (('scottish league cup', 'league cup'),
     ('scotland', 'gb sct', 'sco'), 'Scottish Premiership'),
    (('welsh cup',), ('wales', 'gb wls', 'wal'), None),
    (('fai cup',), ('ireland', 'irl'), None),
    # Spania / Germania / Italia / Franța
    (('copa del rey',), ('spain', 'esp'), 'La Liga'),
    (('supercopa', 'supercopa de espana', 'spanish super cup',
      'super cup'), ('spain', 'esp'), 'La Liga'),
    (('dfb pokal', 'dfb cup', 'german cup'), ('germany', 'deu', 'ger'),
     'Bundesliga'),
    (('dfl supercup', 'german super cup', 'super cup'),
     ('germany', 'deu', 'ger'), 'Bundesliga'),
    (('coppa italia',), ('italy', 'ita'), 'Serie A'),
    (('supercoppa', 'supercoppa italiana', 'italian super cup',
      'super cup'), ('italy', 'ita'), 'Serie A'),
    (('coupe de france',), ('france', 'fra'), 'Ligue 1'),
    (('coupe de la ligue',), ('france', 'fra'), 'Ligue 1'),
    (('trophee des champions', 'french super cup', 'super cup'),
     ('france', 'fra'), 'Ligue 1'),
    # Portugalia / Olanda / Belgia / Turcia / Grecia
    (('taca de portugal', 'portuguese cup'), ('portugal', 'prt', 'por'),
     'Primeira Liga'),
    (('taca da liga', 'portuguese league cup'), ('portugal', 'prt', 'por'),
     'Primeira Liga'),
    (('supertaca', 'supertaca candido de oliveira',
      'portuguese super cup', 'super cup'), ('portugal', 'prt', 'por'),
     'Primeira Liga'),
    (('knvb beker', 'knvb cup', 'dutch cup'),
     ('netherlands', 'nld', 'ned'), 'Eredivisie'),
    (('johan cruyff shield', 'dutch super cup', 'super cup'),
     ('netherlands', 'nld', 'ned'), 'Eredivisie'),
    (('belgian cup', 'croky cup', 'beker van belgie', 'cup'),
     ('belgium', 'bel'), 'Belgian Pro League'),
    (('belgian super cup', 'super cup'), ('belgium', 'bel'),
     'Belgian Pro League'),
    (('turkish cup', 'turkiye kupasi', 'cup'),
     ('turkey', 'turkiye', 'tur'), 'Süper Lig'),
    (('turkish super cup', 'super cup'), ('turkey', 'turkiye', 'tur'),
     'Süper Lig'),
    (('greek cup', 'cup'), ('greece', 'grc', 'gre'), 'Super League Grecia'),
    # România și alte cupe naționale europene importante
    (('cupa romaniei', 'romanian cup', 'cup'),
     ('romania', 'rou', 'ro'), None),
    (('supercupa romaniei', 'romanian super cup', 'super cup'),
     ('romania', 'rou', 'ro'), None),
    (('austrian cup', 'ofb cup', 'cup'), ('austria', 'aut'), None),
    (('swiss cup', 'cup'), ('switzerland', 'che', 'sui'), None),
    (('croatian cup', 'cup'), ('croatia', 'hrv', 'cro'), None),
    (('serbian cup', 'cup'), ('serbia', 'srb'), None),
    (('polish cup', 'puchar polski', 'cup'), ('poland', 'pol'), None),
    (('czech cup', 'mol cup', 'cup'), ('czech republic', 'czechia', 'cze'),
     None),
    (('danish cup', 'cup'), ('denmark', 'dnk', 'den'), None),
    (('svenska cupen', 'swedish cup', 'cup'), ('sweden', 'swe'), None),
    (('norwegian cup', 'cup'), ('norway', 'nor'), None),
    (('finnish cup', 'suomen cup', 'cup'), ('finland', 'fin'), None),
    (('ukrainian cup', 'cup'), ('ukraine', 'ukr'), None),
    (('russian cup', 'cup'), ('russia', 'rus'), None),
    (('hungarian cup', 'magyar kupa', 'cup'), ('hungary', 'hun'), None),
    (('slovak cup', 'cup'), ('slovakia', 'svk'), None),
    (('slovenian cup', 'cup'), ('slovenia', 'svn'), None),
    (('bulgarian cup', 'cup'), ('bulgaria', 'bgr'), None),
    # America
    (('copa do brasil',), ('brazil', 'bra'), None),
    (('copa argentina',), ('argentina', 'arg'), None),
    (('us open cup', 'u s open cup'), ('usa', 'united states', 'us'), None),
    (('canadian championship',), ('canada', 'can'), None),
    (('copa mx', 'copa corona mx'), ('mexico', 'mex'), None),
)


def _cup_words(value):
    text = unicodedata.normalize('NFKD', str(value or ''))
    text = ''.join(c for c in text if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[a-z0-9]+', text.casefold()))


def important_cup(league, country=None, country_code=None):
    """Info cupă importantă sau None. Nume exact, fără fuzzy."""
    name = _cup_words(league)
    if not name:
        return None
    if any(x in name for x in ('women', 'femin', 'youth', 'reserve',
                               'u17', 'u18', 'u19', 'u20', 'u21', 'u23',
                               'junior', 'amateur')):
        return None
    places = {_cup_words(country), _cup_words(country_code)} - {''}
    for names, countries, fdco in IMPORTANT_CUPS:
        if name not in names:
            continue
        if name in ('cup', 'league cup', 'super cup') and not places:
            continue  # nume generic fără țară = ambiguu, nu-l ghicim
        if countries is None or not places or places.intersection(countries):
            return {'name': league, 'country': country,
                    'country_code': country_code, 'fdco_league': fdco}
    return None


async def highlightly_cup_matches(a, day):
    """Doar cupele importante ale zilei, în bugetul gratuit Highlightly.

    Programul complet al zilei poate avea sute de meciuri; citim până la
    10 pagini (paralel, max 3 odată), filtrăm strict cupele importante și
    cache-uim rezultatul filtrat 3 ore (15 min dacă paginarea e incompletă
    din cauza bugetului), ca refresh-urile dese să nu consume cota.
    Întoarce (rânduri, meta)."""
    if not highlightly_key(a):
        return [], {'returned': 0, 'pages': 0, 'complete': False,
                    'configured': False}
    key = a.cache_key('highlightly-cups-v1', {'day': day.isoformat()})
    cached = a.cache_read(key)
    if isinstance(cached, dict) and isinstance(cached.get('rows'), list):
        return cached['rows'], {**cached.get('meta', {}), 'cached': True}

    async def fetch(offset):
        if not _budget_take(a, 'highlightly', HIGHLIGHTLY_DAILY_LIMIT):
            return offset, None
        data = await _http_json(
            HIGHLIGHTLY_BASE + '/matches',
            {'date': day.isoformat(), 'timezone': 'Europe/Bucharest',
             'limit': 100, 'offset': offset},
            {'x-rapidapi-key': highlightly_key(a)})
        return offset, data

    try:
        _, first = await fetch(0)
    except Exception as exc:
        # 6.11.19: cheie respinsă (401/403) = pauză 6 ore, nu consumăm
        # bugetul gratuit la fiecare refresh automat.
        status = getattr(getattr(exc, 'response', None),
                         'status_code', None)
        meta = {'returned': 0, 'pages': 0, 'complete': False,
                'configured': True, 'error': type(exc).__name__,
                'http_status': status}
        a.cache_write(key, {'rows': [], 'meta': meta},
                      21600 if status in (401, 403) else 900)
        return [], meta
    if first is None:
        return [], {'returned': 0, 'pages': 0, 'complete': False,
                    'configured': True, 'budget_exhausted': True}
    batches = [_hl_rows(first)]
    pagination = first.get('pagination') if isinstance(first, dict) else None
    total = None
    if isinstance(pagination, dict):
        for field in ('total', 'totalItems', 'totalCount', 'count'):
            if isinstance(pagination.get(field), int):
                total = pagination[field]
                break
    pages_needed = min(10, max(1, -(-total // 100))) if total else (
        10 if len(batches[0]) >= 100 else 1)
    complete = pages_needed == 1 or (total is not None and total <= 1000)
    if pages_needed > 1:
        semaphore = asyncio.Semaphore(2)

        async def bounded(offset):
            async with semaphore:
                return await fetch(offset)

        results = await asyncio.gather(
            *(bounded(i * 100) for i in range(1, pages_needed)),
            return_exceptions=True)
        for item in results:
            if isinstance(item, Exception) or item[1] is None:
                complete = False
                continue
            batches.append(_hl_rows(item[1]))
        if any(len(batch) < 100 for batch in batches):
            complete = True  # ultima pagină parțială = program epuizat
    rows, seen, returned = [], set(), 0
    for batch in batches:
        returned += len(batch)
        for raw in batch:
            parsed = parse_highlightly_match(a, raw)
            if not parsed:
                continue
            info = important_cup(parsed.get('league'),
                                 parsed.get('country'),
                                 parsed.get('country_code'))
            if not info:
                continue
            identity = parsed.get('id') or (
                parsed['kickoff'], parsed['home_team'], parsed['away_team'])
            if identity in seen:
                continue
            seen.add(identity)
            rows.append({**parsed, 'cup': info})
    meta = {'returned': returned, 'pages': len(batches),
            'complete': bool(complete), 'configured': True,
            'total_reported': total}
    a.cache_write(key, {'rows': rows, 'meta': meta},
                  10800 if complete else 900 if rows else 120)
    return rows, meta


async def espn_cup_matches(a, day):
    return await _espn_matches(a, day, ESPN_CUPS, 'espn-cups-v2')


async def espn_league_matches(a, day):
    """Meciurile zilei din ligile mari, ESPN gratuit fără cheie."""
    return await _espn_matches(a, day, ESPN_LEAGUES, 'espn-leagues-v2')


# ESPN scoreboard (6.11.19): gratuit, fără cheie. Folosit doar pentru
# programul cupelor importante când Highlightly/API-Football nu răspund
# (cheia Highlightly configurată a fost respinsă HTTP 401 pe 15.12.2026).
# slug -> (nume afișat, țară pentru clasificare/istoric)
ESPN_CUPS = {
    'eng.fa': ('FA Cup', 'England'),
    'eng.league_cup': ('EFL Cup', 'England'),
    'esp.copa_del_rey': ('Copa del Rey', 'Spain'),
    'esp.super_cup': ('Supercopa', 'Spain'),
    'ger.dfb_pokal': ('DFB Pokal', 'Germany'),
    'ger.super_cup': ('DFL Supercup', 'Germany'),
    'ita.coppa_italia': ('Coppa Italia', 'Italy'),
    'ita.super_cup': ('Supercoppa', 'Italy'),
    'fra.coupe_de_france': ('Coupe de France', 'France'),
    'fra.super_cup': ('Trophée des Champions', 'France'),
    'por.taca.portugal': ('Taça de Portugal', 'Portugal'),
    'ned.cup': ('KNVB Cup', 'Netherlands'),
    'mex.copa_mx': ('Copa MX', 'Mexico'),
    'uefa.super_cup': ('UEFA Super Cup', None),
    'conmebol.libertadores': ('Copa Libertadores', None),
    'conmebol.sudamericana': ('Copa Sudamericana', None),
    'afc.champions': ('AFC Champions League', None),
    'caf.champions': ('CAF Champions League', None),
}

# ESPN ligi (6.11.26): gratuit, fără cheie. Programul ligilor mari vine
# implicit de la ESPN când cheile football-data/API-Football lipsesc
# (ex. pe Vercel, unde env-ul din Render nu s-a transferat); istoricul
# pentru model vine din football-data.co.uk (FDCO), tot gratuit.
# slug -> (nume ligă FDCO, țară)
ESPN_LEAGUES = {
    'eng.1': ('Premier League', 'England'),
    'eng.2': ('Championship', 'England'),
    'eng.3': ('League One', 'England'),
    'eng.4': ('League Two', 'England'),
    'esp.1': ('La Liga', 'Spain'),
    'esp.2': ('Segunda División', 'Spain'),
    'ger.1': ('Bundesliga', 'Germany'),
    'ger.2': ('2. Bundesliga', 'Germany'),
    'ita.1': ('Serie A', 'Italy'),
    'ita.2': ('Serie B', 'Italy'),
    'fra.1': ('Ligue 1', 'France'),
    'fra.2': ('Ligue 2', 'France'),
    'ned.1': ('Eredivisie', 'Netherlands'),
    'por.1': ('Primeira Liga', 'Portugal'),
    'bel.1': ('Belgian Pro League', 'Belgium'),
    'tur.1': ('Süper Lig', 'Turkey'),
    'sco.1': ('Scottish Premiership', 'Scotland'),
    'gre.1': ('Super League Grecia', 'Greece'),
}

ESPN_BASE = 'https://site.api.espn.com/apis/site/v2/sports/soccer'
ESPN_HEADERS = {'User-Agent': 'Mozilla/5.0'}  # UA descriptiv = 403


def parse_espn_event(a, slug, event):
    """Eveniment ESPN -> rând normalizat ca Highlightly, sau None."""
    if not isinstance(event, dict) or slug not in ESPN_CUPS \
            and slug not in ESPN_LEAGUES:
        return None
    if slug in ESPN_LEAGUES:
        name, country = ESPN_LEAGUES[slug]
        info = None
    else:
        name, country = ESPN_CUPS[slug]
        info = important_cup(name, country)
        if not info:
            return None
    competitions = event.get('competitions') or []
    comp = competitions[0] if competitions else {}
    competitors = comp.get('competitors') or []
    sides = {}
    for item in competitors:
        if isinstance(item, dict) and item.get('homeAway') in ('home', 'away'):
            sides[item['homeAway']] = item
    if set(sides) != {'home', 'away'}:
        return None
    kickoff = a.utc(event.get('date') or comp.get('date'))
    home = ((sides['home'].get('team') or {}).get('displayName') or '').strip()
    away = ((sides['away'].get('team') or {}).get('displayName') or '').strip()
    if not kickoff or not home or not away:
        return None
    status = (comp.get('status') or {}).get('type') or {}
    state_name = str(status.get('name') or '')
    state = str(status.get('state') or '')
    completed = bool(status.get('completed')) or state == 'post'
    extra = any(x in state_name for x in ('PEN', 'AET', 'EXTRA')) or \
        'pens' in str(status.get('detail') or '').casefold()
    score = None
    if completed and not extra:
        try:
            score = [int(sides['home'].get('score')),
                     int(sides['away'].get('score'))]
        except (TypeError, ValueError):
            score = None
    description = ('Finished' if completed and not extra else
                   'Finished after penalties' if completed else
                   'In progress' if state == 'in' else 'Not started')
    if 'POSTPONED' in state_name:
        description = 'Postponed'
    elif 'CANCEL' in state_name:
        description = 'Cancelled'
    return {'id': event.get('id'), 'home_team': home, 'away_team': away,
            'home_id': sides['home'].get('id'),
            'away_id': sides['away'].get('id'),
            'kickoff': kickoff.isoformat(), 'state': description,
            'finished': description == 'Finished',
            'finished_extra': completed and extra,
            'score': score, 'league': name, 'league_id': slug,
            'league_season': None, 'country': country,
            'country_code': None,
            'round': comp.get('altGameNote'), 'cup': info,
            'espn_league': name if slug in ESPN_LEAGUES else None,
            'source': 'ESPN'}


# 6.11.37: numele competiției din altGameNote (endpointul „all”) -> slug.
ESPN_ALT_NAMES = {
    'english premier league': 'eng.1', 'premier league': 'eng.1',
    'efl championship': 'eng.2', 'english league championship': 'eng.2',
    'efl league one': 'eng.3', 'efl league two': 'eng.4',
    'spanish laliga': 'esp.1', 'laliga': 'esp.1', 'la liga': 'esp.1',
    'spanish laliga 2': 'esp.2', 'laliga 2': 'esp.2',
    'german bundesliga': 'ger.1', 'bundesliga': 'ger.1',
    'german 2. bundesliga': 'ger.2', '2. bundesliga': 'ger.2',
    'italian serie a': 'ita.1', 'serie a': 'ita.1',
    'italian serie b': 'ita.2', 'serie b': 'ita.2',
    'french ligue 1': 'fra.1', 'ligue 1': 'fra.1',
    'french ligue 2': 'fra.2', 'ligue 2': 'fra.2',
    'dutch eredivisie': 'ned.1', 'eredivisie': 'ned.1',
    'liga portugal': 'por.1', 'portuguese primeira liga': 'por.1',
    'belgian pro league': 'bel.1', 'belgian first division a': 'bel.1',
    'turkish super lig': 'tur.1', 'super lig': 'tur.1',
    'scottish premiership': 'sco.1',
    'greek super league': 'gre.1',
    'english fa cup': 'eng.fa', 'fa cup': 'eng.fa',
    'english carabao cup': 'eng.league_cup', 'carabao cup': 'eng.league_cup',
    'efl cup': 'eng.league_cup',
    'spanish copa del rey': 'esp.copa_del_rey', 'copa del rey': 'esp.copa_del_rey',
    'spanish supercopa': 'esp.super_cup', 'supercopa de espana': 'esp.super_cup',
    'german dfb pokal': 'ger.dfb_pokal', 'dfb pokal': 'ger.dfb_pokal',
    'german super cup': 'ger.super_cup', 'dfl supercup': 'ger.super_cup',
    'italian coppa italia': 'ita.coppa_italia', 'coppa italia': 'ita.coppa_italia',
    'italian supercoppa': 'ita.super_cup', 'supercoppa italiana': 'ita.super_cup',
    'french coupe de france': 'fra.coupe_de_france',
    'coupe de france': 'fra.coupe_de_france',
    'french trophee des champions': 'fra.super_cup',
    'portuguese taca de portugal': 'por.taca.portugal',
    'taca de portugal': 'por.taca.portugal',
    'dutch knvb cup': 'ned.cup', 'knvb cup': 'ned.cup',
    'uefa super cup': 'uefa.super_cup',
    'conmebol libertadores': 'conmebol.libertadores',
    'copa libertadores': 'conmebol.libertadores',
    'conmebol sudamericana': 'conmebol.sudamericana',
    'copa sudamericana': 'conmebol.sudamericana',
    'afc champions league': 'afc.champions',
    'caf champions league': 'caf.champions',
}


async def _espn_all_events(day):
    """O singură cerere ESPN pentru toate meciurile zilei (6.11.37).

    Înainte: 36 de cereri (câte una per ligă/cupă) — IP-ul Vercel era
    limitat tranzitoriu și actualizarea eșua. Endpointul „all” aduce
    tot programul într-o cerere; filtrăm local după competiție."""
    hosts = [ESPN_BASE,
             'https://site.web.api.espn.com/apis/site/v2/sports/soccer',
             ESPN_BASE]
    last = None
    for attempt, base in enumerate(hosts):
        try:
            r = await _http_get(f'{base}/all/scoreboard',
                                {'dates': day.strftime('%Y%m%d'),
                                 'limit': 500},
                                ESPN_HEADERS, timeout=12)
            data = r.json()
            events = data.get('events') if isinstance(data, dict) else None
            if isinstance(events, list):
                return events
            last = ValueError('format ESPN invalid')
        except Exception as exc:
            last = exc
        if attempt < len(hosts) - 1:
            await asyncio.sleep(0.6 * (attempt + 1))
    raise last


# 6.11.37: rezervă gratuită TheSportsDB (cheie test publică „123”) când
# ESPN e blocat/limitat de pe IP-ul Vercel. slug ESPN -> idLeague.
TSDB_LEAGUES = {
    'eng.1': 4328, 'eng.2': 4329, 'eng.3': 4396, 'eng.4': 4397,
    'esp.1': 4335, 'esp.2': 4400, 'ger.1': 4331, 'ger.2': 4399,
    'ita.1': 4332, 'fra.1': 4334, 'fra.2': 4401, 'ned.1': 4337,
    'bel.1': 4338, 'tur.1': 4339, 'sco.1': 4330, 'gre.1': 4336,
    'eng.league_cup': 4570, 'esp.copa_del_rey': 4483,
    'ger.dfb_pokal': 4485, 'ita.coppa_italia': 4506,
    'fra.coupe_de_france': 4484,
}


async def _tsdb_matches(a, day, slugs):
    """Meciurile zilei din TheSportsDB gratuit, format ca ESPN."""
    wanted = {slug: TSDB_LEAGUES[slug] for slug in slugs
              if slug in TSDB_LEAGUES}
    if not wanted:
        return []
    semaphore = asyncio.Semaphore(10)

    async def fetch(slug, league_id, kind):
        async with semaphore:
            try:
                data = await _http_json(
                    'https://www.thesportsdb.com/api/v1/json/123/'
                    f'events{kind}league.php', {'id': league_id},
                    {'User-Agent': 'Mozilla/5.0'})
            except Exception:
                return []
            out = []
            for e in (data or {}).get('events') or []:
                ts = str(e.get('strTimestamp') or '')
                kickoff = a.utc(ts + '+00:00' if ts and '+' not in ts
                                and not ts.endswith('Z') else ts)
                home = (e.get('strHomeTeam') or '').strip()
                away = (e.get('strAwayTeam') or '').strip()
                if not kickoff or not home or not away:
                    continue
                if kickoff.astimezone(a.LOCAL_TZ).date() != day:
                    continue
                name, country = (ESPN_LEAGUES.get(slug)
                                 or ESPN_CUPS.get(slug))
                status = str(e.get('strStatus') or '')
                finished = status in ('FT', 'AET', 'PEN', 'Match Finished')
                score = None
                if finished and status == 'FT':
                    try:
                        score = [int(e['intHomeScore']),
                                 int(e['intAwayScore'])]
                    except (KeyError, TypeError, ValueError):
                        score = None
                out.append({
                    'id': e.get('idEvent'), 'home_team': home,
                    'away_team': away, 'home_id': e.get('idHomeTeam'),
                    'away_id': e.get('idAwayTeam'),
                    'kickoff': kickoff.isoformat(),
                    'state': 'Finished' if finished else 'Not started',
                    'finished': bool(score), 'finished_extra': False,
                    'score': score, 'league': name, 'league_id': slug,
                    'league_season': None, 'country': country,
                    'country_code': None, 'round': e.get('intRound'),
                    'cup': important_cup(name, country)
                    if slug in ESPN_CUPS else None,
                    'espn_league': name if slug in ESPN_LEAGUES else None,
                    'source': 'ESPN'})
            return out

    batches = await asyncio.gather(*(
        fetch(slug, lid, kind) for slug, lid in wanted.items()
        for kind in ('next', 'past')))
    seen, rows = set(), []
    for batch in batches:
        for row in batch:
            key = (row['home_team'], row['away_team'], row['kickoff'])
            if key not in seen:
                seen.add(key); rows.append(row)
    return rows


async def _espn_matches(a, day, slugs, cache_name):
    """Cupele importante ale zilei de la ESPN (gratuit, fără cheie).

    Cache 3 ore dacă toate slug-urile răspund, 15 min dacă parțial.
    Întoarce (rânduri, meta); nu ridică excepții la eșec parțial."""
    key = a.cache_key(cache_name, {'day': day.isoformat()})
    cached = a.cache_read(key)
    if isinstance(cached, dict) and isinstance(cached.get('rows'), list):
        return cached['rows'], {**cached.get('meta', {}), 'cached': True}
    try:
        all_key = a.cache_key('espn-all-v1', {'day': day.isoformat()})
        events = a.cache_read(all_key)
        if not isinstance(events, list):
            events = await _espn_all_events(day)
            a.cache_write(all_key, events, 10800)
        rows = []
        for event in events:
            comps = event.get('competitions') or []
            note = str((comps[0] if comps else {}).get('altGameNote')
                       or '').split(',')[0].strip().casefold()
            slug = ESPN_ALT_NAMES.get(note)
            if slug not in slugs:
                continue
            parsed = parse_espn_event(a, slug, event)
            if parsed:
                rows.append(parsed)
        meta = {'returned': len(events), 'cups': len(rows),
                'matches': len(rows), 'complete': True, 'failures': 0}
        a.cache_write(key, {'rows': rows, 'meta': meta}, 10800)
        return rows, meta
    except Exception:
        pass  # rezervă: TheSportsDB, apoi cererile per slug
    try:
        tsdb_rows = await _tsdb_matches(a, day, slugs)
    except Exception:
        tsdb_rows = []
    if tsdb_rows:
        meta = {'returned': len(tsdb_rows), 'cups': len(tsdb_rows),
                'matches': len(tsdb_rows), 'complete': False,
                'failures': 0, 'fallback': 'TheSportsDB'}
        a.cache_write(key, {'rows': tsdb_rows, 'meta': meta}, 3600)
        return tsdb_rows, meta
    semaphore = asyncio.Semaphore(12)

    async def fetch(slug):
        # 6.11.37: ESPN cade tranzitoriu (timeout/403) mai ales dimineața
        # cu 36 de slug-uri deodată; reîncercăm de 3 ori, alternativ pe
        # gazda de rezervă site.web.api.espn.com, cu pauză scurtă.
        hosts = [ESPN_BASE]
        last = None
        async with semaphore:
            for attempt, base in enumerate(hosts):
                try:
                    r = await _http_get(
                        f'{base}/{slug}/scoreboard',
                        {'dates': day.strftime('%Y%m%d')},
                        ESPN_HEADERS, timeout=6)
                    return slug, r.json()
                except Exception as exc:
                    last = exc
                    if attempt < len(hosts) - 1:
                        await asyncio.sleep(0.6 * (attempt + 1))
        raise last

    results = await asyncio.gather(
        *(fetch(slug) for slug in slugs), return_exceptions=True)
    rows, failures, returned = [], 0, 0
    for item in results:
        if isinstance(item, Exception):
            failures += 1
            continue
        slug, data = item
        events = data.get('events') if isinstance(data, dict) else None
        if not isinstance(events, list):
            failures += 1
            continue
        returned += len(events)
        for event in events:
            parsed = parse_espn_event(a, slug, event)
            if parsed:
                rows.append(parsed)
    complete = failures == 0
    meta = {'returned': returned, 'cups': len(rows),
            'matches': len(rows),
            'complete': complete, 'failures': failures}
    if complete:
        a.cache_write(key, {'rows': rows, 'meta': meta}, 10800)
    elif rows:
        # Parțial dar util: cache scurt, ca următoarea actualizare să
        # poată completa programul fără să aștepte 15 minute.
        a.cache_write(key, {'rows': rows, 'meta': meta}, 300)
    else:
        # 6.11.37: eșec total NU se cache-uiește (înainte golul rămânea
        # 15 min și actualizarea eșua vizibil cu „ESPN indisponibil").
        # Servim ultimul set bun expirat, dacă există.
        stale = a.cache_read_stale(key)
        if isinstance(stale, dict) and stale.get('rows'):
            return stale['rows'], {**stale.get('meta', {}),
                                    'cached': True, 'stale': True,
                                    'complete': False}
    return rows, meta


async def espn_settle(a):
    """Evaluează pronosticurile PENDING din meciuri ESPN terminate.

    6.11.37: înainte evaluarea știa doar football-data.org/Highlightly,
    deci biletele din ESPN (ex. Supercoppa) rămâneau PENDING la nesfârșit.
    Potrivire strictă: aceleași echipe (team_key) + start ±2h, scor final
    regulamentar (fără prelungiri/penalty-uri)."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    with a.db() as con:
        pending = [dict(r) for r in con.execute(
            """SELECT id,match_id,kickoff,home_team,away_team,market,selection
               FROM predictions WHERE status='PENDING'
               AND julianday(kickoff) <= julianday('now')
               AND julianday(source_updated) < julianday(kickoff)
               AND julianday(created_at) < julianday(kickoff)""")]
    if not pending:
        return 0
    days = sorted({(a.utc(r['kickoff']).astimezone(a.LOCAL_TZ).date())
                   for r in pending if a.utc(r['kickoff'])})
    days = [d for d in days if d >= now.astimezone(a.LOCAL_TZ).date()
            - timedelta(days=7)]
    finished = []
    for day in days:
        for fetch in (espn_cup_matches, espn_league_matches):
            try:
                rows, _meta = await fetch(a, day)
            except Exception:
                continue
            finished.extend(r for r in rows
                            if r.get('finished') and r.get('score'))
    changed = 0
    with a.db() as con:
        for row in pending:
            kickoff = a.utc(row['kickoff'])
            if not kickoff:
                continue
            matches = [r for r in finished
                       if a.utc(r.get('kickoff'))
                       and abs((a.utc(r['kickoff']) - kickoff).total_seconds())
                       <= 2 * 3600
                       and _same_match(a, row['home_team'], row['away_team'],
                                       r.get('home_team'), r.get('away_team'))]
            if len(matches) != 1:
                continue
            hg, ag = matches[0]['score']
            won = a.prediction_won(row['market'], row['selection'], hg, ag)
            if won is None:
                continue
            changed += con.execute(
                """UPDATE predictions SET status=?,actual_result=?
                   WHERE id=? AND status='PENDING'""",
                ('WON' if won else 'LOST', f'{hg}-{ag}', row['id'])).rowcount
    return changed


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


def _hl_player_name(row):
    if isinstance(row, str):
        return row.strip() or None
    if not isinstance(row, dict):
        return None
    for k in ('name', 'shortName', 'playerName', 'fullName', 'displayName'):
        v = row.get(k)
        if isinstance(v, str) and v.strip() and not v.startswith('http'):
            return v.strip()
    player = row.get('player')
    if isinstance(player, dict):
        return _hl_player_name(player)
    if isinstance(player, str) and player.strip():
        return player.strip()
    return None


def _hl_players(block):
    players = []
    if isinstance(block, dict):
        # ex. {"goalkeeper": {...}, "defenders": [...]} sau {"players": [...]}
        for v in block.values():
            players.extend(_hl_players(v))
        return players
    for row in block or []:
        if isinstance(row, (list, dict)) and not _hl_player_name(row):
            players.extend(_hl_players(row))
        else:
            name = _hl_player_name(row)
            if name:
                players.append(name)
    # Deduplicare stabilă (aceeași listă poate apărea în două câmpuri).
    return list(dict.fromkeys(players))


_LINEUP_PLAYER_FIELDS = ('initialLineup', 'startingLineup', 'startingXI',
                         'startXI', 'initial_lineup', 'starting_lineup',
                         'lineup', 'players', 'firstTeam', 'startingPlayers')
_LINEUP_SIDES = (('home', ('homeTeam', 'home_team', 'home')),
                 ('away', ('awayTeam', 'away_team', 'away')))


def _hl_team_name(team, hint=None):
    if isinstance(team, dict):
        nested = team.get('team')
        candidates = [team.get(k) for k in
                      ('name', 'teamName', 'displayName', 'shortName')]
        if isinstance(nested, dict):
            candidates += [nested.get(k) for k in
                           ('name', 'teamName', 'displayName', 'shortName')]
        elif isinstance(nested, str):
            candidates.append(nested)
        for v in candidates:
            # 6.10.9: câmpul name poate conține un URL de logo la
            # Highlightly; nu e un nume de echipă.
            if isinstance(v, str) and v.strip() and not v.startswith('http'):
                return v.strip()
    return hint


def _hl_lineup_row(team, side=None, hint=None):
    if not isinstance(team, dict):
        return None
    players = []
    for field in _LINEUP_PLAYER_FIELDS:
        players = _hl_players(team.get(field))
        if players:
            break
    name = _hl_team_name(team, hint)
    if not players or not name:
        return None
    coach = team.get('coach') or team.get('manager')
    return {'team': name, 'side': side,
            'formation': team.get('formation') or team.get('system'),
            'coach': coach.get('name') if isinstance(coach, dict) else coach,
            'players': players, 'starters': len(players),
            'confirmed': True, 'source': 'Highlightly'}


def parse_lineups(data, home=None, away=None):
    """Echipe de start Highlightly, tolerant la formate alternative.

    6.10.9: înainte se accepta doar {homeTeam/awayTeam: {name,
    initialLineup}}; orice înveliș (data/response/lineups), chei
    home/away, câmpuri startingXI/startXI/lineup, jucători ca șiruri
    sau nume-echipă URL făceau echipele publicate invizibile.
    """
    hints = {'home': home, 'away': away}
    out, seen = [], set()

    def add(row):
        if row and (row.get('side'), row['team']) not in seen:
            seen.add((row.get('side'), row['team']))
            out.append(row)

    def walk(node, depth=0):
        if depth > 4 or len(out) >= 2:
            return
        if isinstance(node, list):
            for item in node:
                # Listă de echipe: [{team: {...}, startXI: [...]}, ...]
                row = _hl_lineup_row(item)
                if row:
                    add(row)
                else:
                    walk(item, depth + 1)
            return
        if not isinstance(node, dict):
            return
        found_side = False
        for side, keys in _LINEUP_SIDES:
            for k in keys:
                if isinstance(node.get(k), dict):
                    row = _hl_lineup_row(node[k], side, hints[side])
                    if row:
                        add(row)
                        found_side = True
                    break
        if found_side:
            return
        row = _hl_lineup_row(node)
        if row:
            add(row)
            return
        for k in ('data', 'response', 'result', 'lineups', 'match'):
            if k in node:
                walk(node[k], depth + 1)

    walk(data)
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


def _lineup_empty_ttl(kickoff, now=None):
    """Cât ținem un răspuns gol de echipe de start (6.10.9).

    Endpoint-ul Highlightly /lineups e documentat ca disponibil doar
    de la 40 de minute înainte de start, cu refresh la 15 minute.
    Înainte cache-uiam golul 10 minute: o verificare la T-41 (echipele
    oficiale deja afișate în altă parte, endpoint-ul încă gol) bloca
    mesajul „nepublicate” până la ~T-31. Acum în ultimele 60 de
    minute reîncercăm la 3 minute, în fereastra de 90 la 5 minute.
    """
    now = now or datetime.now(timezone.utc)
    minutes = (kickoff - now).total_seconds() / 60 if kickoff else 999
    if minutes <= 60:
        return 180
    if minutes <= LINEUP_WINDOW_MINUTES:
        return 300
    return 600


async def highlightly_context(a, match, now=None):
    """Echipe de start + accidentări pentru un meci din programul zilei.

    6.10.9: `status` distinge explicit:
    - 'published': cel puțin o echipă de start citită;
    - 'unpublished': sursa a răspuns, dar fără echipe (încă);
    - 'unverified': nu am putut verifica (sursă picată, meci
      neasociat, buget epuizat) — nu înseamnă „nepublicate”.
    """
    if not highlightly_key(a):
        return None
    now = now or datetime.now(timezone.utc)
    kickoff = a.utc(match.get('utcDate') or match.get('kickoff'))
    home = (match.get('homeTeam') or {}).get('name') or match.get('home_team')
    away = (match.get('awayTeam') or {}).get('name') or match.get('away_team')
    if not kickoff or not home or not away:
        return None
    minutes = (kickoff - now).total_seconds() / 60
    day = kickoff.astimezone(a.LOCAL_TZ).date()
    try:
        rows = await highlightly_matches(a, day)
    except Exception:
        return {'source': 'Highlightly', 'lineups': [], 'injuries': [],
                'status': 'unverified',
                'notice': 'Highlightly momentan indisponibil.'}
    found = find_highlightly(a, rows, home, away, kickoff)
    if (not found or not found.get('id')) and minutes <= LINEUP_WINDOW_MINUTES:
        # Lista zilei e cache-uită 15 min; în fereastra de verificare o
        # reîmprospătăm o dată, ca asocierea să nu rateze meciul.
        try:
            rows = await highlightly_matches(a, day, force=True)
            found = find_highlightly(a, rows, home, away, kickoff)
        except Exception:
            pass
    if not found or not found.get('id'):
        return {'source': 'Highlightly', 'lineups': [], 'injuries': [],
                'status': 'unverified',
                'notice': 'Meciul nu a fost asociat unic în Highlightly.'}
    mid = found['id']
    result = {'source': 'Highlightly', 'lineups': [], 'injuries': [],
              'referee': None, 'notice': None, 'status': 'unverified'}
    # Echipe de start: disponibile de regulă cu ~40 min înainte de start.
    key = a.cache_key('highlightly-lineups-v2', {'id': mid})
    cached = a.cache_read(key)
    verified = cached is not None
    if cached is None:
        if _budget_take(a, 'highlightly', HIGHLIGHTLY_DAILY_LIMIT):
            try:
                cached = parse_lineups(await _http_json(
                    f'{HIGHLIGHTLY_BASE}/lineups/{mid}', {},
                    {'x-rapidapi-key': highlightly_key(a)}), home, away)
                verified = True
            except Exception:
                cached = []
                # Eșecul de rețea nu e „nepublicate”: cache foarte
                # scurt, doar ca să nu lovim sursa în buclă.
                a.cache_write(key, cached, 120)
            else:
                # Ambele echipe: nu se mai schimbă, cache lung. Gol:
                # reîncercare frecventă în ultimele 60 de minute.
                ttl = 21600 if len(cached or []) >= 2 else \
                    900 if cached else _lineup_empty_ttl(kickoff, now)
                a.cache_write(key, cached, ttl)
        else:
            cached = []
    result['lineups'] = cached or []
    # Accidentări + echipe din detaliul meciului, dacă furnizorul le
    # include (unele răspunsuri pun lineups în detaliu, nu în /lineups).
    key = a.cache_key('highlightly-detail-v1', {'id': mid})
    cached = a.cache_read(key)
    if cached is None and _budget_take(a, 'highlightly', HIGHLIGHTLY_DAILY_LIMIT):
        try:
            detail = await _http_json(f'{HIGHLIGHTLY_BASE}/matches/{mid}', {},
                                      {'x-rapidapi-key': highlightly_key(a)})
            cached = {'injuries': parse_injuries(detail, home, away),
                      'referee': parse_referee(detail),
                      'lineups': parse_lineups(detail, home, away)}
        except Exception:
            cached = {'injuries': [], 'referee': None, 'lineups': []}
        a.cache_write(key, cached, 3600 if cached.get('lineups') else 600)
    if isinstance(cached, list):  # cache vechi, doar accidentări
        cached = {'injuries': cached, 'referee': None, 'lineups': []}
    result['injuries'] = (cached or {}).get('injuries') or []
    result['referee'] = (cached or {}).get('referee')
    if not result['lineups'] and (cached or {}).get('lineups'):
        result['lineups'] = cached['lineups']
        verified = True
    if result['lineups']:
        result['status'] = 'published'
    elif verified:
        result['status'] = 'unpublished'
        result['notice'] = ('Highlightly: echipele de start nu sunt încă '
                            'publicate în sursă pentru acest meci.')
    else:
        result['status'] = 'unverified'
        result['notice'] = ('Nu am putut verifica echipele de start în '
                            'Highlightly momentan.')
    return result


# ------------------------------------------------- risc echipe de start (6.7.0)


def _relevant_sides(selection):
    """Echipele ale căror absențe contează pentru selecție."""
    sel = str(selection or '').strip()
    if sel in ('Home Over 0.5', 'Gazdele marchează', '1', '1X'):
        return ('home',)
    if sel in ('Away Over 0.5', 'Oaspeții marchează', '2', 'X2'):
        return ('away',)
    return ('home', 'away')  # Over/Under, BTTS, X, 12: contează ambele


def assess_lineup_risk(a, item, context, now=None):
    """Nivel de risc din echipele de start/accidentări Highlightly.

    Nu inventează absențe: fără date despre lotul obișnuit nu putem spune
    cine lipsește din primul 11, deci semnalul este echipe publicate sau
    nu + accidentările raportate explicit de furnizor. Selecțiile nu se
    schimbă; doar se marchează riscul, cu motiv în română.
    """
    now = now or datetime.now(timezone.utc)
    kickoff = a.utc(item.get('kickoff'))
    base = {'source': 'Highlightly', 'checked_at': now.isoformat(),
            'window_minutes': LINEUP_WINDOW_MINUTES}
    if not kickoff:
        return {**base, 'level': 'necunoscut', 'label': 'Risc necunoscut',
                'reason': 'Ora de start nu este cunoscută; verificarea echipelor nu se poate face.',
                'minutes_to_kickoff': None, 'lineups_published': 0, 'injuries': []}
    minutes = (kickoff - now).total_seconds() / 60
    base['minutes_to_kickoff'] = round(minutes)
    if minutes <= 0:
        return {**base, 'level': 'necunoscut', 'label': 'Meci început',
                'reason': 'Meciul a început; verificarea echipelor de start nu mai este relevantă.',
                'lineups_published': 0, 'injuries': []}
    if minutes > LINEUP_WINDOW_MINUTES:
        return {**base, 'level': 'in_asteptare', 'label': 'Verificare în așteptare',
                'reason': (f'Echipele de start se verifică în ultimele '
                           f'{LINEUP_WINDOW_MINUTES} de minute înainte de start '
                           f'(mai sunt circa {round(minutes)} minute).'),
                'lineups_published': 0, 'injuries': []}
    if context is None:
        return {**base, 'level': 'necunoscut', 'label': 'Risc necunoscut',
                'reason': 'Highlightly nu este configurat; echipele de start nu pot fi verificate.',
                'lineups_published': 0, 'injuries': []}
    home, away = item.get('home_team'), item.get('away_team')
    lineups = context.get('lineups') or []
    published = {}
    for side, team in (('home', home), ('away', away)):
        for row in lineups:
            # 6.10.9: întâi potrivirea pe parte (home/away din răspuns),
            # apoi pe nume — numele poate veni în alt format.
            if row.get('side') == side or (
                    team_key(a, row.get('team'))
                    and team_key(a, row.get('team')) == team_key(a, team)):
                published[side] = row
    injuries = context.get('injuries') or []
    sides = _relevant_sides(item.get('selection'))
    relevant, unknown_team = [], 0
    for inj in injuries:
        team = inj.get('team')
        if not team:
            unknown_team += 1
            continue
        for side, name in (('home', home), ('away', away)):
            if side in sides and team_key(a, team) == team_key(a, name):
                relevant.append(inj)
    names = [f"{x.get('player')} ({x.get('team')})" for x in relevant if x.get('player')]
    incomplete = [side for side, row in published.items()
                  if len(row.get('players') or []) < 11]
    formations = {side: {'team': row.get('team'),
                         'formation': row.get('formation'),
                         'starters': len(row.get('players') or []),
                         'players': row.get('players') or []}
                  for side, row in published.items()}
    result = {**base, 'lineups_published': len(published),
              'formations': formations,
              'injuries': relevant, 'injury_names': names}
    if not published and not injuries:
        # 6.10.9: „nu am putut verifica” (sursă picată, meci neasociat,
        # buget) nu e „nepublicate” și nu produce risc ridicat fals.
        # Endpoint-ul Highlightly e disponibil doar de la T-40, deci
        # înainte de asta golul e așteptat, nu un semnal de risc.
        status = context.get('status')
        if status == 'unverified' or (status is None and context.get('notice')
                                      and 'nu sunt încă' not in str(context.get('notice'))):
            return {**result, 'level': 'necunoscut', 'label': 'Risc necunoscut',
                    'reason': ('Nu am putut verifica echipele de start în '
                               'Highlightly momentan; verificarea se '
                               'reîncearcă automat.')}
        if minutes > 40:
            return {**result, 'level': 'in_asteptare',
                    'label': 'Verificare în așteptare',
                    'reason': ('Echipele de start se publică de regulă cu '
                               'circa 40 de minute înainte de start; '
                               'verificarea continuă automat.')}
        level = 'ridicat' if minutes <= 25 else 'mediu'
        return {**result, 'level': level,
                'label': 'Risc ridicat' if level == 'ridicat' else 'Risc mediu',
                'reason': (f'Echipele de start nu sunt încă publicate în '
                           f'Highlightly cu {round(minutes)} minute înainte '
                           f'de start; selecția rămâne, dar prudență crescută.')}
    if len(relevant) >= 3:
        return {**result, 'level': 'ridicat', 'label': 'Risc ridicat',
                'reason': (f'{len(relevant)} accidentări raportate la echipa '
                           f'relevantă pentru selecție: {", ".join(names)}.')}
    if len(published) < 2 or incomplete or relevant or unknown_team:
        bits = []
        if len(published) < 2:
            bits.append('doar o echipă de start este publicată' if published
                        else 'echipele de start nu sunt încă publicate')
        if incomplete:
            bits.append('o formație publicată pare incompletă')
        if relevant:
            bits.append(f'accidentări raportate: {", ".join(names)}')
        if unknown_team:
            bits.append(f'{unknown_team} accidentări fără echipă precizată')
        return {**result, 'level': 'mediu', 'label': 'Risc mediu',
                'reason': ('; '.join(bits))[:1].upper() + ('; '.join(bits))[1:] + '.'}
    bits = []
    for side in ('home', 'away'):
        f = formations.get(side) or {}
        if f:
            bits.append(f"{f.get('team')}: {f.get('formation') or 'formație'}"
                        f" ({f.get('starters')} titulari)")
    return {**result, 'level': 'scazut', 'label': 'Risc scăzut',
            'reason': ('Ambele echipe de start sunt publicate'
                       + (f" ({'; '.join(bits)})" if bits else '')
                       + ' și nu sunt raportate accidentări la echipele '
                         'relevante.')}


async def annotate_lineup_risk(a, items, now=None, max_matches=20):
    """Adaugă `lineup_risk` selecțiilor/pronosticurilor de azi.

    Apeluri Highlightly doar pentru meciuri distincte din fereastra de
    90 de minute, în bugetul existent de 60/zi și cu cache-ul existent;
    în afara ferestrei nu se face niciun apel. Nu schimbă selecțiile.
    """
    now = now or datetime.now(timezone.utc)
    contexts = {}
    for item in items or []:
        kickoff = a.utc(item.get('kickoff'))
        minutes = (kickoff - now).total_seconds() / 60 if kickoff else None
        if minutes is None or minutes <= 0 or minutes > LINEUP_WINDOW_MINUTES:
            item['lineup_risk'] = assess_lineup_risk(a, item, None, now)
            continue
        key = (team_key(a, item.get('home_team')),
               team_key(a, item.get('away_team')),
               kickoff.isoformat())
        if key not in contexts:
            if len(contexts) >= max_matches or not highlightly_key(a):
                contexts[key] = None
            else:
                try:
                    contexts[key] = await highlightly_context(a, item, now)
                except Exception:
                    contexts[key] = {'source': 'Highlightly', 'lineups': [],
                                     'injuries': [], 'status': 'unverified',
                                     'notice': 'Highlightly momentan indisponibil.'}
        item['lineup_risk'] = assess_lineup_risk(a, item, contexts[key], now)
    return items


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
    # 6.11.19: divizii inferioare pentru cupele naționale (aceeași
    # sursă gratuită); fără ele, echipele mici din cupe nu au istoric.
    'E1': 'Championship', 'E2': 'League One', 'E3': 'League Two',
    'EC': 'National League', 'SP2': 'Segunda División',
    'I2': 'Serie B', 'D2': '2. Bundesliga', 'F2': 'Ligue 2',
    'SC1': 'Scottish Championship',
}

# Piramida pe țară: (ligă, nivel). Nivelul ajustează conservator
# ratele de goluri când echipele din cupă vin din divizii diferite.
FDCO_PYRAMID = {
    'England': [('Premier League', 1), ('Championship', 2),
                ('League One', 3), ('League Two', 4),
                ('National League', 5)],
    'Spain': [('La Liga', 1), ('Segunda División', 2)],
    'Italy': [('Serie A', 1), ('Serie B', 2)],
    'Germany': [('Bundesliga', 1), ('2. Bundesliga', 2)],
    'France': [('Ligue 1', 1), ('Ligue 2', 2)],
    'Scotland': [('Scottish Premiership', 1),
                 ('Scottish Championship', 2)],
    'Netherlands': [('Eredivisie', 1)],
    'Portugal': [('Primeira Liga', 1)],
    'Belgium': [('Belgian Pro League', 1)],
    'Turkey': [('Süper Lig', 1)],
    'Greece': [('Super League Grecia', 1)],
}


def fdco_seasons(today=None, count=2):  # 6.11.28: 2 sezoane ajung modelului, descărcare mai rapidă pe Vercel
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
    # Backtest praguri (6.6.0): selecții după probabilitatea implicită din
    # cotele medii de închidere (fără marjă), la praguri crescânde.
    threshold_rows = {t: [0, 0] for t in (0.70, 0.75, 0.80, 0.82, 0.85)}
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
            for prob, won in zip(probs, actual):
                for t in threshold_rows:
                    if prob >= t:
                        threshold_rows[t][0] += 1
                        threshold_rows[t][1] += bool(won)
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
                for prob, won in ((p_over, hg + ag >= 3), (1 - p_over, hg + ag <= 2)):
                    for t in threshold_rows:
                        if prob >= t:
                            threshold_rows[t][0] += 1
                            threshold_rows[t][1] += bool(won)
    return {
        'matches': matches,
        'markets': [{'market': name, 'n': n, 'yes': yes,
                     'rate': round(yes / n, 4) if n else None}
                    for name, (n, yes) in counts.items()],
        'closing_odds_calibration': {
            k: {'n': n, 'brier': round(total / n, 4) if n else None}
            for k, (n, total) in brier.items()},
        'threshold_backtest': [
            {'threshold': t, 'n': n, 'won': won,
             'hit_rate': round(won / n, 4) if n else None}
            for t, (n, won) in sorted(threshold_rows.items())],
        'threshold_note': ('Selecții istorice după probabilitatea implicită '
                           'din cotele de închidere; arată efectul pragului, '
                           'nu performanța modelului propriu.'),
        'favourite_1x2': {'n': favourite[0],
                          'rate': round(favourite[1] / favourite[0], 4)
                          if favourite[0] else None},
    }


_fdco_refreshing = {}  # key -> monotonic start (6.11.30: expirare pe Vercel)
# 6.10.7: stare vizibilă în /api/health (fără secrete). Înainte,
# descărcarea istoricului putea eșua silențios și H2H/formă/statistici
# rămâneau goale fără niciun semnal.
_fdco_state = {'matches': 0, 'last_error': None, 'last_attempt': None,
               'last_success': None, 'failures': [], 'refreshing': False,
               'seasons': []}
FDCO_HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; '
                'FootballIntelligenceAI/6.10.7; +https://pronosticuri-alin.onrender.com)',
                'Accept': 'text/csv,*/*'}


def fdco_status(a):
    state = dict(_fdco_state)
    state['refreshing'] = bool(_fdco_refreshing)
    if not state['matches']:
        try:
            cached = a.cache_read_stale(fdco_results_key(a))
            if isinstance(cached, list):
                state['matches'] = len(cached)
        except Exception:
            pass
    return state


def fdco_results_rows(rows, league_name):
    """Rezultate compacte din CSV (6.10.5): H2H/formă/statistici le
    refolosesc, nu doar calibrarea agregată."""
    out = []
    for r in rows or []:
        day = _fdco_date(r.get('Date'))
        home = (r.get('HomeTeam') or '').strip()
        away = (r.get('AwayTeam') or '').strip()
        try:
            hg, ag = int(r['FTHG']), int(r['FTAG'])
        except (KeyError, TypeError, ValueError):
            continue
        if not day or not home or not away or min(hg, ag) < 0:
            continue
        out.append({'date': day.isoformat(), 'home': home, 'away': away,
                    'home_goals': hg, 'away_goals': ag,
                    'competition': league_name})
    return out


def fdco_results_key(a, seasons=None):
    seasons = seasons or fdco_seasons()
    return a.cache_key('fdco-results-v2', {'seasons': ','.join(seasons)})


def fdco_results(a):
    """Rezultatele istorice din cache (chiar expirate); [] dacă lipsesc,
    caz în care programăm descărcarea în fundal (fără blocare)."""
    try:
        cached = a.cache_read_stale(fdco_results_key(a))
    except Exception:
        cached = None
    if isinstance(cached, list) and cached:
        _fdco_state['matches'] = len(cached)
        return cached
    rows = _history_snapshot()
    if rows:
        _fdco_state['matches'] = len(rows)
        return rows
    ensure_fdco_results(a)
    return []



# OpenFootball (6.11.29): istoric gratuit de pe GitHub (CDN rapid),
# folosit înaintea football-data.co.uk, a cărui descărcare completă
# depășește bugetul de timp pe Vercel. Acoperă ligile mari.
OPENFOOTBALL_BASE = ('https://cdn.jsdelivr.net/gh/openfootball/'
                     'football.json@master')  # CDN; raw GitHub timeout pe Vercel
OPENFOOTBALL_LEAGUES = {
    'Premier League': 'en.1', 'Championship': 'en.2',
    'La Liga': 'es.1', 'Bundesliga': 'de.1', 'Serie A': 'it.1',
    'Ligue 1': 'fr.1', 'Eredivisie': 'nl.1',
    'Primeira Liga': 'pt.1',
}


def _openfootball_seasons(today=None):
    today = today or datetime.now(timezone.utc).date()
    start = today.year if today.month >= 7 else today.year - 1
    return [f'{y}-{str(y + 1)[2:]}' for y in (start - 1, start)]


async def _openfootball_results(a):
    seasons = _openfootball_seasons()
    semaphore = asyncio.Semaphore(16)

    async def fetch(name, code, season):
        async with semaphore:
            try:
                data = await _http_json(
                    f'{OPENFOOTBALL_BASE}/{season}/{code}.json',
                    {}, {'User-Agent': 'Mozilla/5.0'})
            except Exception:
                return []
            rows = []
            for m in (data or {}).get('matches') or []:
                score = (m.get('score') or {}).get('ft')
                if not (isinstance(score, list) and len(score) == 2
                        and all(type(x) is int and x >= 0 for x in score)):
                    continue
                if not m.get('date') or not m.get('team1') \
                        or not m.get('team2'):
                    continue
                rows.append({'date': m['date'], 'home': m['team1'],
                             'away': m['team2'],
                             'home_goals': score[0],
                             'away_goals': score[1],
                             'competition': name})
            return rows

    batches = await asyncio.gather(*(
        fetch(name, code, season)
        for name, code in OPENFOOTBALL_LEAGUES.items()
        for season in seasons))
    return [row for batch in batches for row in batch]



_snapshot_cache = None


def _history_snapshot():
    """Snapshot istoric inclus în repo (6.11.33): descărcările externe
    pot expira pe Vercel; modelul are mereu istoric real de rezervă.
    6.11.35: parsat o singură dată per instanță (cache în memorie)."""
    global _snapshot_cache
    if _snapshot_cache is not None:
        return _snapshot_cache
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'history_snapshot.json')
        with open(path, encoding='utf-8') as fh:
            rows = json.load(fh)
        if not isinstance(rows, list):
            _snapshot_cache = []
            return _snapshot_cache
        if rows and isinstance(rows[0], list):
            _snapshot_cache = [{'date': r[0], 'home': r[1], 'away': r[2],
                     'home_goals': r[3], 'away_goals': r[4],
                     'competition': r[5]} for r in rows]
        else:
            _snapshot_cache = rows
        return _snapshot_cache
    except Exception:
        _snapshot_cache = []
        return _snapshot_cache


async def ensure_fdco_results_async(a, force=False):
    """Descărcare așteptată, cu reîncercări; întoarce nr. rezultate.

    Strategii succesive: paralelism 3 cu User-Agent de browser, apoi
    secvențial (paralelism 1) cu timeout mai mare. Rezultatele parțiale
    se păstrează (cache), eroarea rămâne vizibilă în fdco_status.
    """
    seasons = fdco_seasons()
    _fdco_state['seasons'] = seasons
    try:
        # Doar cache proaspăt oprește descărcarea; unul expirat
        # (descărcare parțială) se reîncearcă, dar rămâne utilizabil.
        cached = a.cache_read(fdco_results_key(a, seasons))
    except Exception:
        cached = None
    if isinstance(cached, list) and cached:
        _fdco_state['matches'] = len(cached)
        return len(cached)
    key = a.cache_key('fdco-backtest-v4', {'seasons': ','.join(seasons)})
    if key in _fdco_refreshing and not force:
        # 6.11.30: pe Vercel taskurile de fundal pot îngheța între
        # cereri; așteptăm scurt rezultatul, altfel preluăm noi
        # descărcarea în loc să întoarcem 0 la nesfârșit.
        for _ in range(20):
            if key not in _fdco_refreshing:
                break
            if time.monotonic() - _fdco_refreshing[key] > 90:
                break
            await asyncio.sleep(1)
            try:
                cached = a.cache_read(fdco_results_key(a, seasons))
            except Exception:
                cached = None
            if isinstance(cached, list) and cached:
                _fdco_state['matches'] = len(cached)
                return len(cached)
        if key in _fdco_refreshing and \
                time.monotonic() - _fdco_refreshing[key] <= 90:
            return 0
    # 6.11.35: snapshotul local e suficient pentru model; nu mai
    # așteptăm descărcarea externă (timeout pe Vercel) la fiecare refresh.
    snapshot = _history_snapshot()
    if snapshot:
        _fdco_state.update(matches=len(snapshot), last_error=None,
                           failures=[])
        return len(snapshot)
    _fdco_refreshing[key] = time.monotonic()
    _fdco_state['last_attempt'] = datetime.now(timezone.utc).isoformat()
    try:
        # 6.11.29: OpenFootball întâi (rapid, GitHub CDN); FDCO rămâne
        # rezervă dacă nu aduce rezultate.
        try:
            of_rows = await asyncio.wait_for(
                _openfootball_results(a), timeout=30)
        except Exception as exc:
            of_rows = []
            _fdco_state['last_error'] = 'OpenFootball: ' + type(exc).__name__
        if not of_rows and not _fdco_state.get('last_error'):
            _fdco_state['last_error'] = 'OpenFootball: 0 rezultate'
        if not of_rows:
            of_rows = _history_snapshot()
            if of_rows:
                _fdco_state['last_error'] = 'snapshot local istoric'
        if of_rows:
            a.cache_write(fdco_results_key(a, seasons), of_rows, 6 * 3600)
            _fdco_state.update(matches=len(of_rows), last_error=None,
                               failures=[],
                               last_success=datetime.now(
                                   timezone.utc).isoformat())
            return len(of_rows)
        result, ok = await _fdco_compute(a, seasons)
        if not ok or not _fdco_valid(result):
            # A doua strategie: pe rând, timeout mai mare.
            result, ok = await _fdco_compute(a, seasons, parallel=10,
                                             timeout=15)
        if ok and _fdco_valid(result):
            a.cache_write(key, result, 7 * 86400)
            _fdco_state['last_success'] = \
                datetime.now(timezone.utc).isoformat()
            _fdco_state['last_error'] = None
        else:
            _fdco_state['last_error'] = (
                'Descărcarea istoricului a eșuat: '
                + ', '.join((result or {}).get('failures') or
                            ['nicio ligă descărcată'])[:300])
        _fdco_state['failures'] = (result or {}).get('failures') or []
        try:
            cached = a.cache_read_stale(fdco_results_key(a, seasons))
            _fdco_state['matches'] = len(cached) \
                if isinstance(cached, list) else 0
        except Exception:
            pass
        return _fdco_state['matches']
    except Exception as exc:
        _fdco_state['last_error'] = type(exc).__name__
        return 0
    finally:
        _fdco_refreshing.pop(key, None)


def ensure_fdco_results(a):
    """Descărcare în fundal dacă rezultatele lipsesc din cache."""
    seasons = fdco_seasons()
    key = a.cache_key('fdco-backtest-v4', {'seasons': ','.join(seasons)})
    if key in _fdco_refreshing:
        return False
    try:
        cached = a.cache_read(fdco_results_key(a, seasons))
        if isinstance(cached, list) and cached:
            _fdco_state['matches'] = len(cached)
            return False
    except Exception:
        pass
    try:
        asyncio.get_running_loop().create_task(
            ensure_fdco_results_async(a))
    except RuntimeError:
        return False
    return True


async def _fdco_compute(a, seasons, parallel=20, timeout=10):
    semaphore = asyncio.Semaphore(max(1, parallel))

    async def fetch(code, name, season):
        async with semaphore:
            try:
                text = await _http_text(
                    f'{FDCO_BASE}/{season}/{code}.csv',
                    headers=FDCO_HEADERS, timeout=timeout)
                if 'HomeTeam' not in text[:500]:
                    raise ValueError('CSV nerecunoscut')
                return code, name, text, None
            except Exception as exc:
                return code, name, '', f'{name} {season} ({type(exc).__name__})'

    jobs = [fetch(code, name, season)
            for code, name in FDCO_LEAGUES.items() for season in seasons]
    per_league_texts, failures = {}, []
    for code, name, text, failure in await asyncio.gather(*jobs):
        # Parsarea CSV în thread (6.10.5): pe bucla de evenimente bloca
        # răspunsurile taburilor câteva secunde pe serverul slab.
        per_league_texts.setdefault((code, name), []).append(text)
        if failure:
            failures.append(failure)
    def _stats():
        per_league_rows = {
            key: [row for text in texts if text
                  for row in csv.DictReader(io.StringIO(text))]
            for key, texts in per_league_texts.items()}
        per_league, all_rows, results = [], [], []
        for (code, name), rows in per_league_rows.items():
            stats = fdco_market_stats(rows)
            if stats['matches']:
                per_league.append({'code': code, 'league': name, **stats})
                all_rows.extend(rows)
                results.extend(fdco_results_rows(rows, name))
        return per_league, all_rows, results, fdco_market_stats(all_rows)
    per_league, all_rows, results, total = await asyncio.to_thread(_stats)
    if results:
        # 6.10.5: reținem rezultatele compacte (3 sezoane x 20 ligi (cu divizii inferioare))
        # pentru H2H/formă/statistici, cache săptămânal ca backtestul.
        try:
            await asyncio.to_thread(a.cache_write,
                                    fdco_results_key(a, seasons),
                                    results,
                                    3600 if failures else 7 * 86400)
        except Exception:
            pass
    return {'source': 'football-data.co.uk', 'seasons': seasons,
            'leagues': per_league, 'total': total,
            'failures': failures,
            'updated_at': datetime.now(timezone.utc).isoformat(),
            'note': ('Calibrare pe rezultate istorice (CSV gratuite), separat de '
                     'istoricul real al pronosticurilor publicate. Rata pieței = '
                     'frecvența istorică; Brier față de cotele medii de închidere '
                     'arată cât de bine erau calibrate cotele (mai mic = mai bine). '
                     'Nu dovedește performanța viitoare.')}, bool(all_rows)


def _fdco_valid(payload):
    return (isinstance(payload,dict)
            and isinstance(payload.get('total'),dict)
            and (payload['total'].get('matches') or 0) > 0
            and bool(payload.get('leagues')))

async def fdco_backtest(a):
    """Calibrare istorică, cache săptămânal, stale-while-revalidate (6.8.0).

    Dacă există o versiune expirată în cache, o întoarcem imediat și
    reîmprospătăm în fundal, ca prima deschidere să nu mai dea timeout.
    Prima calculare (fără nimic în cache) descarcă CSV-urile în paralel.
    """
    seasons = fdco_seasons()
    key = a.cache_key('fdco-backtest-v4', {'seasons': ','.join(seasons)})
    cached = a.cache_read(key)
    if _fdco_valid(cached):
        # 6.10.5: backtest vechi în cache, dar fără rezultate reținute:
        # le descărcăm o dată în fundal pentru H2H/formă/statistici.
        ensure_fdco_results(a)
        return cached
    stale = a.cache_read_stale(key) if hasattr(a, 'cache_read_stale') else None
    if _fdco_valid(stale):
        if key not in _fdco_refreshing:
            _fdco_refreshing[key] = time.monotonic()

            async def refresh():
                try:
                    result, ok = await _fdco_compute(a, seasons)
                    a.cache_write(key, result, 7 * 86400) if ok and _fdco_valid(result) else None
                except Exception:
                    pass
                finally:
                    _fdco_refreshing.pop(key, None)

            try:
                asyncio.get_running_loop().create_task(refresh())
            except RuntimeError:
                _fdco_refreshing.pop(key, None)
        return {**stale, 'stale': True,
                'note': (stale.get('note') or '') +
                        ' Se afișează ultima versiune din cache; '
                        'reîmprospătarea rulează în fundal.'}
    # 6.10.0: nici prima calculare nu blochează tab-ul Istoric.
    if key not in _fdco_refreshing:
        _fdco_refreshing[key] = time.monotonic()
        async def compute():
            try:
                result, ok = await _fdco_compute(a, seasons)
                a.cache_write(key, result, 7 * 86400) if ok and _fdco_valid(result) else None
            except Exception:
                pass
            finally:
                _fdco_refreshing.pop(key, None)
        try:
            asyncio.get_running_loop().create_task(compute())
        except RuntimeError:
            _fdco_refreshing.pop(key, None)
    return {'source': 'football-data.co.uk', 'seasons': seasons,
            'leagues': [], 'total': {'matches': 0, 'markets': []},
            'failures': [], 'refreshing': True, 'stale': True,
            'updated_at': datetime.now(timezone.utc).isoformat(),
            'note': 'Calibrarea istorică se calculează în fundal; '
                    'reîncarcă tab-ul peste câteva secunde.'}


# ================================================================ TheSportsDB
def _badge_url(value):
    if not isinstance(value, str):
        return None
    parts = urlsplit(value.strip())
    # 6.10.4: badge-urile pot veni de pe www/r2.thesportsdb.com, uneori
    # cu http; acceptăm doar gazde thesportsdb.com și forțăm https.
    if parts.scheme not in ('https', 'http') or \
            not (parts.netloc.endswith('thesportsdb.com')):
        return None
    return 'https://' + parts.netloc + parts.path


def _colour(value):
    text = str(value or '').strip()
    if re.fullmatch(r'#?[0-9a-fA-F]{6}', text):
        return '#' + text.lstrip('#').upper()
    return None


def _profile_name_key(a, name):
    text = unicodedata.normalize('NFKD', str(name or '').casefold())
    text = ''.join(c for c in text if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[^\W_]+', text.replace('&', ' and '),
                               flags=re.UNICODE))


def parse_team_profile(a, data, wanted):
    """Profil TheSportsDB: siglă, culori, stadion, localitate (dacă există).

    6.10.4: potrivire strictă pe numele complet normalizat. Înainte,
    canonicalizarea scotea sufixul SC/FC, deci „Barcelona SC" (Ecuador)
    se potrivea cu „FC Barcelona" și putea da sigla greșită / bloca
    varianta corectă din același răspuns.
    """
    teams = data.get('teams') if isinstance(data, dict) else None
    stripped = re.sub(r'^(FC|CF|SC|AC)\s+', '', str(wanted or ''),
                      flags=re.I)
    stripped = re.sub(r'\s+(FC|CF|SC|AFC)$', '', stripped, flags=re.I)
    acceptable = {_profile_name_key(a, wanted),
                  _profile_name_key(a, stripped),
                  team_key(a, wanted)}
    acceptable.discard('')
    for team in teams or []:
        if not isinstance(team, dict):
            continue
        if str(team.get('strSport') or 'Soccer').casefold() not in ('soccer', 'football'):
            continue
        names = [team.get('strTeam')] + re.split(
            r'[,/]', str(team.get('strTeamAlternate') or ''))
        if any(_profile_name_key(a, n) in acceptable for n in names if n):
            return {'badge': _badge_url(team.get('strBadge')),
                    'colour1': _colour(team.get('strColour1')),
                    'colour2': _colour(team.get('strColour2')),
                    'stadium': (team.get('strStadium') or None),
                    'stadium_location': (team.get('strStadiumLocation') or None),
                    'country': (team.get('strCountry') or None),
                    'source': 'TheSportsDB'}
    return None


def parse_badge(a, data, wanted):
    profile = parse_team_profile(a, data, wanted)
    return profile.get('badge') if profile else None


async def team_profile(a, name):
    """Profil echipă, cache 30 zile (negativ 7 zile), buget zilnic propriu."""
    clean = ' '.join(str(name or '').split())[:80]
    if not clean:
        return None
    # 6.10.3: cheie nouă — negativele vechi otrăveau Barcelona/Racing.
    key = a.cache_key('thesportsdb-profile-v4', {'team': team_key(a, clean)})
    cached = await asyncio.to_thread(a.cache_read, key)
    if cached is not None:
        return cached.get('profile')
    if not await asyncio.to_thread(_budget_take, a, 'thesportsdb',
                                   THESPORTSDB_DAILY_LIMIT):
        # Buget epuizat: siglă expirată din cache e mai bună decât nimic.
        stale = await asyncio.to_thread(a.cache_read_stale, key) \
            if hasattr(a, 'cache_read_stale') else None
        return (stale or {}).get('profile') if isinstance(stale, dict) else None
    # 6.10.1: eroarea de rețea NU se cache-uiește negativ (otrăvea siglele
    # 7 zile); încercăm și variantele fără sufix FC/CF/SC.
    variants = []
    stripped = re.sub(r'^(FC|CF|SC|AC)\s+', '', clean, flags=re.I)
    stripped = re.sub(r'\s+(FC|CF|SC|AFC)$', '', stripped, flags=re.I)
    # 6.10.2: TheSportsDB indexează numele canonic (ex. „Barcelona”,
    # „Real Betis”, „Racing Santander”), nu denumirea legală completă
    # din program („FC Barcelona”, „Real Betis Balompié”,
    # „Real Racing Club de Santander”). Încercăm și forma canonică.
    canonical = team_key(a, clean)
    # 6.10.3: denumiri de căutare explicite pentru echipele la care
    # sigla lipsea live (Barcelona, Racing Santander, Real Betis).
    search_names = {
        'barcelona': ['Barcelona', 'FC Barcelona', 'Barca'],
        'racing santander': ['Racing Santander', 'Real Racing Club',
                             'Racing de Santander'],
        'real betis': ['Real Betis', 'Betis'],
        'malaga': ['Malaga', 'Málaga'],
    }.get(canonical, [])
    # 6.10.4: numele canonic de căutare întâi (Barcelona, Racing
    # Santander), apoi denumirea din program; maximum 3 încercări,
    # ca rezolvarea în fundal să nu țină minute pe serverul slab.
    for variant in search_names + [canonical.title(), stripped, clean]:
        if variant and variant not in variants:
            variants.append(variant)
    variants = variants[:3]
    profile = None
    saw_teams = False
    for variant in variants:
        data = None
        for _attempt in range(2):  # o reîncercare la eroare de rețea
            try:
                data = await _http_json(
                    f'{THESPORTSDB_BASE}/{thesportsdb_key(a)}/searchteams.php',
                    {'t': variant})
                break
            except Exception:
                continue
        if data is None:
            continue
        if isinstance(data, dict) and data.get('teams'):
            saw_teams = True
        profile = parse_team_profile(a, data, clean)
        if profile:
            break
    if profile:
        await asyncio.to_thread(a.cache_write, key, {'profile': profile},
                                30 * 86400)
    elif saw_teams:
        # Negativ scurt și doar când sursa a răspuns cu echipe reale;
        # răspuns gol/throttling nu otrăvește sigla.
        await asyncio.to_thread(a.cache_write, key, {'profile': None},
                                6 * 3600)
    return profile


async def team_badge(a, name):
    profile = await team_profile(a, name)
    return profile.get('badge') if profile else None


async def badges(a, names):
    out = {}
    for name in list(dict.fromkeys(names or []))[:40]:
        out[name] = await team_badge(a, name)
    return out


async def team_profiles(a, names):
    """Profile în paralel (max 6 simultan), din cache unde există."""
    unique = list(dict.fromkeys(names or []))[:40]
    semaphore = asyncio.Semaphore(6)

    async def one(name):
        async with semaphore:
            return name, await team_profile(a, name)

    return dict(await asyncio.gather(*(one(n) for n in unique))) if unique else {}


# ================================================================ vreme (6.8.0)
OPEN_METEO_FORECAST = 'https://api.open-meteo.com/v1/forecast'
OPEN_METEO_GEOCODE = 'https://geocoding-api.open-meteo.com/v1/search'


def weather_risk(selection, weather):
    """Risc meteo pentru selecție, doar din valori reale Open-Meteo."""
    if not weather:
        return None
    rain = weather.get('precipitation_mm') or 0
    prob = weather.get('precipitation_probability') or 0
    wind = weather.get('wind_kmh') or 0
    gust = weather.get('wind_gusts_kmh') or 0
    sel = str(selection or '')
    goals_market = sel.startswith('Over') or sel in (
        'BTTS Yes', 'Home Over 0.5', 'Away Over 0.5')
    under_market = sel.startswith('Under') or sel == 'BTTS No'
    severity = 0
    if rain >= 5 or wind >= 40 or gust >= 60:
        severity = 2
    elif rain >= 1 or prob >= 70 or wind >= 25 or gust >= 45:
        severity = 1
    if goals_market and severity:
        level = 'ridicat' if severity == 2 else 'mediu'
        adjustment = -0.012 if severity == 2 else -0.006
        reason = ('Ploaie/vânt puternic la ora meciului pot reduce ritmul '
                  'și calitatea ocaziilor; prudență pentru piețele de goluri.'
                  if severity == 2 else
                  'Precipitații sau vânt moderat la ora meciului; '
                  'prudență ușoară pentru piețele de goluri.')
    elif under_market and severity:
        level, adjustment = 'scazut', 0.004
        reason = 'Vremea grea poate ajuta piețele Under, dar nu garantează nimic.'
    else:
        level, adjustment = 'scazut', 0.0
        reason = 'Vreme fără semnal de risc pentru această selecție.'
    return {'level': level, 'label': f'Risc meteo {level}',
            'reason': reason, 'adjustment': adjustment}


async def _geocode_city(a, city):
    """Oraș -> coordonate prin Open-Meteo Geocoding (gratuit, fără cheie).

    Acceptăm doar potrivire de nume normalizat; altfel nu deducem locația.
    """
    clean = ' '.join(str(city or '').split())[:80]
    if not clean:
        return None
    key = a.cache_key('open-meteo-geocode-v1', {'city': clean.casefold()})
    cached = a.cache_read(key)
    if cached is not None:
        return cached.get('coords')
    coords = None
    try:
        data = await _http_json(OPEN_METEO_GEOCODE,
                                {'name': clean, 'count': 5, 'language': 'ro',
                                 'format': 'json'})
        wanted = team_key(a, clean)
        for row in (data or {}).get('results') or []:
            if team_key(a, row.get('name')) == wanted:
                lat, lon = float(row['latitude']), float(row['longitude'])
                if -90 <= lat <= 90 and -180 <= lon <= 180:
                    coords = [lat, lon]
                break
    except Exception:
        coords = None
    a.cache_write(key, {'coords': coords}, 30 * 86400 if coords else 7 * 86400)
    return coords


async def weather_for_item(a, item, venue_coords=None):
    """Vremea la ora meciului pentru o selecție/pronostic de azi.

    Locația vine, în ordine, din coordonate verificate ale stadionului,
    din câmpuri lat/lon ale meciului sau din localitatea stadionului
    echipei gazdă (TheSportsDB) geocodată prin Open-Meteo. Fără locație
    sigură întoarcem None — nu ghicim orașul.
    """
    kickoff = a.utc(item.get('kickoff'))
    if not kickoff:
        return None
    match_key = a.cache_key('weather-match-v1', {
        'home': team_key(a, item.get('home_team')),
        'away': team_key(a, item.get('away_team')),
        'kickoff': kickoff.isoformat()})
    cached = a.cache_read(match_key)
    if cached is not None:
        return cached.get('weather')
    coords, location = None, None
    if venue_coords:
        coords = venue_coords.get(item.get('venue')) if item.get('venue') else None
        location = item.get('venue')
    if not coords and item.get('latitude') is not None and item.get('longitude') is not None:
        coords = [item['latitude'], item['longitude']]
        location = item.get('venue') or item.get('stadium_location')
    if not coords:
        profile = await team_profile(a, item.get('home_team'))
        raw_location = (profile or {}).get('stadium_location')
        if raw_location:
            city = str(raw_location).split(',')[0].strip()
            coords = await _geocode_city(a, city)
            location = raw_location if coords else None
    weather = None
    if coords:
        try:
            lat, lon = float(coords[0]), float(coords[1])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError('coordonate invalide')
            fkey = a.cache_key('open-meteo-forecast-v1', {
                'lat': round(lat, 3), 'lon': round(lon, 3),
                'hour': kickoff.strftime('%Y-%m-%dT%H')})
            weather = a.cache_read(fkey)
            if weather is None:
                data = await _http_json(OPEN_METEO_FORECAST, {
                    'latitude': lat, 'longitude': lon, 'timezone': 'GMT',
                    'forecast_days': 3,
                    'hourly': ('temperature_2m,precipitation,'
                               'precipitation_probability,wind_speed_10m,'
                               'wind_gusts_10m')})
                hourly = data['hourly']
                hour = kickoff.replace(minute=0, second=0,
                                       microsecond=0).strftime('%Y-%m-%dT%H:%M')
                i = hourly['time'].index(hour)
                weather = {
                    'source': 'Open-Meteo',
                    'location': location,
                    'temperature_c': hourly['temperature_2m'][i],
                    'precipitation_mm': hourly['precipitation'][i],
                    'precipitation_probability':
                        hourly['precipitation_probability'][i],
                    'wind_kmh': hourly['wind_speed_10m'][i],
                    'wind_gusts_kmh': hourly['wind_gusts_10m'][i],
                    'attribution': 'Weather data by Open-Meteo (CC BY 4.0).',
                }
                if any(weather[k] is None for k in
                       ('temperature_c', 'precipitation_mm', 'wind_kmh')):
                    weather = None
                else:
                    a.cache_write(fkey, weather, 3600)
        except Exception:
            weather = None
    a.cache_write(match_key, {'weather': weather}, 3600 if weather else 1800)
    return weather


async def annotate_weather(a, items, venue_coords=None, max_matches=20):
    """Adaugă `weather` + risc per selecție, dedupe per meci, cu cache.

    Meciurile distincte se verifică în paralel (max 6 simultan), ca prima
    deschidere a zilei să nu aștepte secvențial după fiecare stadion.
    """
    contexts, representatives = {}, {}
    for item in items or []:
        kickoff = a.utc(item.get('kickoff'))
        if not kickoff:
            item['weather'] = None
            item['weather_risk'] = None
            continue
        key = (team_key(a, item.get('home_team')),
               team_key(a, item.get('away_team')), kickoff.isoformat())
        representatives.setdefault(key, item)
    keys = list(representatives)[:max_matches]
    semaphore = asyncio.Semaphore(6)

    async def one(key):
        async with semaphore:
            try:
                return key, await weather_for_item(
                    a, representatives[key], venue_coords)
            except Exception:
                return key, None

    if keys:
        contexts = dict(await asyncio.gather(*(one(k) for k in keys)))
    for item in items or []:
        kickoff = a.utc(item.get('kickoff'))
        if not kickoff:
            continue
        key = (team_key(a, item.get('home_team')),
               team_key(a, item.get('away_team')), kickoff.isoformat())
        weather = contexts.get(key)
        item['weather'] = weather
        item['weather_risk'] = weather_risk(item.get('selection'), weather)
    return items


# ================================================================ arbitru (6.8.0)
def parse_referee(data):
    """Arbitru + statistici, defensiv, doar dacă furnizorul le dă.

    Sursele gratuite actuale dau cel mult numele arbitrului (PitchAPI
    summary, API-Football fixture). Tendința de cartonașe/penalty-uri se
    afișează doar dacă payload-ul conține cifre verificabile cu eșantion;
    altfel spunem clar că statisticile lipsesc, nu inventăm.
    """
    found = {'name': None, 'stats': None,
             'note': 'Statisticile arbitrului (cartonașe/penalty-uri) nu sunt '
                     'disponibile în sursele gratuite conectate.'}

    def num(value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) and value >= 0 else None

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                lk = str(k).casefold()
                if lk in ('referee', 'official', 'match_referee'):
                    if isinstance(v, str) and v.strip() and not found['name']:
                        found['name'] = v.strip()
                    elif isinstance(v, dict):
                        if v.get('name') and not found['name']:
                            found['name'] = str(v['name']).strip()
                        matches = num(v.get('matches') or v.get('games') or
                                      v.get('matches_officiated'))
                        cards = num(v.get('yellow_cards_per_match') or
                                    v.get('cards_per_match') or
                                    v.get('avg_yellow_cards'))
                        penalties = num(v.get('penalties_per_match') or
                                        v.get('avg_penalties'))
                        if matches and (cards is not None or penalties is not None):
                            found['stats'] = {
                                'matches': int(matches),
                                'yellow_cards_per_match': cards,
                                'penalties_per_match': penalties}
                            found['note'] = ('Tendință din datele furnizorului, '
                                             'pe eșantionul afișat; context, '
                                             'nu factor validat.')
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return found if (found['name'] or found['stats']) else None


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
