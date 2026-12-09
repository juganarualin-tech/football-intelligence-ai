"""Read-only PitchAPI Free adapter. No paid routes, no writes to predictions."""
import asyncio, hashlib, os, re, time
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

async def get(path,params=None,ttl=900):
    global blocked_until
    if not KEY: raise HTTPException(503,'Configurează PITCHAPI_KEY în Render.')
    a=api_module(); params=params or {}; k=a.cache_key('pitch:'+hashlib.sha256(KEY.encode()).hexdigest()+path,params)
    cached=a.cache_read(k)
    if cached is not None: return cached
    async with lock:
        cached=a.cache_read(k)
        if cached is not None: return cached
        now=time.monotonic()
        if now<blocked_until: raise HTTPException(429,'PitchAPI temporar în pauză; încearcă mai târziu.')
        while calls and calls[0]<=now-60: calls.popleft()
        if len(calls)>=45: raise HTTPException(429,'Limita locală pe minut a fost atinsă.')
        take(); calls.append(now)
        try:
            async with httpx.AsyncClient(timeout=12,follow_redirects=False) as client:
                r=await client.get(BASE+path,params=params,headers={'X-API-KEY':KEY})
        except httpx.HTTPError: raise HTTPException(503,'PitchAPI momentan indisponibil.')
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
        a.cache_write(k,data,ttl); return data

async def section(mid,part):
    valid_id(mid,'m')
    if part not in MATCH_SECTIONS: raise HTTPException(400,'Secțiune necunoscută.')
    return await get('/matches/'+mid+MATCH_SECTIONS[part],ttl=30 if part=='live' else 600)

def rows(data,key):
    return data if isinstance(data,list) else data.get(key,[]) if isinstance(data,dict) else []

async def fixtures(day): return rows(await get('/date/'+day.isoformat(),{'status':'all'},300),'matches')

async def find_match(m):
    a=api_module(); stamp=a.utc(m.get('utcDate'))
    if stamp is None: return None
    found=[]
    for r in await fixtures(stamp.date()):
        t=a.utc(r.get('time_utc'))
        if not t or abs((t-stamp).total_seconds())>900: continue
        if all(a.canonical_team((m.get(s+'Team') or {}).get('name')) and a.canonical_team((m.get(s+'Team') or {}).get('name'))==a.canonical_team((r.get(s+'_team') or {}).get('name')) for s in ('home','away')): found.append(r)
    return found[0] if len(found)==1 else None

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
        for r in games:
            try: blocks=stats_blocks(await section(r['id'],'stats'))
            except HTTPException: continue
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
    try: match=await find_match(m)
    except HTTPException as e: out['notices'].append(str(e.detail)); return out
    if not match: out['notices'].append('Nu există o asociere unică PitchAPI prin echipe și oră. Folosește centrul PitchAPI.'); return out
    mid=match['id']; out['pitch_id']=mid
    for part in ('summary','lineups','stats'):
        try:
            d=await section(mid,part)
            if part=='summary': out.update(venue=d.get('stadium'),referee=d.get('referee'))
            elif part=='lineups': out['lineups']=lineups(d)
            else: out['statistics']=stats_blocks(d)
        except HTTPException as e: out['notices'].append(part+': '+str(e.detail))
    try: out['recent_statistics']=await recent(match)
    except HTTPException as e: out['notices'].append('Medii istorice PitchAPI: '+str(e.detail))
    out['quota']=quota(); return out
