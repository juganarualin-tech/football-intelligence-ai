"""Experimental European cup estimates. Separate from selective 4.4.0 and tickets."""
import json, re
from datetime import datetime, timedelta, timezone

VERSION='EURO-1.1'
MIN_TEAM=4


def init(con):
    con.execute('''CREATE TABLE IF NOT EXISTS euro_predictions (
        match_id TEXT PRIMARY KEY, local_date TEXT NOT NULL, kickoff TEXT NOT NULL,
        created_at TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING', actual_result TEXT)''')
    con.execute('CREATE INDEX IF NOT EXISTS idx_euro_day ON euro_predictions(local_date)')


def valid(value,prefix):
    return isinstance(value,str) and bool(re.fullmatch(prefix+r'_[A-Za-z0-9_-]{1,80}',value))


def rows(a, day):
    with a.db() as c:
        return [{**json.loads(r['payload']), 'status':r['status'], 'actual_result':r['actual_result']} for r in c.execute('SELECT * FROM euro_predictions WHERE local_date=? ORDER BY kickoff,match_id',(day.isoformat(),))]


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
    existing={r['match_id'] for r in rows(a,today)}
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
        rates,rho,_=fit; lh,la=rates(h,v); scores=a.score_distribution(lh,la,rho); probs=a.probabilities(scores)
        outcome=max(('1','X','2'),key=lambda k:probs[k]); mode=max(scores,key=scores.get)
        stamp=datetime.now(timezone.utc)
        if stamp>=kickoff:
            result['reasons'][m['id']]='Meciul a început în timpul calculului; nu se publică retroactiv.'
            continue
        payload={'match_id':m['id'],'kickoff':kickoff.isoformat(),'home_team':m['homeTeam']['name'],'away_team':m['awayTeam']['name'],'competition':m['competition']['name'],'model_version':VERSION,'source_updated':stamp.isoformat(),'created_at':stamp.isoformat(),'market':'1X2 (experimental, scor furnizor)','selection':outcome,'probability':probs[outcome],'probabilities':probs,'expected_goals':[lh,la],'score_mode':list(mode),'sample':[hn,vn],'pool_size':len(games),'data_quality':quality}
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
