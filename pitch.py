"""Read-only PitchAPI Free adapter. No paid routes, no writes to predictions."""
import asyncio, hashlib, os, re, time, unicodedata
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta
import httpx
from fastapi import HTTPException

KEY=os.getenv('PITCHAPI_KEY','').strip()
BASE='https://api.pitchapi.dev/v1'
LIMIT=3000  # conservative public-app budget, below 15,000
lock=asyncio.Lock()
calls=deque()
blocked_until=0
MATCH_SECTIONS={'summary':'','stats':'/stats','lineups':'/lineups','h2h':'/h2h','shots':'/shots','events':'/events','momentum':'/momentum','players':'/players','halves':'/players/halves','advanced':'/advanced','advanced_players':'/advanced/players','network':'/advanced/network','heatmaps':'/heatmaps','live':'/live'}

def valid_id(v,prefix):
    if not re.fullmatch(prefix+r'_[A-Za-z0-9_-]{1,80}',v or ''): raise HTTPException(400,'Identificator PitchAPI invalid.')
    return v

def api_module():
    # Imported lazily to avoid circular import, including uvicorn app:app.
    import app
    return app

def quota_key(): return 'pitch:'+datetime.now(timezone.utc).date().isoformat()+':'+hashlib.sha256(KEY.encode()).hexdigest()[:20]

def quota():
    a=api_module()
    with a.db() as c: row=c.execute('SELECT requests FROM api_usage WHERE usage_key=?',(quota_key(),)).fetchone()
    used=row['requests'] if row else 0
    return {'configured':bool(KEY),'used':used,'limit':LIMIT,'remaining':max(0,LIMIT-used),'provider':'PitchAPI','reset':'00:00 UTC'}

def take():
    with api_module().db() as c:
        row=c.execute('INSERT INTO api_usage(usage_key,requests) VALUES(?,1) ON CONFLICT(usage_key) DO UPDATE SET requests=api_usage.requests+1 WHERE api_usage.requests<? RETURNING requests',(quota_key(),LIMIT)).fetchone()
        if row is None: raise HTTPException(429,'Limita zilnică locală PitchAPI a fost atinsă.')

inflight={}

async def _fetch(path,params,ttl,k):
    """Un singur apel per cheie; fără lock global pe rețea (6.10.0)."""
    global blocked_until
    a=api_module()
    cached=await asyncio.to_thread(a.cache_read,k)
    if cached is not None: return cached
    async with lock:
        now=time.monotonic()
        if now<blocked_until: raise HTTPException(429,'PitchAPI temporar în pauză; se folosesc datele salvate.')
        while calls and calls[0]<=now-60: calls.popleft()
        if len(calls)>=45: raise HTTPException(429,'Limita locală PitchAPI pe minut a fost atinsă; se folosesc datele salvate.')
        calls.append(now)
    await asyncio.to_thread(take)
    try:
        async with httpx.AsyncClient(timeout=6,follow_redirects=False) as client:
            r=await client.get(BASE+path,params=params,headers={'X-API-KEY':KEY})
    except httpx.HTTPError: raise HTTPException(503,'PitchAPI nu a răspuns la timp; se folosesc datele salvate.')
    if r.status_code==429:
        try: delay=int(r.headers.get('Retry-After','60'))
        except ValueError: delay=60
        blocked_until=time.monotonic()+max(60,min(delay,86400))
    if r.status_code!=200:
        messages={401:'Cheie PitchAPI invalidă sau cont suspendat.',403:'Date în afara planului gratuit sau acces refuzat.',404:'Date nepublicate sau indisponibile pentru acest meci.',429:'Limita PitchAPI a fost atinsă.'}
        if r.status_code==401: blocked_until=time.monotonic()+900
        raise HTTPException(r.status_code if r.status_code in messages else 503,messages.get(r.status_code,'PitchAPI momentan indisponibil.'))
    try: data=r.json()['data']
    except (ValueError,KeyError,TypeError): raise HTTPException(502,'Răspuns PitchAPI nevalid.')
    if not isinstance(data,(dict,list)): raise HTTPException(502,'Format PitchAPI nevalid.')
    await asyncio.to_thread(a.cache_write,k,data,ttl)
    return data

