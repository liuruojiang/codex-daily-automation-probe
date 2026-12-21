"""Reader-facing weekly changes; monthly research inputs keep their own cadence."""

from datetime import datetime

from advisory import VARIANTS, build_advisory, number


def mapping(value):
    return value if isinstance(value, dict) else {}


def observation_date(value):
    try:
        return datetime.fromisoformat(value).date()
    except (TypeError, ValueError):
        return None


def fresh_observation(report, observation):
    generated = observation_date(report.get("generated_at_utc"))
    observed = observation_date(observation.get("as_of"))
    return bool(generated and observed and 0 <= (generated - observed).days <= 7)


def valid_market(report, market):
    return (fresh_observation(report, market)
            and number(market.get("price")) and market["price"] > 0
            and all(number(market.get("momentum_" + suffix)) and market["momentum_" + suffix] > -1
                    for suffix in ("1m", "3m", "12m")))


def valid_vix(report, market, vix):
    value, delta, rank = (vix.get(key) for key in ("value", "weekly_change", "one_year_percentile"))
    return (fresh_observation(report, vix) and vix.get("as_of") == market.get("as_of")
            and number(value) and value > 0 and number(delta)
            and number(value - delta) and value - delta > 0
            and number(rank) and 0 <= rank <= 1)


def market_lines(report, previous=None):
    market = mapping(mapping(report.get("supplemental")).get("sp500_price_momentum"))
    prior = mapping(mapping((previous or {}).get("supplemental")).get("sp500_price_momentum"))
    lines = []
    current_valid = valid_market(report, market)
    prior_valid = valid_market(previous or {}, prior)
    price, delta = market.get("price"), market.get("weekly_change")
    if current_valid and number(delta) and number(price - delta) and price - delta > 0:
        lines.append(f"标普500截至{market.get('as_of')}：本周涨跌{delta / (price - delta):+.2%}"
                     "（相对约7日前可用收盘）；价格指数，不含股息。")
    else:
        lines.append("标普500本周涨跌数据不足、异常或过期，不能作为本周有效证据。")
    comparable = False
    try:
        gap = (observation_date(market["as_of"]) - observation_date(prior["as_of"])).days
        comparable = current_valid and prior_valid and 0 < gap <= 14
    except (KeyError, TypeError, ValueError):
        pass
    for suffix, label in (("1m", "1个月"), ("3m", "3个月"), ("6m", "6个月"), ("12m", "12个月")):
        value, old = market.get("momentum_" + suffix), prior.get("momentum_" + suffix)
        if current_valid and number(value) and value > -1:
            change = f"，较上期{(value - old) * 100:+.2f}个百分点" if comparable and number(old) and old > -1 else "，上期不可比或缺失"
            lines.append(f"{label}价格动量：{value:+.2%}{change}。")
    vol, old_vol = market.get("realized_vol_20d_annualized"), prior.get("realized_vol_20d_annualized")
    if current_valid and number(vol) and vol >= 0:
        change = f"，较上期{(vol - old_vol) * 100:+.2f}个百分点" if comparable and number(old_vol) and old_vol >= 0 else "，上期不可比或缺失"
        lines.append(f"20日年化实现波动率：{vol:.2%}{change}。")
    else:
        lines.append("20日年化实现波动率缺失、异常或过期。")
    vix = mapping(mapping(report.get("supplemental")).get("vix"))
    if valid_vix(report, market, vix):
        change = f"，较约一周前{vix['weekly_change']:+.2f}点" if number(vix.get("weekly_change")) else "，周变化缺失"
        rank = vix.get("one_year_percentile")
        percentile = f"；一年分位{rank:.1%}" if number(rank) and 0 <= rank <= 1 else "；一年分位缺失或异常"
        lines.append(f"VIX截至{vix.get('as_of')}：{vix['value']:.2f}{change}{percentile}。")
    else:
        lines.append("VIX缺失、异常、过期或与价格观察日不一致，不作为本周有效波动证据。")
    lines.append("动量和实现波动的上期差额按两份报告各自收盘日比较；日期相同不冒充本周变化。")
    return lines


def monthly_update(item, old):
    """A source-month advance and a same-month revision are different events."""
    if not old or old.get("status") != "ok":
        return "更新状态：上期缺失或不可比，无法确认是否更新"
    month, prior_month = item.get("as_of"), old.get("as_of")
    if month != prior_month:
        return f"更新状态：参考月变化（{prior_month} → {month}）"
    fields = ("valuation_raw", "valuation_ma12", "valuation_percentile")
    if any(item.get(key) != old.get(key) for key in fields):
        return "更新状态：同月读数修订，未新增月份"
    return "更新状态：本期未更新（参考月及估值读数与上期一致）"


