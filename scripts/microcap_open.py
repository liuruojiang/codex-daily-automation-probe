"""Prospective member continuity. The frozen 11 December package is never rewritten."""
from datetime import date,datetime,time,timedelta,timezone
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D,ROUND_HALF_UP,DecimalException
import base64,binascii,json,hashlib,re,csv,io,os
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
FIRST_SIGNAL = date(2026, 12, 17)


def signal_week(day):
    # Each Thursday starts a new trading week. Retain the old phase for replay.
    anchor = FIRST_SIGNAL if day >= FIRST_SIGNAL else date(2016, 1, 7)
    return ((day - anchor).days // 7) % 2 == 0


def first_session_of_week(day, previous):
    return previous < day - timedelta(days=(day.weekday() - 3) % 7)


# 16 Dec close: only next_rebalance_date may change on the sealed Dec 10 basket.
PRE_PHASE_PERIOD = "273b744ffe136085117306498756b9fe01a2ae244ce1ceac9981e884f66ea137"
PHASE_PERIOD = "925a961697bbb1aacfc130cb7e5942e72cbb257587519b922eafb1ac38506a3c"


def is_calendar_migration(prior_day, day, before, after):
    return (prior_day == "2026-12-15" and day == "2026-12-16"
            and before == PRE_PHASE_PERIOD and after == PHASE_PERIOD)


def due(d,cal):
    i=cal.index(d)
    return i > 0 and signal_week(d) and first_session_of_week(d, cal[i-1])
def verify(cp,payload):
    p=json.loads(payload["period"])
    check(cp["strategy_sha"]==PIN and cp["handoff_mode"]==MODE and cp["period_status"]=="current" and
          cp["as_of_date"]>="2026-12-14" and valid_hash(cp["previous_checkpoint_sha256"]) and
          p["bootstrap_sha256"]==BASE and p["protocol"]==MODE,"open checkpoint origin")
    check(sha(payload['history'][:157540])=='3eb71a23e0f5e9501a8c94399c24228b3190afe0518873251f84b47cc14ceb0c' and
          sha(payload['turnover'][:43829])=='0ee077c1743e8c46ec28bcff3dd0b426e2ac75670ed7a9a2e764ca30f4b78e5e','frozen prefix changed')
    check(fp(syms(p['effective_members']))==p['members_digest'] and p['effective_from']<=cp['as_of_date'] and
          (not p.get("next_rebalance_date") or cp["as_of_date"]<=p["next_rebalance_date"]),"period window")
    if p.get("transition"):
        t=p["transition"]
        check(t["day"]==p["effective_from"] and t["origin"]==p["anchor_day"] and
              valid_hash(t['previous_period']) and t["after"]==p['members_digest'] and
              t["state"] in ("CARRY","NO_RECEIPT","READY"),"period transition")
        if t["state"]!="READY":check(t['before']==t['after'] and not t["cost"],"false carry")
        else:check(valid_hash(t["decision"]) and t['source_run']>0,"decision proof")
    else:check(p["anchor_day"]=="2026-12-10" and p['members_digest']=='26005cbb220fcf816049f6237be71cac837f0b8324d18ce6683cca547f2403be','bootstrap membership')
def packet(raw,day,anchor,prior):
    if raw in ('ABSENT', 'UNAVAILABLE', '', None):
        return None
    a=json.loads(raw) if isinstance(raw, str) else raw
    v=a['decision']
    check(fp(v)==a['digest'] and v['schema']==MODE and v['production'] is True and
          v["prior"]==prior and v["parent"]==fp(prior) and v["day"]==anchor and v["next_session"]==day and
          valid_hash(a['archive']) and a['artifact']>0 and a["run"]>0,"opening identity")
    seen=datetime.fromisoformat(v["observed"])
    admitted=datetime.fromisoformat(a['as_of'])
    earliest=datetime.fromisoformat(day+'T09:10:00+08:00')
    gate=datetime.fromisoformat(day+'T09:25:00+08:00')
    check(a['opening_session']==day and earliest<=admitted<gate,'opening packet needs dated pre-open receipt')
    cutoff=datetime.fromisoformat(anchor+'T23:00:00+08:00')
    multi_source = anchor >= '2026-12-31'
    if multi_source:
        check(v.get('ranking_rule') == 'independent_two_of_three_cap_v2', 'opening ranking rule')
    start = cutoff - timedelta(hours=7, minutes=0 if multi_source else 50)
    carry_at = cutoff + timedelta(minutes=5 if multi_source else 0)
    check((v['state']=='CARRY' and not v['target'] and carry_at<=seen<=admitted) or
          (v['state']=='READY' and start<=seen<=cutoff and valid_hash(v['source'])
           and syms([{'symbol':k} for k in v['target']])),"opening decision time")
    return a

def quote_rows(codes, out, prefix):
    rows={}
    for i in range(0,len(codes),100):
        batch=codes[i:i+100]
        url='https://qt.gtimg.cn/q='+','.join(('sh' if k[0]=='6' else 'sz')+k for k in batch)
        with urlopen(Request(url,headers={'User-Agent':'Mozilla/5.0'}),timeout=15) as f:raw=f.read()
        (out/(prefix+'-'+str(i)+'.txt')).write_bytes(raw)
        for s in raw.decode('gb18030').splitlines():
            a=s.split('~')
            if len(a)<=48 or a[2] not in batch or a[0][4:10]!=a[2]:
                continue
            check(a[2] not in rows,'duplicate quote symbol')
            rows[a[2]]=a
    return rows


def quote_time(fields):
    return datetime.strptime(fields[30], '%Y%m%d%H%M%S').replace(tzinfo=BJ)


def risk_snapshot(codes, day, out, now):
    """Check current labels independently of the valuation evidence."""
    try:
        rows=quote_rows(sorted(codes),out,'member-risk')
    except (OSError,ValueError) as exc:
        return dict(day=day,status='unresolved',restricted=[],unresolved=sorted(codes),reason=str(exc))
    restricted,unresolved=[],[]
    for k in sorted(codes):
        try:
            row=rows[k]
            stamp=quote_time(row)
            if stamp.date().isoformat()!=day or stamp>now or not row[1].strip():
                unresolved.append(k)
            elif RISK.search(row[1]):
                restricted.append(k)
        except (KeyError,ValueError):
            unresolved.append(k)
    status='restricted' if restricted else 'unresolved' if unresolved else 'verified'
    return dict(day=day,status=status,restricted=restricted,unresolved=unresolved)


def market(codes, day, mode, out, *, member_quotes=None):
    data={}
    if mode=='intraday':
        from microcap_top100_mom16_biweekly_live_v2_0 import realtime_core
        core=realtime_core.base_mod
        # The scheduled slot constrains requests, not the last trade of each stock.
        start=datetime.fromisoformat(day+('T14:45:00+08:00' if day >= '2026-12-22' else 'T14:15:00+08:00'))
        cutoff=datetime.fromisoformat(day+'T15:00:00+08:00')
        check(member_quotes and member_quotes.get('market_date')==day,'missing or wrong-day basket for bought marks')
        collected=datetime.fromisoformat(member_quotes['collected_at'])
        check(collected.tzinfo is not None and start<=collected<cutoff,'basket collection outside intraday slot')
        old_times=[core.parse_realtime_source_timestamp(r.get('quote_time')) for r in member_quotes['rows']]
        check(old_times and all(x is not None and x.date().isoformat()==day and x<=collected for x in old_times),
              'cannot align bought marks to member quote times')
        oldest,newest=min(old_times),max(old_times)
        requested=datetime.now(BJ)
        check(collected<=requested<cutoff,'bought quote request outside intraday slot')
    rows=quote_rows(codes,out,'open')
    received=datetime.now(BJ)
    if mode=='intraday':
        check(requested<=received<cutoff,'bought quote response outside intraday slot')
    for k in codes:
        a=rows.get(k)
        check(a is not None,f'missing opening quote: {k}')
        if mode=='intraday':
            venue='sh' if k.startswith('6') else 'sz'
            check(a[0].startswith(f'v_{venue}{k}="') and a[2]==k and a[1].strip(),f'bought quote identity: {k}')
            check(re.fullmatch('[0-9]{14}',a[30]),f'bought quote timestamp: {k}')
        stamp=quote_time(a)
        if mode=='intraday':
            check(stamp.date().isoformat()==day,f'wrong-day bought quote: {k}')
            check(stamp<=received,f'future bought quote: {k}')
            # Same native age rule as the held basket, evaluated at receipt.
            check(core.realtime_quote_clock_is_valid(stamp,received,day,received),f'stale bought quote: {k}')
            oldest,newest=min(oldest,stamp),max(newest,stamp)
            check(newest-oldest<=timedelta(minutes=5),
                  f'bought and held quote times differ by more than five minutes: {k}')
        else:
            check(stamp.date().isoformat()==day and stamp<=received and stamp.time()>=time(15) and a[1].strip(),
                  f'opening clock or identity: {k}')
        if mode=='intraday':
            check(re.fullmatch(r'[0-9]+(?:[.][0-9]+)?',a[6]),f'invalid bought quote volume: {k}')
        ref,op,price=map(D,(a[4],a[5],a[3]))
        check(min(ref,op,price,D(a[6]))>0,f'unverified suspension or missing open: {k}')
        lo,hi=D(a[48]),D(a[47])
        check(0<lo<ref<hi and lo<=op<=hi and lo<=price<=hi,f'price limit or reference conflict: {k}')
        if not RISK.search(a[1]):
            rate=D('.2') if k.startswith(('30','688')) else D('.1')
            expected=[(ref*(1+x)).quantize(D('.01'),rounding=ROUND_HALF_UP) for x in (-rate,rate)]
            check([lo,hi]==expected,f'price limit or reference conflict: {k}')
        data[k]=(a[1],ref,op,price,lo,hi)
    check(set(data)==set(codes),'incomplete open')
    return data

def sealed_opening(archive, expected, day):
    """Decode the single market-open observation sealed by the clock."""
    from authenticate_microcap_opening import opening_quote_evidence
    observed=opening_quote_evidence(archive,day,max_rows=len(expected))
    start=datetime.fromisoformat(day+'T09:30:00+08:00')
    rows=archive['rows']
    seen=set()
    available={}
    blocked=dict.fromkeys(expected,'opening quote missing from frozen observation')
    for row in rows:
        k,name,ref,px,vol,stamp,upper,lower=row
        check(k in expected and k not in seen,'opening raw symbol conflict')
        seen.add(k)
        try:
            if name.startswith('gb18030:'):
                name=base64.b64decode(name.removeprefix('gb18030:'),validate=True).decode('gb18030')
            stamp=datetime.strptime(stamp,'%Y%m%d%H%M%S').replace(tzinfo=BJ)
            if not start<=stamp<=observed:
                blocked[k]='opening quote time not verified'
                continue
            if not re.fullmatch(r'[0-9]+(?:[.][0-9]+)?',vol):
                blocked[k]='malformed opening volume'
                continue
            ref,px,vol,lo,hi=map(D,(ref,px,vol,lower,upper))
            if not name.strip() or not (0<lo<ref<hi and lo<=px<=hi and vol>0):
                blocked[k]='no verified executable open'
                continue
            if not RISK.search(name):
                rate=D('.2') if k.startswith(('30','688')) else D('.1')
                expected_limits=[(ref*(1+x)).quantize(D('.01'),rounding=ROUND_HALF_UP) for x in (-rate,rate)]
                if [lo,hi]!=expected_limits:
                    blocked[k]='opening reference or price-limit mismatch'
                    continue
        except (ValueError,DecimalException,binascii.Error):
            blocked[k]='malformed opening evidence'
            continue
        available[k]=(name,ref,px,lo,hi)
        blocked.pop(k,None)
    return available,blocked


def executable_sides(prior,target,available):
    exits=[k for k in prior if k not in target and k in available and available[k][2]>available[k][3]]
    entries=[k for k in target if k not in prior and k in available and
             available[k][2]<available[k][4] and not RISK.search(available[k][0])]
    count=min(len(exits),len(entries))
    return exits[:count],entries[:count]


def confirmed_marks(codes,available,day,out):
    """Recheck the same dated raw open and close via the approved native bar reader."""
    if not codes:
        return {}
    from scripts.stock_daily_alternative import query,verify
    def one(k):
        name,ref,opened,lo,hi=available[k]
        bars=query(k,day,day,[day],float(ref))
        verify(bars)
        response=json.loads(bars['native_evidence']['prices']['body'])
        vendor=('sh' if k.startswith('6') else 'sz')+k
        raw=[row for row in response['data'][vendor]['day'] if row[0]==day]
        check(len(raw)==1 and D(raw[0][1])==opened and D(raw[0][5])>0,
              f'confirmed daily open differs from frozen quote: {k}')
        close=D(str(bars['rows'][0][2]))
        check(lo<=close<=hi,f'confirmed bought close outside dated limits: {k}')
        (out/f'bought-close-{k}.json').write_bytes(encode(bars))
        return k,(name,ref,opened,close,lo,hi)
    with ThreadPoolExecutor(max_workers=min(8,len(codes))) as pool:
        return dict(pool.map(one,codes))


def settled_rotation(prior,target,quotes,available,day,mode,out,*,entry_marks=None):
    """Pair executable sides, preserve retained holdings, and mark purchases."""
    rows={r['symbol']:r for r in quotes['rows']}
    sells,buys=executable_sides(prior,target,available)
    marks=entry_marks if entry_marks is not None else (market(sorted(buys),day,mode,out,member_quotes=quotes) if buys else {})
    check(set(marks)==set(buys),'marking coverage differs from frozen fills')
    for k in buys:
        name,ref,opened,_,lo,hi=marks[k]
        check(not RISK.search(name) and (ref,opened,lo,hi)==available[k][1:],
              f'frozen open and marking quote differ: {k}')
    kept=set(prior)-set(sells)
    after=[k for k in target if k in kept or k in buys]+[k for k in prior if k in kept and k not in target]
    growth=D(0)
    proceeds=D(0)
    for k in prior:
        r=rows[k]
        adjusted=D(str(r['close_adj']))/D(str(r['previous_close_adj']))
        if k in kept:
            growth+=adjusted
        else:
            ref=D(str(r['raw_close']))/adjusted
            check(abs(ref-available[k][1])<=D('.0051'),f'adjusted reference mismatch: {k}')
            proceeds+=available[k][2]/ref
    if buys:
        growth+=proceeds*sum(marks[k][3]/available[k][2] for k in buys)/len(buys)
    mark={k:float(rows[k]['raw_close']) if k in rows else float(marks[k][3]) for k in after}
    return after,sells,buys,float(growth/100),mark

# One approved model accounting correction. Never used as a pre-open receipt.
MODEL_1218_SHA = "66de624a60d524bd4d29395132f72aeaaef3ffcfb334f7a53cb105585b28fcf3"


def correction_1218(cp, checkpoint_hash, prior, receipt):
    import gzip
    check(receipt == "UNAVAILABLE" and os.environ.get("MODEL_20261218_AUTH") == "success",
          "18 Dec model correction requires authenticated original UNAVAILABLE")
    blob = os.environ.get("MODEL_20261218", "")
    check(0 < len(blob) < 48000, "18 Dec model correction missing")
    raw = gzip.decompress(base64.b64decode(blob, validate=True))
    check(sha(raw) == MODEL_1218_SHA, "18 Dec model record changed")
    record = json.loads(raw)
    decision = record["decision"]
    check(record["schema"] == "model_correction_20261218_v1"
          and record["original_state"] == receipt
          and checkpoint_hash == record["checkpoint_sha256"]
          and cp["period"]["sha256"] == record["previous_period"]
          and cp["as_of_date"] == decision["day"] == "2026-12-17"
          and record["opening_session"] == decision["next_session"] == "2026-12-18"
          and decision["prior"] == prior and decision["parent"] == fp(prior)
          and decision["state"] == "READY" and decision["production"] is True
          and fp(decision) == record["digest"], "18 Dec model origin mismatch")
    return record


def process(cp, p, prior, day, cal, quotes, old_level, level, mode, out, turn, *,
            opening_packet=None, historical=False, checkpoint_hash=None):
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
    validate_next_session(cp, d, cal)
    if day == "2026-12-16":
        migrated = dict(p, next_rebalance_date=FIRST_SIGNAL.isoformat())
        check(fp(p) == cp["period"]["sha256"] and
              is_calendar_migration(str(last), day, fp(p), fp(migrated)),
              "unexpected calendar migration source")
        p = migrated
    transition=None;marks=None
    if due(last,cal):
        check(not p.get('next_rebalance_date') or p['next_rebalance_date']==str(last),"wrong boundary")
        archived_packet_sha256 = None
        if isinstance(opening_packet, dict) and opening_packet.get("schema") == "microcap_original_opening_archive_v2":
            check(historical, "Archived opening envelope is historical only")
            from authenticate_microcap_opening import archived_opening
            envelope = opening_packet
            opening_packet = archived_opening(envelope, str(last), day, os.getenv("OPENING_ARCHIVE_HMAC_V1",""))
            archived_packet_sha256 = envelope["packet_sha256"]
        a = packet(opening_packet, day, str(last), prior)
        negative_receipt = opening_packet in ('ABSENT', 'UNAVAILABLE') if isinstance(opening_packet, str) else False
        # Historical callers may pass an explicit per-R negative result from the
        # authenticated by-session map. A missing key remains unproved.
        if historical and a is None and not (negative_receipt and
                (opening_packet == 'ABSENT' or last >= FIRST_SIGNAL)):
            raise ValueError('Historical opening needs the frozen receipt')
        corrected = day == "2026-12-18" and checkpoint_hash is not None and (
            checkpoint_hash == "dde3f5c245688bc4f78e6037e4510d629f1c99f5e1bf7e68d67b6de9bfc94b4c"
            or bool(os.environ.get("MODEL_20261218_AUTH")))
        if corrected:
            a = correction_1218(cp, checkpoint_hash, prior, opening_packet)
        state = a['decision']['state'] if a else 'NO_RECEIPT'
        if not a and opening_packet == 'ABSENT' and last < FIRST_SIGNAL:
            state = 'CARRY'
        members=p["effective_members"]
        target=prior;sells=[];buys=[]
        issues={}
        retain_reason=None
        if state=='READY':
            target=a['decision']['target']
            evidence=a.get('opening_quotes')
            available,issues=sealed_opening(evidence,set(prior)|set(target),day)
            activity=(set(prior)-set(target))|(set(target)-set(prior))
            issues={code:reason for code,reason in issues.items() if code in activity}
            old_names={row['symbol']:row['name'] for row in members}

            def roster(codes):
                return [dict(rank=i+1,symbol=k,name=available[k][0] if k in available else old_names.get(k,k),
                             target_weight=.01) for i,k in enumerate(codes)]

            # A target ranking must never change the next exit priority without a fill.
            _,entries=executable_sides(prior,target,available)
            if not entries:
                retain_reason = "NO_EXECUTABLE_PAIRS" if evidence["rows"] else "NO_OPEN_EVIDENCE"
            else:
                marks_input=confirmed_marks(entries,available,day,out) if mode=='close_confirmed' else None
                after,sells,buys,factor,marks=settled_rotation(prior,target,quotes,available,day,mode,out,
                                                            entry_marks=marks_input)
                level=old_level*factor
                members=roster(after)
                n=len(sells)
                s=io.StringIO();csv.writer(s,lineterminator='\n').writerow([str(last),'open',day,day,day,day,n,n,len(set(target)-set(after)),len(set(after)-set(target)),n/100,n/100,n/100,n*.00006,100])
                turn+=s.getvalue().encode()
        transition=dict(day=day,origin=str(last),state=state,previous_period=cp['period']['sha256'],
                        before=fp(prior),after=fp(syms(members)),decision=a['digest'] if a else None,
                        source_run=a['run'] if a else None,cost=.00003*(len(sells)+len(buys)),bought=buys,sold=sells,
                        preopen_receipt=a['artifact'] if a else opening_packet,
                        opening_data_sha256=fp(a['opening_quotes']) if a and a.get('opening_quotes') else None,
                        opening_evidence_issues=issues,
                        blocked_entries=sorted(set(target)-set(syms(members))),
                        retained_exits=sorted(set(syms(members))-set(target)))
        if corrected:
            check(not issues and not retain_reason and len(sells) == len(buys) == 9
                  and syms(members) == target, "18 Dec model correction fill mismatch")
            transition.update(preopen_receipt=opening_packet, model_correction=dict(
                schema=a["schema"], sha256=MODEL_1218_SHA, original=a["original_state"],
                original_as_of=a["original_as_of"], instance_sha256=a["original_sha256"],
                selection_artifact=a["artifact"], selection_archive=a["archive"],
                observed_at=a["opening_quotes"]["observed_at"], execution="model_only"))
        if retain_reason:
            transition["opening_action_reason"] = retain_reason
        future=next((str(x) for x in cal if x>=d and due(x,cal)),None)
        p=dict(schema="member_period_v1",protocol=MODE,bootstrap_sha256=BASE,package_id=fp(transition),
               anchor_day=str(last),member_as_of=str(last) if sells else p['member_as_of'],effective_from=day,
               next_rebalance_date=future,effective_members=members,target_members=roster(target) if state=='READY' else members,
               members_digest=transition['after'],transition=transition,rebalance_events=[],
               source_files={"previous_period":cp['period']['sha256']},source_manifest_sha256=fp(transition))
        # Archive transport evidence belongs in the audit, not in the period hash.
        if archived_packet_sha256 is not None and not corrected:
            archive_field = "archived_signed_outcome_sha256" if a else "archived_signed_negative_sha256"
            transition = {**transition, archive_field: archived_packet_sha256}
        detail = dict(packet=a, transition=transition)
        if corrected:
            detail.update(packet=None, original_signed_state=opening_packet,
                          archived_signed_negative_sha256=archived_packet_sha256)
        (out/'opening.json').write_bytes(encode(detail))
    if due(d,cal):check(p.get("next_rebalance_date") in (None,day),"calendar mismatch")
    return level,p,turn,marks,transition


def validate_next_session(checkpoint, target, calendar):
    index = calendar.index(target)
    declared = checkpoint.get('next_trade_date')
    check(index > 0 and calendar[index - 1].isoformat() == checkpoint['as_of_date'] and
          (declared is None or declared == target.isoformat()), 'execution session')