async def get(path,params=None,ttl=900):
    if not KEY: raise HTTPException(503,'Configurează PITCHAPI_KEY în Render.')
    a=api_module(); params=params or {}
    k=a.cache_key('pitch:'+hashlib.sha256(KEY.encode()).hexdigest()+path,params)
    cached=await asyncio.to_thread(a.cache_read,k)
    if cached is not None: return cached
    job=inflight.get(k)
    if job is None or job.done():
        job=asyncio.create_task(_fetch(path,params,ttl,k))
        inflight[k]=job
        job.add_done_callback(lambda _j,kk=k: inflight.pop(kk,None))
    return await asyncio.wait_for(asyncio.shield(job),timeout=10)

async def section(mid,part):
    valid_id(mid,'m')
    if part not in MATCH_SECTIONS: raise HTTPException(400,'Secțiune necunoscută.')
    return await get('/matches/'+mid+MATCH_SECTIONS[part],ttl=30 if part=='live' else 600)

def rows(data,key):
    return data if isinstance(data,list) else data.get(key,[]) if isinstance(data,dict) else []

async def fixtures(day):
    data=await get('/date/'+day.isoformat(),{'status':'all'},300)
    result=data if isinstance(data,list) else data.get('matches') if isinstance(data,dict) else None
    if not isinstance(result,list): raise HTTPException(502,'Format program PitchAPI nevalid.')
    return result

# Explicit aliases only: never match by arbitrary substring or fuzzy similarity.
TEAM_ALIASES = (
    ('PSV', 'PSV Eindhoven', 'Philips Sport Vereniging'),
    ('Atlético Madrid', 'Atlético de Madrid', 'Club Atlético de Madrid', 'Atletico Madrid'),
    ('Bayern München', 'Bayern Munich', 'FC Bayern München'),
    ('Inter', 'Internazionale', 'FC Internazionale Milano', 'Inter Milan'),
    ('Milan', 'AC Milan'), ('Paris Saint-Germain', 'Paris SG', 'PSG'),
    ('Sporting CP', 'Sporting Clube de Portugal', 'Sporting Lisbon'),
    ('Ajax', 'AFC Ajax', 'Ajax Amsterdam'), ('Benfica', 'SL Benfica', 'Sport Lisboa e Benfica'),
    ('Braga', 'SC Braga', 'Sporting Clube de Braga'), ('Porto', 'FC Porto'),
    ('Bayer Leverkusen', 'Bayer 04 Leverkusen'), ('Borussia Dortmund', 'BVB 09 Borussia Dortmund'),
    ('RB Leipzig', 'RasenBallsport Leipzig'), ('Marseille', 'Olympique de Marseille'),
    ('Lyon', 'Olympique Lyonnais'), ('Brest', 'Stade Brestois 29'),
    ('Lille', 'Lille OSC', 'LOSC Lille'), ('Monaco', 'AS Monaco'),
    ('Roma', 'AS Roma'), ('Napoli', 'SSC Napoli'), ('Lazio', 'SS Lazio'),
    ('Juventus', 'Juventus FC'), ('Atalanta', 'Atalanta BC'),
    ('Athletic Club', 'Athletic Bilbao'), ('Real Betis', 'Real Betis Balompié'),
    ('Girona', 'Girona FC'), ('Sevilla', 'Sevilla FC'),
    ('Newcastle United', 'Newcastle United FC'), ('Tottenham Hotspur', 'Tottenham Hotspur FC'),
    ('FC København', 'FC Copenhagen', 'FC Kobenhavn'), ('Salzburg', 'Red Bull Salzburg', 'FC Salzburg'),
    ('FK Crvena Zvezda', 'Red Star Belgrade', 'Crvena Zvezda'),
    ('Union St.Gilloise', 'Union Saint-Gilloise', 'Royale Union Saint-Gilloise'),
    ('Shakhtar Donetsk', 'FC Shakhtar Donetsk'), ('Dynamo Kyiv', 'Dynamo Kiev'),
    ('Sparta Prague', 'Sparta Praha'), ('Slavia Prague', 'Slavia Praha'),
    ('Viktoria Plzeň', 'Viktoria Pilsen'), ('Bodø/Glimt', 'Bodo Glimt'),
    ('FCSB', 'Fotbal Club FCSB'), ('CFR Cluj', 'CFR 1907 Cluj', 'FC CFR 1907 Cluj'),
)