def brief_rows(report, previous=None):
    """One reading order for plain text and mobile email. Full evidence stays in JSON."""
    advice = report.get("advisory") or {}
    if "headline" not in advice:
        advice = build_advisory(report, previous)
    state = advice["current_core_state"]
    prior = (previous or {}).get("overall_state")
    comparison = ("与上期相同" if prior == state else f"上期为{prior}") if prior else "无可比上期"
    rows = [("本周结论", advice["headline"])]
    context = mapping(report.get("supplemental"))
    market = mapping(context.get("sp500_price_momentum"))
    vix = mapping(context.get("vix"))
    notes = []
    market_ok = valid_market(report, market)
    if market_ok:
        price, delta = market["price"], market.get("weekly_change")
        weekly = "近一周涨跌缺失"
        if number(delta) and number(price - delta) and price - delta > 0:
            weekly = f"近一周{delta / (price - delta):+.2%}"
        old = mapping(mapping((previous or {}).get("supplemental")).get("sp500_price_momentum"))
        one = f"{market['momentum_1m']:+.2%}"
        if valid_market(previous or {}, old):
            gap = (observation_date(market["as_of"]) - observation_date(old["as_of"])).days
            if 0 < gap <= 14:
                one += f"（上期{old['momentum_1m']:+.2%}）"
        rows.append(("标普500", f"截至{market['as_of']}，{weekly}。"
                     f"近1个月{one}，3个月{market['momentum_3m']:+.2%}，12个月{market['momentum_12m']:+.2%}。"))
    else:
        rows.append(("标普500", "价格或动量数据缺失、过期或异常。"))
    volatility = []
    if valid_vix(report, market, vix):
        volatility.append(f"VIX为{vix['value']:.2f}（周变动{vix['weekly_change']:+.2f}点，一年分位{vix['one_year_percentile']:.1%}）")
    else:
        notes.append("缺少同日有效VIX")
    vol = market.get("realized_vol_20d_annualized")
    if market_ok and number(vol) and vol >= 0:
        volatility.append(f"20日年化波动率{vol:.2%}")
    if volatility:
        rows.append(("波动", "，".join(volatility) + "。"))

    current = {k: report["core"][k] for k in VARIANTS if advice["validity"][k]["current"]}
    if all(k in current for k in VARIANTS[:2]):
        month = current[VARIANTS[0]]["as_of"]
        period = month + ("暂估" if month == report["generated_at_utc"][:7] else "")
        valuations = [current[k]["valuation_percentile"] for k in VARIANTS[:2]]
        spreads = [current[k]["term_spread_percentile"] for k in VARIANTS[:2]]
        cape = "CAPE偏高" if min(valuations) >= .9 else "CAPE偏低" if max(valuations) <= .1 else "CAPE"
        spread = "期限利差未到极端" if all(.1 < p < .9 for p in spreads) else "期限利差"

        def ranks(keys, field):
            return "、".join(f"{current[k][field]:.1%}" for k in keys)

        metrics = [f"{cape}（{ranks(VARIANTS[:2], 'valuation_percentile')}）",
                   f"{spread}（{ranks(VARIANTS[:2], 'term_spread_percentile')}）"]
        dividends = [k for k in VARIANTS[2:] if k in current]
        if len(dividends) == 2:
            metrics.append("股息率 " + ranks(dividends, "valuation_percentile"))
        elif dividends:
            item = current[dividends[0]]
            metrics.append(f"股息率仅{item.get('window_years', dividends[0].split('_')[-1][:-1])}年分位有效，为{item['valuation_percentile']:.1%}")
        else:
            notes.append("无同期股息率")
        if advice["conflict"]:
            notes.append("股息率与CAPE指向相反")
        rows.append(("月度环境", f"{state}（{comparison}）。{period}，按近10年、20年分位看，" + "，".join(metrics) + "。"))
    else:
        rows.append(("月度环境", "CAPE或期限利差数据不足，无法判断边界。"))
    rows.append(("下周观察", advice["watch"]))
    credit = mapping(context.get("baa_minus_10y"))
    if not fresh_observation(report, credit) or not number(credit.get("value")):
        notes.append("信用利差缺失")
    if any("H.15 fallback" in w for w in report.get("warnings", [])):
        notes.append("期限利差采用美联储H.15备用口径")
    if any(w.startswith("审计修订") for w in report.get("warnings", [])):
        notes.append("本期经修订重算")
    rows.append(("数据说明", "，".join(notes) + ("。" if notes else "") + "仅供研究，交易按原策略执行。"))
    return rows
