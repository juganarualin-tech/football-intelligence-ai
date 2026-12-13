"""Pre-match price snapshots; never manufacture market prices from probabilities."""
from datetime import datetime, timezone, timedelta
import math, json, os, re, unicodedata
import asyncio
import httpx
collect_lock=asyncio.Lock()

# Exact market labels only. Unknown provider labels are deliberately not matched.
MARKETS={
 'match winner':{'Home':'1','Draw':'X','Away':'2'},
 'double chance':{'Home/Draw':'1X','Draw/Away':'X2','Home/Away':'12'},
 'goals over/under':{'Over 1.5':'Over 1.5','Over 2.5':'Over 2.5','Under 2.5':'Under 2.5','Under 3.5':'Under 3.5'},
 'both teams score':{'Yes':'BTTS Yes','No':'BTTS No'},
 'both teams to score':{'Yes':'BTTS Yes','No':'BTTS No'},
 'total - home':{'Over 0.5':'Home Over 0.5'},
 'total - away':{'Over 0.5':'Away Over 0.5'},
}

def cache_id(a,day):return a.cache_key('ticket-odds-v1',{'day':day.isoformat()})

def read(a,day):
    cached=a.cache_read(cache_id(a,day))
    if cached is not None:return cached
    if not a.AF_TOKEN and not odds_api_key(a):
        return {'quotes':{},'notice':'Cote reale neconfigurate: activează API-Football (API_FOOTBALL_KEY + ENABLE_API_FOOTBALL=1) sau The Odds API gratuit (ODDS_API_KEY) în Render.'}
    return {'quotes':{},'notice':'Cotele nu au fost încă verificate; apasă Actualizează.'}


def extract(a,rows,mapping,now):
    quotes={}
    for r in rows:
        f=r.get('fixture') or {};mid=mapping.get(f.get('id'));stamp=a.utc(r.get('update'));kickoff=a.utc(f.get('date'))
        if not mid or not stamp or not kickoff or not now<kickoff or not now-timedelta(hours=6)<=stamp<=now:continue
        for b in r.get('bookmakers') or []:
            if not b.get('id') or not b.get('name'):continue
            for bet in b.get('bets') or []:
                labels=MARKETS.get(str(bet.get('name','')).strip().casefold(),{})
                for v in bet.get('values') or []:
                    selection=labels.get(v.get('value'))
                    if not selection:continue
                    try: price=float(v.get('odd'))
                    except (TypeError,ValueError):continue
                    if not math.isfinite(price) or not 1<price<=100:continue
                    key=str(mid)+':'+selection; q={'odds':price,'bookmaker':str(b['name']),'bookmaker_id':str(b['id']),'odds_updated_at':stamp.isoformat(),'af_fixture_id':f['id'],'first_odds':price,'first_odds_at':stamp.isoformat(),'last_odds':price,'odds_source':'API-Football'}
                    bucket=quotes.setdefault(key,{})
                    previous=bucket.get(q['bookmaker_id'])
                    if not previous or previous['odds_updated_at']<q['odds_updated_at']:
                        if previous:
                            q['first_odds']=previous.get('first_odds') or previous['odds']
                            q['first_odds_at']=previous.get('first_odds_at') or previous['odds_updated_at']
                        bucket[q['bookmaker_id']]=q
    return {k:list(v.values()) for k,v in quotes.items()}

# --- The Odds API (gratuit, 500 credite/lună): sursă alternativă de cote ---
# Cost furnizor: credite = piețe × regiuni, per apel. Buget local strict:
# maximum ODDS_DAILY_CREDIT_CAP credite/zi, o colectare la cel mult 3 ore.
# Tipic: bilet salvat în 3 ligi, selecții „marchează” => bulk h2h 3 credite
# (descoperire evenimente) + 5 evenimente × alternate_team_totals = 8 credite
# în primul ciclu; ciclurile următoare din aceeași zi folosesc doar restul
# de buget (<=2), deci ~8-10 credite/zi, ~240-300/lună, sub planul gratuit.
ODDS_API_BASE='https://api.the-odds-api.com/v4'
ODDS_DAILY_CREDIT_CAP=14
ODDS_THROTTLE_SECONDS=3*3600

def odds_api_key(a):
    return (getattr(a,'ODDS_API_KEY','') or os.getenv('ODDS_API_KEY','')).strip()

