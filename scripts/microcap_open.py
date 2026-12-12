"""Prospective member continuity. The frozen 11 December package is never rewritten."""
from datetime import date,datetime,time,timedelta,timezone
from decimal import Decimal as D,ROUND_HALF_UP
import json,hashlib,os,re,csv,io
from urllib.request import Request,urlopen
from pathlib import Path

BASE='32b325cae6d752eeb1019a3f4fe384c8f95ca8be4400a819309317b87e426579'
LEGACY='5264e467ff211d1d09e177bf57a79d67ac5ea5d9'
PIN='e1e014b9af50eadaa9b52d6f881e3e0855ac4846'
MODE='free_biweekly_open_v1'
BJ=timezone(timedelta(hours=8))
RISK=re.compile(r'^\s*(?:[SG]\s*)?\*?\s*(?:ST|PT)(?![A-Z])|退$|退市|摘牌',re.I)
def sha(b):return hashlib.sha256(b).hexdigest()
def encode(v):return (json.dumps(v,ensure_ascii=False,allow_nan=False,sort_keys=True)+"\n").encode()
def fp(v):return sha(encode(v))
def check(ok,reason):
    if not ok:raise ValueError(reason)
def valid_hash(s):return re.fullmatch('[0-9a-f]{64}',str(s))
def syms(rows):
    codes=[x["symbol"] for x in rows]
    check(len(set(codes))==len(codes)==100 and all(re.fullmatch(r'(?:00[0-3]|30[01]|60[0135]|688)\d{3}',k) for k in codes),'member identity')
    return codes
def due(d,cal):
    i=cal.index(d)
    week=lambda x:(x-date(2016,1,7)).days//7
    return week(d)%2==0 and week(cal[i-1])!=week(d)
def verify(cp,payload):
    p=json.loads(payload["period"])
    check(cp["strategy_sha"]==PIN and cp["handoff_mode"]==MODE and cp["period_status"]=="current" and
          cp["as_of_date"]>="2026-12-14" and valid_hash(cp["previous_checkpoint_sha256"]) and
          p["bootstrap_sha256"]==BASE and p["protocol"]==MODE,"open checkpoint origin")
    check(sha(payload['history'][:157540])=='3eb71a23e0f5e9501a8c94399c24228b3190afe0518873251f84b47cc14ceb0c' and
          sha(payload['turnover'][:43829])=='0ee077c1743e8c46ec28bcff3dd0b426e2ac75670ed7a9a2e764ca30f4b78e5e','frozen prefix changed')
    check(fp(syms(p['effective_members']))==p['members_digest'] and p['effective_from']<=cp['as_of_date'] and
          (not p.get("next_rebalance_date") or cp["as_of_date"]<=p["next_rebalance_date"]),"period window")
    check(all(not RISK.search(r["name"]) for r in p["effective_members"]),"risk review")
    if p.get("transition"):
        t=p["transition"]
        check(t["day"]==p["effective_from"] and t["origin"]==p["anchor_day"] and
              valid_hash(t['previous_period']) and t["after"]==p['members_digest'] and
              t["state"] in ("CARRY","NO_RECEIPT","READY"),"period transition")
        if t["state"]!="READY":check(t['before']==t['after'] and not t["cost"],"false carry")
        else:check(valid_hash(t["decision"]) and t['source_run']>0,"decision proof")
    else:check(p["anchor_day"]=="2026-12-10" and p['members_digest']=='26005cbb220fcf816049f6237be71cac837f0b8324d18ce6683cca547f2403be','bootstrap membership')
def packet(raw,day,anchor,prior):
    if not raw or raw=='UNAVAILABLE':return None
    a=json.loads(raw);v=a["decision"]
    check(fp(v)==a['digest'] and v['schema']==MODE and v['production'] is True and
          v["prior"]==prior and v["parent"]==fp(prior) and v["day"]==anchor and v["next_session"]==day and
          valid_hash(a['archive']) and a['artifact']>0 and a["run"]>0,"opening identity")
    seen=datetime.fromisoformat(v["observed"])
    cutoff=datetime.fromisoformat(anchor+'T23:00:00+08:00')
    check((v['state']=='CARRY' and not v['target'] and seen>=cutoff) or
          (v['state']=='READY' and cutoff-timedelta(hours=7,minutes=50)<=seen<=cutoff and valid_hash(v['source'])
           and syms([{'symbol':k} for k in v['target']])),"opening decision time")
    return a

def market(codes,day,mode,out):
    data={}
    for i in range(0,len(codes),100):
        batch=codes[i:i+100]
        url='https://qt.gtimg.cn/q='+','.join(('sh' if k[0]=='6' else 'sz')+k for k in batch)
        with urlopen(Request(url,headers={'User-Agent':'Mozilla/5.0'}),timeout=15) as f:raw=f.read()
        (out/('open-'+str(i)+'.txt')).write_bytes(raw)
        for s in raw.decode('gb18030').splitlines():
            a=s.split('~');k=a[2]
            stamp=datetime.strptime(a[30],'%Y%m%d%H%M%S').replace(tzinfo=BJ)
            check(stamp.date().isoformat()==day and stamp<=datetime.now(BJ) and
                  stamp.time()>=(time(14,15) if mode=='intraday' else time(15)) and k in batch
                  and k not in data and a[0][4:10]==k and a[1].strip() and not RISK.search(a[1]),"opening clock, status or identity")
            ref,op,price=map(D,(a[4],a[5],a[3]))
            check(min(ref,op,price,D(a[6]))>0,"suspended or missing open")
            rate=D('.2') if k.startswith(('30','688')) else D('.1')
            lo,hi=[(ref*(1+x)).quantize(D('.01'),rounding=ROUND_HALF_UP) for x in (-rate,rate)]
            check(lo<=op<=hi and lo<=price<=hi and D(a[47])==hi and D(a[48])==lo,"price limit or reference conflict")
            data[k]=(a[1],ref,op,price,lo,hi)
    check(set(data)==set(codes),'incomplete open')
    return data

