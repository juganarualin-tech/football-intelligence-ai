"""Pre-match price snapshots; never manufacture market prices from probabilities."""
from datetime import datetime, timezone, timedelta
import math, json
import asyncio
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
    if not a.AF_TOKEN:
        return {'quotes':{},'notice':'API-Football nu este activ. Verifică API_FOOTBALL_KEY și ENABLE_API_FOOTBALL=1 în Render.'}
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
                    key=str(mid)+':'+selection; q={'odds':price,'bookmaker':str(b['name']),'bookmaker_id':str(b['id']),'odds_updated_at':stamp.isoformat(),'af_fixture_id':f['id'],'first_odds':price,'first_odds_at':stamp.isoformat(),'last_odds':price}
                    bucket=quotes.setdefault(key,{})
                    previous=bucket.get(q['bookmaker_id'])
                    if not previous or previous['odds_updated_at']<q['odds_updated_at']:
                        if previous:
                            q['first_odds']=previous.get('first_odds') or previous['odds']
                            q['first_odds_at']=previous.get('first_odds_at') or previous['odds_updated_at']
                        bucket[q['bookmaker_id']]=q
    return {k:list(v.values()) for k,v in quotes.items()}

async def collect(a):
    async with collect_lock:
        await _collect(a)

async def _collect(a):
    day,start,end=a.day_bounds();now=datetime.now(timezone.utc)
    if not a.AF_TOKEN:return
    with a.db() as c:
        ticket=c.execute('SELECT selections FROM daily_tickets WHERE local_date=?',(day.isoformat(),)).fetchone()
        saved=json.loads(ticket['selections']) if ticket else []
        # A saved estimative ticket still needs real odds collected before
        # kickoff; stop only when it already has odds or a match has started.
        # Continuă colectarea înainte de start și după apariția cotelor,
        # pentru mișcarea cotelor (prima vs ultima cotă reală).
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
    throttle=a.cache_key('ticket-odds-retry-v2',{'day':day.isoformat()})
    if a.cache_read(throttle) is not None:return
    previous=a.cache_read(key) or {}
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
            # Prefer the regular model when both providers refer to one event.
            if aid in mapping and type(mapping[aid]) is type(m['id']) and mapping[aid]!=m['id']:ambiguous.add(aid)
            elif aid not in mapping or priorities[m['id']]>priorities[mapping[aid]]:mapping[aid]=m['id']
        for aid in ambiguous:mapping.pop(aid,None)
        if not mapping:
            a.cache_write(key,{'quotes':{},'notice':f'API-Football: {len(raw)} meciuri primite, nicio asociere unică cu programul salvat.'},600);return
        # Request actual forecast fixtures directly instead of scanning unrelated matches worldwide.
        ids=sorted(mapping,key=lambda aid:priorities[mapping[aid]],reverse=True)
        rows=[];failures=[];partial=len(ids)>8
        checked=set(previous.get('checked',[]))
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
        fresh=extract(a,rows,mapping,datetime.now(timezone.utc))
        # Merge snapshots by bookmaker, retaining only currently valid timestamps.
        quotes={}
        for k,items in previous.get('quotes',{}).items():
            for q in items:
                stamp=a.utc(q.get('odds_updated_at'))
                if stamp and now-timedelta(hours=6)<=stamp<=now and q.get('af_fixture_id') in mapping:
                    quotes.setdefault(k,{})[q['bookmaker_id']]=q
        for k,items in fresh.items():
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
        quotes={k:list(v.values()) for k,v in quotes.items()}
        notice=f'API-Football: {len(mapping)} meciuri asociate, {len(checked.intersection(mapping))} verificate în ciclul curent, {len(quotes)} piețe cu cote recente.'
        if partial:notice+=' Verificare etapizată, maximum 8 meciuri per actualizare.'
        if failures:notice+=' '+failures[0]
        a.cache_write(key,{'quotes':quotes,'checked':list(checked),'notice':notice},21600)
    except Exception as exc:
        a.cache_write(key,{'quotes':previous.get('quotes',{}),'checked':previous.get('checked',[]),'notice':'Verificare cote: '+a.context_error(exc)},1800)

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