def words(value):
    value=str(value or '').casefold().replace('ø','o').replace('ł','l').replace('đ','d').replace('ß','ss')
    value=''.join(c for c in unicodedata.normalize('NFKD',value) if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[a-z0-9]+',value))

def team_name(value):
    return ' '.join(w for w in words(value).split() if w not in {'fc','cf','afc','sc','ac','club','fk','sk','as','ssc','calcio'})

ALIASES={team_name(n):team_name(group[0]) for group in TEAM_ALIASES for n in group}

def team_key(value):
    n=team_name(value); return ALIASES.get(n,n)

# Country disambiguates competitions with identical names in different nations.
COMP_CODES={
    'CL':('international',('champions league','uefa champions league')),
    'EL':('international',('europa league','uefa europa league')),
    'ECL':('international',('conference league','uefa conference league','uefa europa conference league')),
    'WC':('international',('world cup','fifa world cup')),
    'PL':('england',('premier league',)), 'ELC':('england',('championship',)),
    'PD':('spain',('laliga','la liga','primera division')),
    'SA':('italy',('serie a',)), 'BL1':('germany',('bundesliga',)),
    'FL1':('france',('ligue 1',)), 'PPL':('portugal',('liga portugal','primeira liga')),
    'DED':('netherlands',('eredivisie',)), 'BSA':('brazil',('serie a','campeonato brasileiro serie a')),
}

COUNTRIES={'eng':'england','gb eng':'england','gbeng':'england','en':'england','esp':'spain','es':'spain','ita':'italy','it':'italy','deu':'germany','ger':'germany','de':'germany','fra':'france','fr':'france','prt':'portugal','por':'portugal','pt':'portugal','nld':'netherlands','ned':'netherlands','nl':'netherlands','bra':'brazil','br':'brazil','rou':'romania','ro':'romania','rus':'russia','ru':'russia','world':'international','europe':'international','int':'international','intl':'international','ww':'international','xx':'international'}
def country_name(value):
    n=words(value); return COUNTRIES.get(n,n)

def competition_match(m,r):
    """True for verified competition, False for a contradiction, None for missing metadata."""
    c=m.get('competition') or {}; league=r.get('league') or {}
    if not isinstance(league,dict): return None
    n=words(league.get('name')); country=country_name(league.get('country') or league.get('country_code'))
    expected=COMP_CODES.get(c.get('code'))
    if not expected:
        name=words(c.get('name')); area=words((c.get('area') or m.get('area') or {}).get('name'))
        if not name or not n: return None
        if name!=n: return False
        if area and country: return area==country
        return None
    area,names=expected
    if n and n not in names: return False
    if country and country!=area: return False
    if n in names and (country==area or area=='international'): return True
    return None

def mapped_teams(m):
    ids=[(m.get(side+'Team') or {}).get('id') for side in ('home','away')]
    result={}
    with api_module().db() as c:
        for side,tid in zip(('home','away'),ids):
            if type(tid) is int and tid>0:
                row=c.execute('SELECT pitch_team_id FROM pitch_team_links WHERE fd_team_id=?',(tid,)).fetchone()
                if row: result[side]=row['pitch_team_id']
    return result

def remember_teams(m,r):
    # Learn only from uniquely identified fixtures with independently matched names.
    with api_module().db() as c:
        for side in ('home','away'):
            left=m.get(side+'Team') or {}; right=r.get(side+'_team') or {}
            tid=left.get('id'); pid=right.get('id')
            if type(tid) is int and tid>0 and isinstance(pid,str) and re.fullmatch(r't_[A-Za-z0-9_-]{1,80}',pid):
                c.execute('INSERT INTO pitch_team_links(fd_team_id,pitch_team_id) VALUES(?,?) ON CONFLICT DO NOTHING',(tid,pid))

def name_matches(left,right):
    target=team_key(right.get('name'))
    if not target: return False
    # Full name first. Short name is accepted only with a verified competition.
    return bool(team_key(left.get('name'))==target)

async def find_match(m,report=None):
    a=api_module(); stamp=a.utc(m.get('utcDate'))
    report=report if report is not None else {}
    if stamp is None: report['reason']='Ora meciului lipsește sau nu are fus orar.'; return None
    if m.get('source')=='PitchAPI' and a.euro_model.valid(m.get('id'),'m'):
        raw=await section(m['id'],'summary')
        if isinstance(raw,dict) and raw.get('id')==m['id']:
            report.update(reason='Identificator PitchAPI direct',difference_minutes=0);return raw
        report['reason']='Rezumatul PitchAPI nu confirmă identificatorul.';return None
    mapped=mapped_teams(m); candidates={}; examined=0; relevant=0; catalogue=None
    days=sorted({(stamp+timedelta(hours=h)).date() for h in (-2,0,2)})
    for day in days:
        for r in await fixtures(day):
            if not isinstance(r,dict): continue
            t=a.utc(r.get('time_utc')); mid=r.get('id')
            if not t or not isinstance(mid,str) or not re.fullmatch(r'm_[A-Za-z0-9_-]{1,80}',mid): continue
            delta=abs((t-stamp).total_seconds()); examined+=1
            if delta>7200: continue
            comp=competition_match(m,r)
            # Match listings only contain a LeagueRef; country lives in the catalogue.
            league=r.get('league') or {}; source_comp=m.get('competition') or {}
            if comp is None and league.get('id') and league.get('name') and (source_comp.get('code') or source_comp.get('name')):
                if catalogue is None:
                    catalogue={x.get('id'):x for x in rows(await get('/leagues',ttl=86400),'leagues') if isinstance(x,dict)}
                extra=catalogue.get(league['id']) or {}
                comp=competition_match(m,{**r,'league':{**league,**extra}})
                if comp is None: continue  # no country confirmation for a known competition

            if comp is False or delta>(7200 if comp is True else 900): continue
            relevant+=1; independently=True; valid=True
            for side in ('home','away'):
                left=m.get(side+'Team') or {}; right=r.get(side+'_team') or {}
                exact=name_matches(left,right)
                short=comp is True and bool(team_key(left.get('shortName'))) and team_key(left.get('shortName'))==team_key(right.get('name'))
                saved=mapped.get(side); rid=right.get('id')
                if saved and rid and saved!=rid: valid=False; break
                if not (exact or short or (comp is True and saved and saved==rid)): valid=False; break
                independently=independently and exact
            if valid: candidates[mid]=(r,comp,independently,delta)
    report.update(examined=examined,eligible=relevant,candidates=len(candidates))
    if len(candidates)!=1:
        report['reason']=('Mai multe meciuri corespund; asocierea a fost refuzată.' if candidates else
            'PitchAPI nu a returnat meciuri în intervalul verificat.' if not relevant else
            'Nicio pereche de echipe nu a putut fi confirmată în competiția și intervalul verificat.')
        return None
    r,comp,independent,delta=next(iter(candidates.values()))
    if comp is True and independent and delta<=900: remember_teams(m,r)
    report.update(reason='Asociere unică prin echipe, oră UTC și competiție' if comp is True else 'Asociere unică strictă prin echipe și oră UTC', difference_minutes=round(delta/60,1))
    return r

TRANSLATIONS={'expectedgoals':'xG','totalshots':'Șuturi','shotsontarget':'Șuturi pe poartă','cornerkicks':'Cornere','corners':'Cornere','yellowcards':'Cartonașe galbene','redcards':'Cartonașe roșii','fouls':'Faulturi','ballpossession':'Posesie','possession':'Posesie'}
def norm(s): return re.sub('[^a-z0-9]','',str(s).lower())
def stats_blocks(data):
    if not isinstance(data,dict): return []
    period=next((p for p in data.get('periods',[]) if norm(p.get('period')) in ('all','fulltime','match','fullmatch')),None)
    if period is None: return []  # never confuse a half with full match
    result=[]
    for side in ('home','away'):
        vals={}
        for g in period.get('groups',[]):
            for i in g.get('items',[]):
                label=TRANSLATIONS.get(norm(i.get('key'))) or TRANSLATIONS.get(norm(i.get('title'))) or i.get('title') or i.get('key')
                if label and i.get(side) not in (None,'','-','—'): vals[label]=i[side]
        result.append({'team':(data.get(side+'_team') or {}).get('name'),'values':vals})
    return result

def lineups(data):
    out=[]
    for side in ('home','away'):
        r=data.get(side) or {}
        if not r.get('starters'): continue
        out.append({'team':(data.get(side+'_team') or {}).get('name'),'formation':r.get('formation'),'coach':(r.get('coach') or {}).get('name'),'confirmed':r.get('confirmed') is True,'players':[p.get('name') for p in r['starters']]})
    return out

async def recent(match):
    a=api_module(); cutoff=min(a.utc(match['time_utc']),datetime.now(timezone.utc)); lid=valid_id((match.get('league') or {}).get('id'),'l')
    history=rows(await get('/leagues/'+lid+'/matches',{'status':'played'},3600),'matches')
    result=[]
    for side in ('home','away'):
        team=match.get(side+'_team') or {}; tid=team.get('id'); games=[]
        for r in history:
            t=a.utc(r.get('time_utc'))
            if not t or t>=cutoff or r.get('status')!='finished': continue
            if tid and any((r.get(s+'_team') or {}).get('id')==tid for s in ('home','away')): games.append(r)
        games=sorted(games,key=lambda r:a.utc(r['time_utc']),reverse=True)[:5]; values=defaultdict(list); n=0
        async def _blocks(r):
            try: return r,stats_blocks(await asyncio.wait_for(section(r['id'],'stats'),timeout=8))
            except Exception: return r,None
        for r,blocks in await asyncio.gather(*(_blocks(r) for r in games)):
            if blocks is None: continue
            if len(blocks)!=2: continue
            idx=0 if (r.get('home_team') or {}).get('id')==tid else 1
            own=blocks[idx]['values']; other=blocks[1-idx]['values']; n+=bool(own)
            for k,v in {**own,'xGA':other.get('xG')}.items():
                try: values[k].append(float(str(v).rstrip('%')))
                except (ValueError,TypeError): pass
        result.append({'team':team.get('name'),'matches':n,'values':{k:{'mean':round(sum(v)/len(v),2),'n':len(v)} for k,v in values.items() if v}})
    return result

async def enrich(m,out):
    out['quota']=quota(); out['notices'].append('Sursă suplimentară: PitchAPI. Date de context, nu factori validați ai modelului.')
    report={}
    try: match=await find_match(m,report)
    except HTTPException as e: out['notices'].append(str(e.detail)); return out
    out['pitch_association']=report
    if not match:
        out['notices'].append(report.get('reason','Asociere PitchAPI indisponibilă.')+''); return out
    out['notices'].append(report['reason']+' · diferență de oră '+str(report['difference_minutes'])+' min.')
    mid=match['id']; out['pitch_id']=mid
    # 6.10.0: secțiunile în paralel, cu deadline; o secțiune lentă nu
    # mai blochează analiza întreagă.
    async def _part(part):
        try: return part,await asyncio.wait_for(section(mid,part),timeout=8),None
        except Exception as e: return part,None,e
    for part,d,e in await asyncio.gather(*(_part(p) for p in ('summary','lineups','stats'))):
        if e is not None:
            out['notices'].append(part+': '+(str(e.detail) if isinstance(e,HTTPException) else 'indisponibil momentan'))
        elif part=='summary': out.update(venue=d.get('stadium'),referee=d.get('referee'))
        elif part=='lineups': out['lineups']=lineups(d)
        else: out['statistics']=stats_blocks(d)
    try: out['recent_statistics']=await asyncio.wait_for(recent(match),timeout=12)
    except Exception as e: out['notices'].append('Medii istorice PitchAPI: '+(str(e.detail) if isinstance(e,HTTPException) else 'indisponibile momentan'))
    out['quota']=quota(); return out