def _norm_competition(name):
    text=unicodedata.normalize('NFKD',str(name or ''))
    text=''.join(c for c in text if not unicodedata.combining(c)).casefold()
    return ' '.join(re.sub(r'[^a-z0-9]+',' ',text).split())

# Competiție (normalizată, fără diacritice) -> sport key The Odds API.
# Ordinea contează: denumirile specifice sunt verificate înaintea celor generice.
SPORT_KEYS=[
 ('uefa champions league','soccer_uefa_champs_league'),('champions league','soccer_uefa_champs_league'),
 ('uefa europa conference league','soccer_uefa_europa_conference_league'),('conference league','soccer_uefa_europa_conference_league'),
 ('uefa europa league','soccer_uefa_europa_league'),('europa league','soccer_uefa_europa_league'),
 ('premier league','soccer_epl'),('efl championship','soccer_efl_champ'),('championship','soccer_efl_champ'),
 ('fa cup','soccer_fa_cup'),('efl cup','soccer_england_efl_cup'),('league cup','soccer_england_efl_cup'),
 ('primera division','soccer_spain_la_liga'),('la liga','soccer_spain_la_liga'),('segunda division','soccer_spain_segunda_division'),
 ('campeonato brasileiro','soccer_brazil_serie_a'),('serie a','soccer_italy_serie_a'),('serie b','soccer_italy_serie_b'),
 ('austrian bundesliga','soccer_austria_bundesliga'),('bundesliga 2','soccer_germany_bundesliga2'),('2 bundesliga','soccer_germany_bundesliga2'),
 ('bundesliga','soccer_germany_bundesliga'),
 ('ligue 1','soccer_france_ligue_one'),('ligue 2','soccer_france_ligue_two'),
 ('eredivisie','soccer_netherlands_eredivisie'),('primeira liga','soccer_portugal_primeira_liga'),
 ('super lig','soccer_turkey_super_league'),('turkey super league','soccer_turkey_super_league'),
 ('jupiler pro league','soccer_belgium_first_div'),('belgium first division','soccer_belgium_first_div'),
 ('scottish premiership','soccer_spl'),('premiership','soccer_spl'),
 ('swiss super league','soccer_switzerland_superleague'),('super league greece','soccer_greece_super_league'),
 ('greece super league','soccer_greece_super_league'),('superligaen','soccer_denmark_superliga'),
 ('eliteserien','soccer_norway_eliteserien'),('allsvenskan','soccer_sweden_allsvenskan'),
 ('ekstraklasa','soccer_poland_ekstraklasa'),('liga 1 romania','soccer_romania_liga_1'),
 ('romania liga 1','soccer_romania_liga_1'),('superliga romania','soccer_romania_liga_1'),
 ('major league soccer','soccer_usa_mls'),('liga mx','soccer_mexico_ligamx'),
 ('argentina primera','soccer_argentina_primera_division'),('copa libertadores','soccer_conmebol_copa_libertadores'),
 ('world cup','soccer_fifa_world_cup'),
]

def sport_key_for(competition):
    name=_norm_competition(competition)
    if not name:return None
    for label,key in SPORT_KEYS:
        if name==label or label in name:return key
    return None

def selection_market(selection):
    """Piața The Odds API pentru o selecție din model; None = neacoperită."""
    if selection in ('1','X','2'):return 'h2h'
    if selection in ('Over 1.5','Over 2.5','Under 2.5','Under 3.5'):return 'totals'
    if selection in ('BTTS Yes','BTTS No'):return 'btts'
    if selection in ('Home Over 0.5','Away Over 0.5'):return 'alternate_team_totals'
    return None  # ex. șansă dublă 1X/X2/12: fără piață echivalentă sigură


_TEAM_ALIASES={'man city':'manchester city','man utd':'manchester united','man united':'manchester united',
 'spurs':'tottenham hotspur','tottenham':'tottenham hotspur','wolves':'wolverhampton wanderers',
 'brighton':'brighton and hove albion','newcastle':'newcastle united','west ham':'west ham united',
 'leeds':'leeds united','sheffield utd':'sheffield united','nottm forest':'nottingham forest',
 'atletico madrid':'atletico de madrid','athletic bilbao':'athletic club','psg':'paris saint germain',
 'inter':'inter milan','internazionale':'inter milan','bayern':'bayern munich','dortmund':'borussia dortmund',
 'leverkusen':'bayer leverkusen','gladbach':'borussia monchengladbach','psv':'psv eindhoven',
 'sporting':'sporting cp','benfica':'sl benfica','porto':'fc porto'}