def execute(prior,target,quotes,prices):
    rows={r["symbol"]:r for r in quotes['rows']}
    exits=[k for k in prior if k not in target]
    entries=[k for k in target if k not in prior]
    sells=[k for k in exits if prices[k][2]>prices[k][4]]
    buys=[k for k in entries if prices[k][2]<prices[k][5]][:len(sells)]
    check(len(buys)==len(sells),'unfilled cash slot, component only')
    kept=[k for k in prior if k not in sells]
    after=[k for k in target if k in kept or k in buys]+[k for k in exits if k not in sells]
    growth=D(0);proceeds=D(0)
    for k in prior:
        r=rows[k];ref=D(str(r['raw_close']))*D(str(r['previous_close_adj']))/D(str(r['close_adj']))
        check(abs(ref-prices[k][1])<=D('.0051'),'adjusted reference mismatch')
        if k in kept:growth+=D(str(r['close_adj']))/D(str(r['previous_close_adj']))
        else:proceeds+=prices[k][2]/ref
    if buys:growth+=proceeds*sum(prices[k][3]/prices[k][2] for k in buys)/len(buys)
    return after,sells,buys,float(growth/100),{k:float(rows[k]['raw_close'] if k in rows else prices[k][3]) for k in after}

def process(cp,p,prior,day,cal,quotes,old_level,level,mode,out,turn):
    d=date.fromisoformat(day);last=date.fromisoformat(cp['as_of_date'])
    active=cp.get('handoff_mode')==MODE
    if not active:
        check(cp['period']['sha256']==BASE and cp["strategy_sha"]==LEGACY and cp["as_of_date"]=="2026-12-11" and day=="2026-12-14","unreviewed bootstrap")
        p={k:v for k,v in p.items() if k!='native_recovery_v1'}
        # The frozen package stores historical aliases. Same-code labels only, verified on 2026-12-11.
        labels={"000929":"兰州黄河","002529":"海源复材","300899":"上海凯鑫","300268":"佳沃食品"}
        for field in ("effective_members","target_members"):
            p[field]=[dict(row,name=labels.get(row["symbol"],row["name"])) for row in p[field]]
        p.update(protocol=MODE,bootstrap_sha256=BASE,members_digest=fp(prior))
    check(cp['next_trade_date']==day and cal[cal.index(d)-1]==last,"execution session")
    transition=None;marks=None
    if due(last,cal):
        check(not p.get('next_rebalance_date') or p['next_rebalance_date']==str(last),"wrong boundary")
        a=packet(os.environ.get('OPENING_PACKET'),day,str(last),prior)
        state=a['decision']['state'] if a else 'NO_RECEIPT'
        members=p["effective_members"]
        target=prior;sells=[];buys=[]
        if state=='READY':
            target=a['decision']['target']
            prices=market(sorted(set(prior)|set(target)),day,mode,out)
            if mode=='close_confirmed':
                check(all(D(str(r["raw_close"]))==prices[r["symbol"]][3] for r in quotes["rows"]),"close price conflict")
            after,sells,buys,factor,marks=execute(prior,target,quotes,prices)
            level=old_level*factor
            def roster(codes):return [dict(rank=i+1,symbol=k,name=prices[k][0],target_weight=.01) for i,k in enumerate(codes)]
            members=roster(after)
            n=len(sells)
            s=io.StringIO();csv.writer(s,lineterminator='\n').writerow([str(last),'open',day,day,day,day,n,n,len(set(target)-set(after)),len(set(after)-set(target)),n/100,n/100,n/100,n*.00006,100])
            turn+=s.getvalue().encode()
        transition=dict(day=day,origin=str(last),state=state,previous_period=cp['period']['sha256'],
                        before=fp(prior),after=fp(syms(members)),decision=a['digest'] if a else None,
                        source_run=a['run'] if a else None,cost=.00003*(len(sells)+len(buys)),bought=buys,sold=sells)
        future=next((str(x) for x in cal if x>=d and due(x,cal)),None)
        p=dict(schema="member_period_v1",protocol=MODE,bootstrap_sha256=BASE,package_id=fp(transition),
               anchor_day=str(last),member_as_of=str(last) if state=='READY' else p['member_as_of'],effective_from=day,
               next_rebalance_date=future,effective_members=members,target_members=roster(target) if state=='READY' else members,
               members_digest=transition['after'],transition=transition,rebalance_events=[],
               source_files={"previous_period":cp['period']['sha256']},source_manifest_sha256=fp(transition))
        (out/'opening.json').write_bytes(encode(dict(packet=a,transition=transition)))
    if due(d,cal):check(p.get("next_rebalance_date") in (None,day),"calendar mismatch")
    return level,p,turn,marks,transition


