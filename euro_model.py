"""Experimental European cup estimates. Separate statistical model; qualified selections may appear on the daily ticket."""
import json, re
from functools import lru_cache
from datetime import datetime, timedelta, timezone

VERSION='EURO-1.2'
MIN_TEAM=4



# At most one option in each direction/family, so nested markets do not fill all slots.
MARKETS={
    '1X2': ('1','X','2'), 'Double chance': ('1X','X2','12'),
    'Total over': ('Over 1.5','Over 2.5'), 'Total under': ('Under 2.5','Under 3.5'),
    'BTTS': ('BTTS Yes','BTTS No'), 'Home goals': ('Home Over 0.5',), 'Away goals': ('Away Over 0.5',)}


def market_name(family):
    return 'Over/Under' if family.startswith('Total ') else family


def extended_probabilities(a,scores):
    q=a.probabilities(scores)
    q.update({'Under 3.5':sum(v for (h,k),v in scores.items() if h+k<=3),
              'Home Over 0.5':sum(v for (h,k),v in scores.items() if h>0),
              'Away Over 0.5':sum(v for (h,k),v in scores.items() if k>0)})
    return q


def options(a,p):
    """Use immutable saved probabilities, never re-fit old forecasts with later outcomes."""
    if isinstance(p.get('variants'),list):
        out=[dict(v) for v in p['variants']]
        for v in out:
            if hasattr(a,'calibration'): a.calibration.decorate(v)
        return out
    q=p.get('probabilities') or {}; q=dict(q)
    if all(isinstance(q.get(k),(float,int)) for k in ('1','X','2')):
        for k in ('1X','X2','12'): q.setdefault(k,sum(q[c] for c in k))
    if isinstance(q.get('BTTS Yes'),(float,int)): q.setdefault('BTTS No',1-q['BTTS Yes'])
    rates=p.get('expected_goals') or []
    valid_rates=len(rates)==2 and all(isinstance(x,(int,float)) and .1<=x<=5 for x in rates)
    if valid_rates:
        # These three markets are invariant to the Dixon–Coles correction: its
        # four low-score adjustments cancel in each team marginal and in totals <=3.
        marginal=legacy_marginals(a,*rates)
        for k in ('Under 3.5','Home Over 0.5','Away Over 0.5'): q.setdefault(k,marginal[k])
    stress=p.get('scenario_min')
    if stress is None:
        # Legacy forecasts retained verbatim. Check sensitivity of their saved rates,
        # allowing a range of Dixon–Coles corrections (rho wasn't stored in 1.1).
        if valid_rates:
            stress=legacy_scenario_min(a,*rates)
        else: stress={}
    candidates=[]
    for family,keys in MARKETS.items():
        eligible=[k for k in keys if isinstance(q.get(k),(float,int)) and .55<=q[k]<=1.00000001]
        if not eligible: continue
        k=max(eligible,key=lambda k:(q[k],k)); prob=min(1.,q[k]); low=stress.get(k)
        candidates.append({'market':market_name(family),'selection':k,'probability':prob,'scenario_min':min(prob,low) if isinstance(low,(int,float)) else None})
    for v in candidates:
        if hasattr(a,'calibration'): a.calibration.decorate(v)
    return sorted(candidates,key=lambda x:(-(x.get('selection_score') or x['probability']),x['selection']))[:5]


def scenario_min(a,lh,la,rhos,additional=()):
    scenarios=[extended_probabilities(a,a.score_distribution(lh*x,la*y,rho))
               for x in (.85,1.,1.15) for y in (.85,1.,1.15) for rho in rhos]+list(additional)
    return {k:min(q[k] for q in scenarios) for k in scenarios[0]}


@lru_cache(maxsize=1024)
def legacy_marginals(a,lh,la):
    return extended_probabilities(a,a.score_distribution(lh,la,0))

@lru_cache(maxsize=1024)
def legacy_scenario_min(a,lh,la):
    return scenario_min(a,lh,la,(-.1,0,.1))

def decorate(a,p):
    result=dict(p); result['variants']=options(a,p)
    for v in result['variants']:
        v['status']='PENDING'
        if p.get('actual_result') and p.get('status') in ('WON','LOST'):
            try:
                h,k=map(int,p['actual_result'].split('-')); won=a.prediction_won(v['market'],v['selection'],h,k)
                if won is not None: v['status']='WON' if won else 'LOST'
            except (ValueError,TypeError): pass
    return result