def _team_key(a,name):
    key=' '.join(x for x in a.canonical_team(name).split() if x not in {'balompie','deportivo'})
    return _TEAM_ALIASES.get(key,key)

def _odds_selection(a,event,market_key,outcome):
    name=str(outcome.get('name') or '');point=outcome.get('point')
    home,away=event.get('home_team'),event.get('away_team')
    if market_key=='h2h':
        if name.casefold()=='draw':return 'X'
        if _team_key(a,name) and _team_key(a,name)==_team_key(a,home):return '1'
        if _team_key(a,name) and _team_key(a,name)==_team_key(a,away):return '2'
        return None
    if market_key in ('totals','alternate_totals'):
        try:line=float(point)
        except (TypeError,ValueError):return None
        label=f"{name} {line:g}"
        return label if label in ('Over 1.5','Over 2.5','Under 2.5','Under 3.5') else None
    if market_key=='btts':
        return {'yes':'BTTS Yes','no':'BTTS No'}.get(name.casefold())
    if market_key in ('team_totals','alternate_team_totals'):
        try:line=float(point)
        except (TypeError,ValueError):return None
        if line!=0.5 or name.casefold()!='over':return None
        team=outcome.get('description')
        if _team_key(a,team) and _team_key(a,team)==_team_key(a,home):return 'Home Over 0.5'
        if _team_key(a,team) and _team_key(a,team)==_team_key(a,away):return 'Away Over 0.5'
        return None
    return None

def extract_odds_api(a,events,targets,now):
    """Evenimente The Odds API -> quotes în formatul existent.

    targets: selecții/candidați cu match_id, home_team, away_team, kickoff.
    Potrivire strictă: echipe canonice egale + start la maximum 2 ore;
    asocierile ambigue (mai multe evenimente/meciuri) sunt respinse.
    """
    wanted={}
    for p in targets:
        wanted.setdefault(str(p['match_id']),p)
    matches={}   # match_id -> event
    event_owner={}  # event id -> match_id
    ambiguous=set()
    for event in events or []:
        kickoff=a.utc(event.get('commence_time'))
        if not kickoff or kickoff<=now:continue
        for mid,p in wanted.items():
            start=a.utc(p.get('kickoff'))
            if not start or abs((kickoff-start).total_seconds())>2*3600:continue
            if not (_team_key(a,event.get('home_team'))==_team_key(a,p.get('home_team')) and _team_key(a,event.get('home_team'))
                    and _team_key(a,event.get('away_team'))==_team_key(a,p.get('away_team')) and _team_key(a,event.get('away_team'))):
                continue
            eid=str(event.get('id') or '')
            if (mid in matches and str(matches[mid].get('id') or '')!=eid) or (eid and eid in event_owner and event_owner[eid]!=mid):
                ambiguous.add(mid)
                if eid in event_owner:ambiguous.add(event_owner[eid])
                continue
            matches[mid]=event
            if eid:event_owner[eid]=mid
    for mid in ambiguous:matches.pop(mid,None)
    quotes={}
    for mid,event in matches.items():
        for book in event.get('bookmakers') or []:
            if not book.get('key') or not book.get('title'):continue
            for market in book.get('markets') or []:
                stamp=a.utc(market.get('last_update')) or a.utc(book.get('last_update')) or now
                if stamp>now+timedelta(minutes=5) or stamp<now-timedelta(hours=6):continue
                if stamp>now:stamp=now
                for outcome in market.get('outcomes') or []:
                    selection=_odds_selection(a,event,market.get('key'),outcome)
                    if not selection:continue
                    try:price=float(outcome.get('price'))
                    except (TypeError,ValueError):continue
                    if not math.isfinite(price) or not 1<price<=100:continue
                    q={'odds':price,'bookmaker':str(book['title']),'bookmaker_id':'oddsapi:'+str(book['key']),
                       'odds_updated_at':stamp.isoformat(),'first_odds':price,'first_odds_at':stamp.isoformat(),
                       'last_odds':price,'odds_source':'The Odds API','odds_event_id':str(event.get('id') or '')}
                    bucket=quotes.setdefault(mid+':'+selection,{})
                    previous=bucket.get(q['bookmaker_id'])
                    if not previous or previous['odds_updated_at']<q['odds_updated_at']:
                        if previous:
                            q['first_odds']=previous.get('first_odds') or previous['odds']
                            q['first_odds_at']=previous.get('first_odds_at') or previous['odds_updated_at']
                        bucket[q['bookmaker_id']]=q
    return {k:list(v.values()) for k,v in quotes.items()},matches

