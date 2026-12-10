"""Read-only context for European forecasts, including previously saved predictions."""
from datetime import datetime, timezone
import json


def picks(a,day):
    with a.db() as c:
        return {r['match_id']: {**{k:p[k] for k in ('match_id','kickoff','home_team','away_team','competition')}, 'max_probability':p['probability']} for r in c.execute('SELECT * FROM euro_predictions WHERE local_date=?',(day.isoformat(),)) if (p:=json.loads(r['payload']))}

async def fixtures(a,day,start,end):
    data=a.remembered_pitch_matches(day)
    if a.pitch.KEY:
        try: data,_,_,_=await a.pitch_day_schedule(day,start,end)
        except Exception: pass
    return {m['id']:m for m in data}

async def history(a,day,fixtures):
    lids={m.get('pitch_league_id') for m in fixtures.values()}
    try:
        catalogue=await a.pitch.get('/leagues',ttl=86400)
        lids.update(l['id'] for l in a.pitch.rows(catalogue,'leagues') if a.european_cup_code(l) and a.euro_model.valid(l.get('id'),'l'))
    except Exception: pass
    year=day.year if day.month>=7 else day.year-1
    rows={}; failures=[]
    for lid in sorted(x for x in lids if a.euro_model.valid(x,'l')):
        for y in (year,year-1):
            try:
                d=await a.pitch.get('/leagues/'+lid+'/matches',{'season':f'{y}/{y+1}','status':'played'},ttl=1800 if y==year else 86400)
                for r in a.pitch.rows(d,'matches'):
                    m=a.pitch_schedule_match(r)
                    if m and m['status']=='FINISHED' and a.regulation_score(m) is not None: rows[m['id']]=m
            except Exception: failures.append(lid)
    return list(rows.values()),failures

async def context(a,day,start,end,view):
    selected=picks(a,day)
    if not selected:return []
    fs=await fixtures(a,day,start,end); hist,failures=await history(a,day,fs); result=[]
    now=datetime.now(timezone.utc)
    for mid,p in selected.items():
        item={**p,'source':'PitchAPI'};result.append(item);m=fs.get(mid)
        if not m: item['error']='Meciul salvat nu are identificatori PitchAPI disponibili.';continue
        h,k=a.team_id(m,'home'),a.team_id(m,'away'); cutoff=min(now,a.utc(m['utcDate']))
        rows=a.context_history(hist,cutoff)
        if view=='stats': item['live']=a.context_live(m,now)
        if not h or not k: item['error']='Identificatori echipe indisponibili.';continue
        item['scope']='Rezultate din cupele europene disponibile prin PitchAPI, înainte de start; scoruri furnizor. '+('Istoric parțial.' if failures else '')
        if view=='h2h':
            direct=[r for r in rows if {a.team_id(r,'home'),a.team_id(r,'away')}=={h,k}][:5]
            item['h2h']=[a.context_result(r,h) for r in direct];item['h2h_summary']=a.context_summary(item['h2h'])
        else:
            limit=5 if view=='form' else 10
            item['teams']=[a.context_team(rows,h,p['home_team'],limit),a.context_team(rows,k,p['away_team'],limit)]
        if not rows:item['error']='Istoricul PitchAPI este indisponibil momentan.'
    return result

async def standings(a,day,start,end):
    selected=picks(a,day)
    if not selected:return []
    fs=await fixtures(a,day,start,end); groups={}
    for mid,p in selected.items():
        m=fs.get(mid,{})
        code=(m.get('competition') or {}).get('code') or a.european_cup_code({'name':p['competition']})
        g=groups.setdefault(code,{'name':p['competition'],'code':code,'matches':[],'tables':[],'missing_teams':[],'target_teams':[]})
        g['matches'].append(p);g['target_teams'].extend([p['home_team'],p['away_team']])
    year=day.year if day.month>=7 else day.year-1
    for code,g in groups.items():
        league=next((k for k,v in a.AF_FD_CODES.items() if v==code),None)
        try:
            if not league or not a.AF_TOKEN:raise ValueError('API-Football neactivat')
            raw=await a.af_get('/standings',{'league':league,'season':year},ttl=900)
            targets={a.canonical_team(n) for n in g['target_teams']};found=set()
            for block in raw:
                for table in (block.get('league') or {}).get('standings',[]):
                    rows=[]
                    for entry in table:
                        team=(entry.get('team') or {}).get('name');tot=entry.get('all') or {};goals=tot.get('goals') or {}
                        highlighted=a.canonical_team(team) in targets
                        if highlighted:found.add(a.canonical_team(team))
                        rows.append({'team':team,'position':entry.get('rank'),'playedGames':tot.get('played'),'won':tot.get('win'),'draw':tot.get('draw'),'lost':tot.get('lose'),'goalsFor':goals.get('for'),'goalsAgainst':goals.get('against'),'goalDifference':entry.get('goalsDiff'),'points':entry.get('points'),'highlighted':highlighted})
                    if rows:g['tables'].append({'group':table[0].get('group'),'rows':rows})
            if not g['tables']:raise ValueError('clasament gol')
            g['missing_teams']=[n for n in g['target_teams'] if a.canonical_team(n) not in found]
        except Exception:
            g['error']='Clasamentul oficial nu este disponibil prin sursele active. Mai jos: bilanțul meciurilor disponibile din sezon, inclusiv calificări; nu este clasament oficial.'
            lids={fs[p['match_id']].get('pitch_league_id') for p in g['matches'] if p['match_id'] in fs}
            rows=[]
            for lid in sorted(x for x in lids if a.euro_model.valid(x,'l')):
                try:
                    d=await a.pitch.get('/leagues/'+lid+'/matches',{'season':f'{year}/{year+1}','status':'played'},ttl=1800)
                    hist=[m for r in a.pitch.rows(d,'matches') if (m:=a.pitch_schedule_match(r))]
                    hist=a.context_history(hist,datetime.now(timezone.utc))
                    for p in g['matches']:
                        m=fs.get(p['match_id'],{})
                        if m.get('pitch_league_id')!=lid:continue
                        for side,name in [('home',p['home_team']),('away',p['away_team'])]:
                            tid=a.team_id(m,side)
                            if not tid or any(r['team']==name for r in rows):continue
                            games=[a.context_result(r,tid) for r in hist if tid in (a.team_id(r,'home'),a.team_id(r,'away'))]
                            if not games:continue
                            v=a.context_summary(games)
                            rows.append({'team':name,'position':None,'playedGames':v['n'],'won':v['won'],'draw':v['draw'],'lost':v['lost'],'goalsFor':v['gf'],'goalsAgainst':v['ga'],'goalDifference':v['gf']-v['ga'],'points':None,'highlighted':True})
                except Exception:pass
            if rows:g['tables']=[{'group':'Bilanț sezon · fără poziție oficială','rows':sorted(rows,key=lambda r:r['team'])}]
    return list(groups.values())