def init(con):
    con.execute('''CREATE TABLE IF NOT EXISTS euro_predictions (
        match_id TEXT PRIMARY KEY, local_date TEXT NOT NULL, kickoff TEXT NOT NULL,
        created_at TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING', actual_result TEXT)''')
    con.execute('CREATE INDEX IF NOT EXISTS idx_euro_day ON euro_predictions(local_date)')


def valid(value,prefix):
    return isinstance(value,str) and bool(re.fullmatch(prefix+r'_[A-Za-z0-9_-]{1,80}',value))


def rows(a, day):
    with a.db() as c:
        return [decorate(a,{**json.loads(r['payload']), 'status':r['status'], 'actual_result':r['actual_result']}) for r in c.execute('SELECT * FROM euro_predictions WHERE local_date=? ORDER BY kickoff,match_id',(day.isoformat(),))]


def historical(a, raw, now):
    games={}
    for r in raw:
        if not isinstance(r,dict) or r.get('status')!='finished': continue
        mid=r.get('id'); t=a.utc(r.get('time_utc'))
        h=(r.get('home_team') or {}).get('id'); v=(r.get('away_team') or {}).get('id')
        x,y=r.get('score_home'),r.get('score_away')
        if not valid(mid,'m') or not valid(h,'t') or not valid(v,'t') or h==v or not t or t>=now or not all(type(z) is int and 0<=z<=30 for z in (x,y)): continue
        age=(now-t).total_seconds()/86400
        if age>550: continue
        games[mid]=(t,h,v,x,y,2**(-age/120))
    return sorted(games.values())


async def generate(a, fixtures, today, now):
    with a.db() as c:
        existing={r['match_id'] for r in c.execute('SELECT match_id FROM euro_predictions WHERE local_date=?',(today.isoformat(),))}
    upcoming=[m for m in fixtures if m['id'] not in existing and m.get('status')=='TIMED' and a.utc(m.get('utcDate')) and a.utc(m['utcDate'])>now]
    result={'new':0,'pending_fixtures':len(upcoming),'already_saved':len(existing),'insufficient':0,'notices':[],'reasons':{},'pool_size':None,'low_sample':0,'baseline':0,'model_version':VERSION}
    eligible=[m for m in upcoming if valid(m.get('pitch_league_id'),'l') and all(valid((m.get(side+'Team') or {}).get('id'),'t') for side in ('home','away'))]
    result['insufficient']=len(upcoming)-len(eligible)
    result['reasons']={m['id']:'Identificatori de echipă sau competiție lipsă din API.' for m in upcoming if m not in eligible}
    if not eligible or not a.pitch.KEY: return result
    leagues={m['pitch_league_id'] for m in eligible}
    try:
        catalogue=await a.pitch.get('/leagues',ttl=86400)
        for l in a.pitch.rows(catalogue,'leagues'):
            if isinstance(l,dict) and valid(l.get('id'),'l') and a.european_cup_code(l): leagues.add(l['id'])
    except Exception:
        result['notices'].append('Catalogul PitchAPI indisponibil; se folosesc competițiile identificate în program.')
    start_year=today.year if today.month>=7 else today.year-1
    raw=[]
    for lid in sorted(leagues):
        for year in (start_year,start_year-1):
            try:
                data=await a.pitch.get('/leagues/'+lid+'/matches',{'season':f'{year}/{year+1}','status':'played'},ttl=1800 if year==start_year else 86400)
                items=data if isinstance(data,list) else data.get('matches') if isinstance(data,dict) else None
                if not isinstance(items,list): raise ValueError('invalid matches')
                raw.extend(items)
            except Exception:
                result['notices'].append(f'Istoric PitchAPI indisponibil: {lid}, {year}/{year+1}.')
        # Provider default season can remain available even if explicit season filters fail.
        if not any(isinstance(r,dict) and (r.get('league') or {}).get('id')==lid for r in raw):
            try:
                data=await a.pitch.get('/leagues/'+lid+'/matches',{'status':'played'},ttl=1800)
                items=a.pitch.rows(data,'matches')
                if isinstance(items,list): raw.extend(items)
            except Exception:
                result['notices'].append(f'Istoric implicit PitchAPI indisponibil: {lid}.')
    games=historical(a,raw,now); fit=a.fit_strengths(games)
    recent_games=[(*g[:5],2**(-((now-g[0]).total_seconds()/86400)/45)) for g in games if (now-g[0]).days<=180]
    recent_fit=a.fit_strengths(recent_games)
    result['pool_size']=len(games)
    for m in eligible:
        h=m['homeTeam']['id']; v=m['awayTeam']['id']; kickoff=a.utc(m['utcDate'])
        hn=len(a.team_form(games,h)[0]); vn=len(a.team_form(games,v)[0])
        if not fit:
            result['insufficient']+=1
            result['reasons'][m['id']]=f'Numai {len(games)} rezultate europene valide; sunt necesare minimum 25.'
            continue
        # Regularized neutral strength for unseen teams; never claim it is team-specific evidence.
        quality='BASELINE' if min(hn,vn)==0 else 'LOW' if min(hn,vn)<MIN_TEAM else 'STANDARD'
        if quality=='BASELINE': result['baseline']+=1
        elif quality=='LOW': result['low_sample']+=1
        rates,rho,_=fit; lh,la=rates(h,v); scores=a.score_distribution(lh,la,rho); probs=extended_probabilities(a,scores)
        recent=[]
        if recent_fit and h in recent_fit[2] and v in recent_fit[2] and min(len(a.team_form(recent_games,t)[0]) for t in (h,v))>=4:
            rh,rv=recent_fit[0](h,v); recent=[extended_probabilities(a,a.score_distribution(rh,rv,recent_fit[1]))]
        stress=scenario_min(a,lh,la,(rho,),recent)
        outcome=max(('1','X','2'),key=lambda k:probs[k]); mode=max(scores,key=scores.get)
        stamp=datetime.now(timezone.utc)
        if stamp>=kickoff:
            result['reasons'][m['id']]='Meciul a început în timpul calculului; nu se publică retroactiv.'
            continue
        payload={'match_id':m['id'],'kickoff':kickoff.isoformat(),'home_team':m['homeTeam']['name'],'away_team':m['awayTeam']['name'],'competition':m['competition']['name'],'model_version':VERSION,'source_updated':stamp.isoformat(),'created_at':stamp.isoformat(),'market':'1X2 (experimental, scor furnizor)','selection':outcome,'probability':probs[outcome],'probabilities':probs,'expected_goals':[lh,la],'score_mode':list(mode),'sample':[hn,vn],'pool_size':len(games),'data_quality':quality,'scenario_min':stress,'recent_check':bool(recent)}
        payload['variants']=options(a,payload)
        with a.db() as c:
            result['new']+=c.execute('INSERT INTO euro_predictions(match_id,local_date,kickoff,created_at,payload) VALUES(?,?,?,?,?) ON CONFLICT(match_id) DO NOTHING',(m['id'],today.isoformat(),kickoff.isoformat(),stamp.isoformat(),json.dumps(payload,ensure_ascii=False))).rowcount
    return result