def merge_quotes(a,quotes,fresh,now):
    """quotes: dict cheie->{bookmaker_id:q}; păstrează prima cotă observată."""
    for k,items in (fresh or {}).items():
        for q in items:
            bucket=quotes.setdefault(k,{})
            previous=bucket.get(q['bookmaker_id'])
            if previous is None or q['odds_updated_at']>=previous['odds_updated_at']:
                if previous:
                    q=dict(q)
                    q['first_odds']=previous.get('first_odds') or previous['odds']
                    q['first_odds_at']=previous.get('first_odds_at') or previous['odds_updated_at']
                    q['last_odds']=q['odds']
                bucket[q['bookmaker_id']]=q
    return quotes

async def _odds_http_get(a,path,params):
    async with httpx.AsyncClient(timeout=8) as client:
        r=await client.get(ODDS_API_BASE+path,params={**params,'apiKey':odds_api_key(a)})
    r.raise_for_status()
    return r.json()

async def _collect_odds_api(a,day,now,saved,candidates,quotes):
    """Completează quotes din The Odds API, în bugetul zilnic de credite.

    Prioritate: selecțiile biletului salvat; fără bilet, candidații eligibili
    de top (bulk h2h,totals pe ligile lor). Piețele suplimentare (btts,
    alternate_team_totals) doar per eveniment, maximum 5 meciuri salvate.
    """
    if not odds_api_key(a):return None
    throttle=a.cache_key('odds-api-throttle-v2',{'day':day.isoformat(),'saved':','.join(sorted(str(p['match_id']) for p in saved))})
    if a.cache_read(throttle) is not None:return None
    budget_key=a.cache_key('odds-api-credits',{'day':day.isoformat()})
    spent=int(a.cache_read(budget_key) or 0)
    targets=list(saved)
    if not targets:
        ranked=sorted((p for p in candidates if p.get('eligible')),
                      key=lambda p:(-(p.get('scenario_min') or 0),-p['probability']))
        seen=set()
        for p in ranked:
            if p['match_id'] in seen:continue
            seen.add(p['match_id']);targets.append(p)
            if len(targets)>=8:break
    targets=[p for p in targets if a.utc(p.get('kickoff')) and a.utc(p['kickoff'])>now]
    if not targets:return None
    leagues={}
    unmapped=0
    for p in targets:
        sport=sport_key_for(p.get('competition'))
        if sport:leagues.setdefault(sport,[]).append(p)
        else:unmapped+=1
    if not leagues:
        return 'The Odds API: nicio competiție a selecțiilor nu este în lista de ligi acoperite.'
    a.cache_write(throttle,True,ODDS_THROTTLE_SECONDS)
    used=0;events_by_sport={};failures=[]
    async def spend(cost):
        nonlocal spent,used
        if spent+cost>ODDS_DAILY_CREDIT_CAP:return False
        spent+=cost;used+=cost
        a.cache_write(budget_key,spent,36*3600)
        return True
    # Bulk per ligă: piețele featured necesare + h2h pentru descoperirea
    # evenimentelor când sunt necesare piețe suplimentare per meci.
    for sport,items in leagues.items():
        needed={selection_market(p['selection']) for p in items}
        markets=[m for m in ('h2h','totals') if m in needed or (m=='h2h' and needed-{'h2h','totals',None})]
        if not markets:continue
        if not await spend(len(markets)):break
        try:
            events=await _odds_http_get(a,f'/sports/{sport}/odds',
                {'regions':'eu','markets':','.join(markets),'oddsFormat':'decimal'})
        except Exception as exc:
            failures.append(a.context_error(exc));continue
        if isinstance(events,list):
            events_by_sport[sport]=events
            fresh,_=extract_odds_api(a,events,items,now)
            merge_quotes(a,quotes,fresh,now)
    # Piețe suplimentare doar pentru meciurile biletului salvat (max 5).
    extra=0
    if saved:
        for p in saved[:5]:
            market=selection_market(p['selection'])
            if market not in ('btts','alternate_team_totals'):continue
            sport=sport_key_for(p.get('competition'))
            events=events_by_sport.get(sport) or []
            _,matches=extract_odds_api(a,events,[p],now)
            event=matches.get(str(p['match_id']))
            if not event or not event.get('id'):continue
            # Piețele suplimentare sunt oferite mai ales de operatorii UK;
            # cerem ambele variante team totals ca să prindem linia 0,5.
            extra_markets='alternate_team_totals,team_totals' if market=='alternate_team_totals' else market
            if not await spend(len(extra_markets.split(','))):break
            try:
                data=await _odds_http_get(a,f"/sports/{sport}/events/{event['id']}/odds",
                    {'regions':'uk','markets':extra_markets,'oddsFormat':'decimal'})
            except Exception as exc:
                failures.append(a.context_error(exc));continue
            extra+=1
            fresh,_=extract_odds_api(a,[data] if isinstance(data,dict) else data,[p],now)
            merge_quotes(a,quotes,fresh,now)
    markets_with_odds=sum(1 for bucket in quotes.values() for q in bucket.values() if q.get('odds_source')=='The Odds API')
    covered=sum(1 for p in saved if quotes.get(str(p['match_id'])+':'+p['selection']))
    notice=(f'The Odds API (gratuit): {len(leagues)} ligi verificate, {extra} meciuri cu piețe suplimentare, '
            f'{markets_with_odds} piețe cu cote reale, selecții bilet cu cotă reală {covered}/{len(saved)}, {used} credite folosite în acest ciclu '
            f'({spent}/{ODDS_DAILY_CREDIT_CAP} azi).')
    if unmapped:notice+=f' {unmapped} selecții în competiții neacoperite.'
    if failures:notice+=' '+failures[0]
    return notice

async def collect(a):
    # 6.10.0: colectările nu se mai înșiră în coadă în spatele lock-ului.
    if collect_lock.locked():
        return
    async with collect_lock:
        await _collect(a)

async def _collect(a):
    day,start,end=a.day_bounds();now=datetime.now(timezone.utc)
    if not a.AF_TOKEN and not odds_api_key(a):return
    with a.db() as c:
        ticket=c.execute('SELECT selections FROM daily_tickets WHERE local_date=?',(day.isoformat(),)).fetchone()
        saved=json.loads(ticket['selections']) if ticket else []
        if saved and any(not a.utc(p.get('kickoff')) or a.utc(p['kickoff'])<=now for p in saved):return
        candidates=a.regular_ticket_candidates(c,day,start,end,now)+a.european_ticket_candidates(c,day,now)
        known={(str(p['match_id']),p['selection']) for p in candidates}
        for p in saved:
            if (str(p['match_id']),p['selection']) not in known:
                candidates.append({**p,'eligible':True})
    if not candidates:return
    priorities={}
    for p in candidates:
        rank=(bool(p['eligible']),p.get('scenario_min') or 0,p['probability'])
        if p['match_id'] not in priorities or priorities[p['match_id']]<rank:priorities[p['match_id']]=rank
    key=cache_id(a,day)
    previous=a.cache_read(key) or {}
    # Cotele recente din ciclurile anterioare rămân, indiferent de sursă.
    quotes={}
    for k,items in previous.get('quotes',{}).items():
        for q in items:
            stamp=a.utc(q.get('odds_updated_at'))
            if stamp and now-timedelta(hours=6)<=stamp<=now:
                quotes.setdefault(k,{})[q['bookmaker_id']]=q
    checked=set(previous.get('checked',[]));notices=[]
    # 1) API-Football, când este activ (sursa primară existentă).
    throttle=a.cache_key('ticket-odds-retry-v2',{'day':day.isoformat()})
    if a.AF_TOKEN and a.cache_read(throttle) is None:
        a.cache_write(throttle,True,300)
        try:
            raw=await a.af_get('/fixtures',{'date':day.isoformat(),'timezone':'Europe/Bucharest'},ttl=900)
            fixtures=a.remembered_matches(day)+a.remembered_pitch_matches(day)
            mapping={}; ambiguous=set()
            for m in fixtures:
                if m['id'] not in priorities:continue
                if not a.utc(m.get('utcDate')) or a.utc(m['utcDate'])<=now:continue
                aid=a.af_match_id(m,raw)
                if aid is None:continue
                if aid in mapping and type(mapping[aid]) is type(m['id']) and mapping[aid]!=m['id']:ambiguous.add(aid)
                elif aid not in mapping or priorities[m['id']]>priorities[mapping[aid]]:mapping[aid]=m['id']
            for aid in ambiguous:mapping.pop(aid,None)
            if not mapping:
                notices.append(f'API-Football: {len(raw)} meciuri primite, nicio asociere unică cu programul salvat.')
            else:
                ids=sorted(mapping,key=lambda aid:priorities[mapping[aid]],reverse=True)
                rows=[];failures=[];partial=len(ids)>8
                remaining=[aid for aid in ids if aid not in checked]
                if not remaining: checked=set();remaining=ids
                for aid in remaining[:8]:
                    try:
                        for page in (1,2):
                            batch=await a.af_get('/odds',{'fixture':aid,'page':page},ttl=900)
                            rows.extend(batch)
                            if len(batch)<10:break
                        else:partial=True
                        checked.add(aid)
                    except Exception as exc:
                        partial=True;failures.append(a.context_error(exc));checked.add(aid)
                        if getattr(exc,'status_code',None) in (403,429):break
                merge_quotes(a,quotes,extract(a,rows,mapping,datetime.now(timezone.utc)),now)
                notice=f'API-Football: {len(mapping)} meciuri asociate, {len(checked.intersection(mapping))} verificate în ciclul curent.'
                if partial:notice+=' Verificare etapizată, maximum 8 meciuri per actualizare.'
                if failures:notice+=' '+failures[0]
                notices.append(notice)
        except Exception as exc:
            notices.append('Verificare cote API-Football: '+a.context_error(exc))
    # 2) The Odds API completează / preia când API-Football nu dă cote.
    try:
        odds_notice=await _collect_odds_api(a,day,now,saved,candidates,quotes)
        if odds_notice:notices.append(odds_notice)
    except Exception as exc:
        notices.append('Verificare cote The Odds API: '+a.context_error(exc))
    if not notices and previous.get('notice'):
        return  # nimic nou în acest ciclu; păstrăm cache-ul existent
    final={k:list(v.values()) for k,v in quotes.items()}
    a.cache_write(key,{'quotes':final,'checked':list(checked),
                       'notice':' '.join(notices) or 'Cotele nu au fost încă verificate; apasă Actualizează.'},21600)