def settle(a, matches):
    changed=0
    with a.db() as c:
        for m in matches:
            if m.get('status')!='FINISHED': continue
            sc=(m.get('score') or {}).get('fullTime') or {}; h,v=sc.get('home'),sc.get('away')
            if not all(type(z) is int and z>=0 for z in (h,v)): continue
            row=c.execute("SELECT payload,created_at,kickoff FROM euro_predictions WHERE match_id=? AND status='PENDING'",(m['id'],)).fetchone()
            if not row or not a.utc(row['created_at'])<a.utc(row['kickoff']): continue
            p=json.loads(row['payload']); actual='1' if h>v else '2' if h<v else 'X'
            changed+=c.execute("UPDATE euro_predictions SET status=?,actual_result=? WHERE match_id=? AND status='PENDING'",('WON' if p['selection']==actual else 'LOST',f'{h}-{v}',m['id'])).rowcount
    return changed


async def settle_pending(a):
    if not a.pitch.KEY: return 0
    with a.db() as c:
        pending=[r['local_date'] for r in c.execute("SELECT DISTINCT local_date FROM euro_predictions WHERE status='PENDING' AND julianday(kickoff)<=julianday('now') ORDER BY local_date LIMIT 10")]
    changed=0
    for day in pending:
        d=datetime.fromisoformat(day).date()
        _,start,end=a.day_bounds(datetime.combine(d,datetime.min.time(),tzinfo=a.LOCAL_TZ))
        try:
            matches,_,_,_=await a.pitch_day_schedule(d,start,end)
            changed+=settle(a,matches)
        except Exception: pass
    return changed