def for_candidate(data,p,now,minimum):
    accepted=[]
    for q in data.get('quotes',{}).get(str(p['match_id'])+':'+p['selection'],[]):
        try:
            stamp=datetime.fromisoformat(q['odds_updated_at']);price=float(q['odds'])
            if stamp.tzinfo is None or not math.isfinite(price) or not minimum<=price<=100:continue
            if stamp<=now and now-stamp<=timedelta(hours=6):accepted.append({**q,'odds':price})
        except (ValueError,TypeError,KeyError):continue
    return accepted


async def settle_quoted_europe(a):
    if not a.AF_TOKEN:return 0
    import json
    now=datetime.now(timezone.utc);pending={}
    with a.db() as c:
        known={r['af_fixture_id'] for r in c.execute('SELECT af_fixture_id FROM ticket_verified_scores')}
        for row in c.execute('SELECT selections FROM daily_tickets ORDER BY local_date DESC'):
            for p in json.loads(row['selections']):
                aid=p.get('af_fixture_id');kickoff=a.utc(p.get('kickoff'))
                if p.get('source')=='PitchAPI' and type(aid) is int and aid not in known and kickoff and kickoff<=now-timedelta(hours=2):pending[aid]=p
    ids=list(pending)[:20]
    if not ids:return 0
    try: raw=await a.af_get('/fixtures',{'ids':'-'.join(map(str,ids)),'timezone':'UTC'},ttl=300)
    except Exception:return 0
    changed=0
    with a.db() as c:
        for r in raw:
            f=r.get('fixture') or {};aid=f.get('id');p=pending.get(aid)
            if not p or (f.get('status') or {}).get('short') not in ('FT','AET','PEN'):continue
            date=a.utc(f.get('date'));kick=a.utc(p['kickoff'])
            if not date or abs((date-kick).total_seconds())>900:continue
            score=(r.get('score') or {}).get('fulltime') or {};h,k=score.get('home'),score.get('away')
            if not all(type(v) is int and v>=0 for v in (h,k)):continue
            changed+=c.execute('INSERT INTO ticket_verified_scores(af_fixture_id,actual_result,checked_at) VALUES(?,?,?) ON CONFLICT(af_fixture_id) DO NOTHING',(aid,f'{h}-{k}',now.isoformat())).rowcount
    return changed
