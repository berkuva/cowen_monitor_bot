"""Send the first eligible daily BTC digest after 09:00 Seoul time."""
import argparse
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
from statistics import mean, median, pstdev, quantiles
from urllib.request import Request, urlopen

from archive_store import write_json
import bottom_watch
from monitor import send_mail
from digest_evidence import cowen_context
from whale_metrics import exchange_note, network_note

KST = timezone(timedelta(hours=9))
BTC = "https://api.exchange.coinbase.com/products/BTC-USD"
HISTORY = "https://api.blockchain.info/charts/market-price?timespan=all&sampled=false&format=json"
LABELS = {"BUY": "매수", "HODL": "보유", "SELL": "매도"}


def fetch(url):
    with urlopen(Request(url, headers={"User-Agent": "CowenDailyDigest/1"}), timeout=15) as response:
        return json.load(response)


def signal(price, fast, slow):
    if price > fast > slow:
        return "BUY", "현재가는 20일 이동평균보다 높고, 20일 이동평균은 50일 이동평균보다 높습니다."
    if price < fast < slow:
        return "SELL", "현재가는 20일 이동평균보다 낮고, 20일 이동평균은 50일 이동평균보다 낮습니다."
    return "HODL", "현재가와 두 이동평균이 뚜렷한 상승·하락 추세를 보이지 않습니다."


def market():
    candles = fetch(BTC + "/candles?granularity=86400")
    quote = fetch(BTC + "/ticker")
    timestamp = re.sub(r"(\.\d{6})\d+", r"\1", quote["time"])
    trade = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    age = (datetime.now(timezone.utc) - trade).total_seconds()
    if not -30 <= age <= 600:
        raise ValueError("Coinbase trade is stale")
    today = int(trade.timestamp()) // 86400 * 86400
    by_time = {row[0]: float(row[4]) for row in candles}
    closes = [by_time[today - days * 86400] for days in range(1, 91)]
    price = float(quote["price"])
    if not all(math.isfinite(x) and x > 0 for x in [price, *closes]):
        raise ValueError("Invalid market data")
    fast, slow = mean(closes[:20]), mean(closes[:50])
    label, reason = signal(price, fast, slow)
    text = (f"코인베이스 BTC/USD 현물 가격은 {price:,.2f}달러입니다. 한국시간 {trade.astimezone(KST):%Y-%m-%d %H:%M:%S} 기준입니다.\n"
            f"직전 일봉 종가 대비 {price/closes[0]-1:+.2%}, "
            f"7거래일 전 종가 대비 {price/closes[6]-1:+.2%}입니다.\n\n"
            f"가격 추세 신호는 {LABELS[label]}입니다. {reason}\n"
            f"20일 이동평균은 {fast:,.0f}달러, 50일 이동평균은 {slow:,.0f}달러입니다. "
            "두 평균 모두 UTC 기준으로 마감한 일봉을 사용합니다. 횡보장에서는 신호가 자주 바뀔 수 있습니다.\n"
            f"시세 출처  {BTC}/ticker")
    day = trade.astimezone(timezone.utc).date()
    risk = features(closes)
    text += (f"\n최근 90일 최고 종가 대비 {price/max(closes)-1:+.1%}, "
             f"최근 30일 일간 로그수익률 표준편차는 {risk[2]:.1%}입니다.")
    return label, text, day, price, closes


def features(closes):
    """Newest first, through the last completed daily observation."""
    volatility = pstdev(math.log(closes[i]/closes[i+1]) for i in range(30))
    return (closes[0]/closes[7]-1, closes[0]/closes[30]-1, volatility, closes[0]/max(closes)-1)


def analogs(prices, today, target):
    # Rank only on characteristics available at the anchor. Outcomes are read after selection.
    days = sorted(d for d in prices if d < today)
    candidates = []
    for i in range(89, len(days)):
        anchor = days[i]
        if anchor + timedelta(days=30) >= today - timedelta(days=90):
            break
        if (anchor-days[i-89]).days != 89 or any(anchor+timedelta(days=h) not in prices for h in (7, 30)):
            continue
        past = features([prices[d] for d in reversed(days[i-89:i+1])])
        # Fixed scales for 7d return, 30d return, daily volatility and 90d drawdown.
        distance = math.sqrt(mean(((x-y)/scale)**2 for x,y,scale in zip(target,past,(.05,.12,.012,.12))))
        if distance <= 1:
            candidates.append((distance, anchor))
    selected = []
    for _, anchor in sorted(candidates):
        if all(abs((anchor-other).days) > 30 for other in selected):
            selected.append(anchor)
        if len(selected) == 10:
            break
    return selected


def outlook(today, closes, spot):
    history = fetch(HISTORY)
    prices = {datetime.fromtimestamp(row["x"], timezone.utc).date(): row["y"] for row in history["values"]
              if math.isfinite(row["y"]) and row["y"] > 0}
    if history.get("status") != "ok":
        raise ValueError("Invalid historical price response")
    anchors = analogs(prices, today, features(closes))
    if len(anchors) < 5:
        return {}, [], prices, f"충분히 비슷한 사례가 {len(anchors)}개뿐이어서 단기 추정을 유보합니다."
    lines = [f"7일·30일 수익률, 30일 변동성, 90일 고점 대비 낙폭이 비슷했던 과거 {len(anchors)}개 시점을 골랐습니다."]
    counts = {}
    for horizon in (7, 30):
        returns = [prices[a+timedelta(days=horizon)]/prices[a]-1 for a in anchors]
        mid = median(returns)
        low, _, high = quantiles(returns, n=4, method="inclusive")
        up = sum(r > 0 for r in returns)
        down = sum(r < 0 for r in returns)
        counts[horizon] = (up, down, len(returns))
        lines.append(f"{horizon}일 뒤 · 상승 {up}/{len(returns)}회, 중앙값 {mid:+.1%}. 현재가에 적용한 중앙값은 "
                     f"{spot*(1+mid):,.0f}달러, 가운데 절반의 범위는 {spot*(1+low):,.0f}~{spot*(1+high):,.0f}달러입니다.")
    lines.append("유사도순 비교 날짜  " + ", ".join(d.isoformat() for d in anchors))
    lines.append("과거 사례의 분포이며 예측 확률로 검증된 수치는 아닙니다. 출처  https://www.blockchain.com/explorer/charts/market-price")
    return counts, anchors, prices, "\n".join(lines)


def sentiment(today):
    rows = fetch("https://api.alternative.me/fng/?limit=8")["data"]
    values = {datetime.fromtimestamp(int(r["timestamp"]), timezone.utc).date(): int(r["value"]) for r in rows}
    last = max(values)
    if (today-last).days not in (0, 1) or not all(0 <= v <= 100 for v in values.values()):
        raise ValueError("Stale or invalid sentiment")
    value = values[last]
    old = values.get(last-timedelta(days=7))
    label = ("극단적 공포" if value <= 25 else "공포" if value < 45 else "중립" if value <= 55 else
             "탐욕" if value < 75 else "극단적 탐욕")
    text = f"Alternative.me 공포·탐욕 지수 {value}/100 · {label} ({last} UTC, 봇의 구간 기준)."
    if old is not None:
        text += f" 일주일 전 {old}점에서 {value-old:+d}점 변했습니다."
    return value, text + " 출처  https://alternative.me/crypto/fear-and-greed-index/"


WHALE_ADDRESSES = "https://algoros.ai/data/addresses-1k-btc.json"
# Manually checked against the caption at 346.494s; later explicit readings supersede it.
WHALE_BASELINE = ("2026-12-04T23:14:51+00:00", "0.602", "RXdyoj1V_mA", 346)
WHALE_READING = re.compile(
    r"\b(?:bitcoin |btc )?whale activity score(?: right now| today| currently)? "
    r"(?:is|sits|stands)(?: currently| now| right now| today)?(?: at)? (0\.\d{1,4})"
    r"(?![\d%])(?=[.!?,;](?:\s|$)|$)", re.I)


def cowen_whale_reading(root, as_of):
    published, value, video_id, seconds = WHALE_BASELINE
    catalog = json.loads((root / "catalog.json").read_text())
    known = {v["id"]: v for group in catalog["groups"].values() for v in group}
    for v in sorted(known.values(), key=lambda v: v.get("published") or "", reverse=True):
        when = v.get("published") or ""
        if when[:10] < published[:10]:
            break
        if (when <= published or v["id"] == video_id or when[:10] > as_of.isoformat()
                or not re.search(r"\b(?:bitcoin|btc|whale)\b", v.get("title") or "", re.I)):
            continue
        path = root / "records" / (v["id"] + ".json")
        if not path.is_file():
            continue
        record = json.loads(path.read_text())
        if record.get("speaker_filter", {}).get("label") != "ben_solo":
            continue
        captions = record["transcript"]
        segments = captions.get("segments") or []
        parts = [str(s["text"]).strip() for s in segments]
        text = " ".join(parts) if parts else captions.get("text", "")
        for match in WHALE_READING.finditer(text):
            # Discard retrospective, hypothetical and quoted readings in the same sentence.
            prefix = re.split(r"[.!?]", text[max(0,match.start()-180):match.start()])[-1]
            if re.search(r'\b(?:if|when|was|were|back in|last year|last week|yesterday|in 20\d\d|imagine|suppose)\b|["“]', prefix, re.I):
                continue
            at = None
            pos = 0
            for segment, part in zip(segments, parts):
                pos += len(part) + 1
                if pos > match.start():
                    start = segment.get("start")
                    if isinstance(start, (int, float)) and math.isfinite(start) and start >= 0:
                        at = int(start)
                    break
            return when, match[1], v["id"], at
    return WHALE_BASELINE


def whale_section(root, today):
    try:
        published, value, vid, at = cowen_whale_reading(root, today)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        published, value, vid, at = WHALE_BASELINE
    if len(published) > 10:
        observed = datetime.fromisoformat(published.replace("Z", "+00:00")).astimezone(KST)
        source_day = observed.strftime("%Y-%m-%d 한국시간")
    else:
        source_day = published + " UTC"
    link = f"https://www.youtube.com/watch?v={vid}"
    if at is not None:
        link += f"&t={at}s"
    score = (f"코웬의 고래 활동 종합 점수 {value} · {source_day} 공개 영상에서 확인한 값입니다. "
             f"새 수치가 확인될 때까지 발언 날짜를 함께 표시합니다.\n{link}")
    try:
        data = fetch(WHALE_ADDRESSES)
        if data["name"] != "addresses-1k-btc" or data.get("sample") is not False:
            raise ValueError("Unexpected address series")
        counts = {date.fromisoformat(day): count for day, _, count in data["points"]
                  if type(count) is int and count >= 0 and day < today.isoformat()}
        last = max(counts)
        count = counts[last]
        note = f"{last} UTC 마감 기준 1,000 BTC 이상 보유 주소 {count:,}개"
        if (today - last).days > 2:
            note += " (갱신 지연)"
        for days, label in ((1, "전일"), (7, "7일 전")):
            past = counts.get(last - timedelta(days=days))
            if past is not None:
                note += f" · {label} 대비 {count-past:+,}개"
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        note = "1,000 BTC 이상 보유 주소 수는 이번 발송에서 확인할 수 없습니다."
    try:
        concentration = exchange_note(today)
    except (OSError, KeyError, TypeError, ValueError):
        concentration = "거래소 고래 비율 계산 보류 · 날짜가 일치하는 입금 원자료를 확인할 수 없습니다."
    try:
        transfers = network_note(fetch, today)
    except (OSError, KeyError, TypeError, ValueError):
        transfers = "고액 전송 비중 계산 보류 · 같은 날짜의 거래 건수와 금액을 확인할 수 없습니다."
    return ("비트코인 고래 활동\n" + score + "\n" + concentration + "\n" + transfers + "\n" + note +
            "\n주소 수에는 거래소·수탁 주소가 포함될 수 있습니다. 주소 수 증감만으로 매수·매도 방향을 단정하기 어렵습니다."
            "\n온체인 출처  https://algoros.ai/metrics/addresses-1k-btc/")


def daily_candidate(trend, analog, mood, views):
    side = 1 if trend == "BUY" else -1 if trend == "SELL" else 0
    if not side or side != analog:
        return "HODL", "현재 가격 추세와 7일·30일 유사 사례가 같은 방향을 충분히 지지하지 않습니다."
    if (side == 1 and mood >= 75) or (side == -1 and mood <= 25):
        return "HODL", "극단적 탐욕에서 추격 매수하거나 극단적 공포에서 매도하는 상황이어서 판단을 유보합니다."
    if ("down" if side == 1 else "up") in views:
        return "HODL", "최근 14일 내 코웬의 단기 전망에 가격 신호와 반대되는 발언이 있어 판단을 유보합니다."
    return trend, "가격 추세와 과거 7일·30일 사례가 일치하고 시장 심리와 최근 발언에서도 반대 신호를 찾지 못했습니다."


def stabilize(previous, day, candidate):
    current = previous.get("signal", "HODL")
    since = date.fromisoformat(previous.get("since") or previous.get("day") or day.isoformat())
    target = candidate
    if current in ("BUY", "SELL") and candidate in ("BUY", "SELL") and candidate != current:
        target = "HODL"
    count = 0
    if target and target != current:
        count = 1
        if previous.get("pending") == target and previous.get("day") == (day - timedelta(days=1)).isoformat():
            count += previous.get("count", 0)
        if count >= 3 and (day-since).days >= 7:
            current, since, count = target, day, 0
    return {"signal": current, "since": since.isoformat(), "pending": target if count else None, "count": count}


def confirmation_clock(state, day, side):
    """Project the actual state machine with this side qualifying every future day."""
    if state["signal"] == side:
        return day, "이미 활성 · 추가 확인 0일"
    simulation = {**state, "day": day.isoformat()}
    opposite = state["signal"] != "HODL"
    first_target = "HODL" if opposite else side
    count = min(3, state.get("count", 0)) if state.get("pending") == first_target else 0
    lock = max(0, 7 - (day-date.fromisoformat(state["since"])).days)
    details = f"{LABELS[first_target]} 전환 확인 {count}/3일 · 추가 {3-count}일 · 현 신호 최소 유지기간 잔여 {lock}일"
    if opposite:
        details += f". 보유 전환 후 {LABELS[side]} 조건을 다시 3일 확인하며 보유를 최소 7일 유지합니다"
    for offset in range(1, 16):
        future = day + timedelta(days=offset)
        simulation = {**stabilize(simulation, future, side), "day": future.isoformat()}
        if simulation["signal"] == side:
            return future, details
    raise RuntimeError("Signal transition exceeded its maximum confirmation window")


def readiness(counts, state, day, closes, spot, mood, reviewed, views):
    fast, slow = mean(closes[:20]), mean(closes[:50])
    result = []
    for side in ("BUY", "SELL"):
        buy = side == "BUY"
        symbol = ">" if buy else "<"
        tests = [(spot > fast if buy else spot < fast, f"현재가 {spot:,.0f} {symbol} 20일선 {fast:,.0f}달러"),
                 (fast > slow if buy else fast < slow, f"20일선 {fast:,.0f} {symbol} 50일선 {slow:,.0f}달러")]
        for horizon in (7, 30):
            tally = counts.get(horizon)
            direction = "상승" if buy else "하락"
            value = f"{horizon}일 뒤 {direction} 사례 ≥ 70%"
            met = None
            if tally:
                same = tally[0 if buy else 1]
                met = same / tally[2] >= .7
                value += f" (현재 {same}/{tally[2]}회)"
            tests.append((met, value))
        tests.append((None if mood is None else mood < 75 if buy else mood > 25,
                      f"공포·탐욕 지수 {'< 75' if buy else '> 25'} (현재 {mood if mood is not None else '미확인'})"))
        tests.append((None if not reviewed else ("down" if buy else "up") not in views,
                      "최근 14일 코웬 단기 발언 검토 · 반대 방향 전망 없음"))
        earliest, clock = confirmation_clock(state, day, side)
        lines = [f"{LABELS[side]} 시작 조건"]
        for met, rule in tests:
            mark = "미확인" if met is None else "충족" if met else "미충족"
            lines.append(f"[{mark}] {rule}")
        lines.append(clock)
        if state["signal"] != side:
            lines.append(f"내일부터 조건이 매일 충족될 때 가장 빠른 시작일 {earliest} (한국시간)")
        result.append("\n".join(lines))
    return "\n\n".join(result)


def historical_buy_timing(prices, anchors, today, state):
    if state["signal"] == "BUY":
        return f"매수 신호는 {state['since']}부터 활성 상태입니다."
    waits, complete = [], 0
    for anchor in anchors:
        # Need all closes from before the anchor through a full follow-up period.
        values = [prices.get(anchor+timedelta(days=i)) for i in range(-49, 91)]
        if None in values or anchor+timedelta(days=90) >= today:
            continue
        complete += 1
        streak = 0
        for offset in range(1, 91):
            i = offset + 49
            aligned = values[i] > mean(values[i-20:i]) > mean(values[i-50:i])
            streak = streak+1 if aligned else 0
            if streak == 3:
                waits.append(offset)
                break
    if complete < 5 or 2*len(waits) <= complete:
        return f"매수 시작 예상일은 아직 산출하기 어렵습니다. 과거 유사 사례 {complete}개 중 {len(waits)}개에서만 90일 안에 상승 추세가 3일 연속 확인됐습니다."
    # Non-hits are right-censored after 90 days and remain in the median denominator.
    ordered = sorted(waits)
    lag = math.ceil((ordered[(complete-1)//2]+ordered[complete//2])/2)
    earliest, _ = confirmation_clock(state, today, "BUY")
    estimate = max(earliest, today+timedelta(days=lag))
    return (f"매수 시작 점검 예상일 {estimate}. 유사 사례 {complete}개 중 {len(waits)}개에서 90일 안에 "
            f"가격이 20일선 위, 20일선이 50일선 위인 상태가 3일 연속 나타났습니다. "
            f"전체 표본 기준 중앙 대기기간은 {lag}일입니다. 심리·코웬 발언·다른 조건의 미래 값은 알 수 없어 실제 매수일은 달라질 수 있습니다.")


def cycle_exit(prices):
    # A long-horizon planning benchmark for the user's 2028 cycle, independent of daily SELL.
    boundaries = [date.fromisoformat(x) for x in ("2012-11-28", "2016-07-09", "2020-05-11", "2024-04-20")]
    tip = int(fetch("https://mempool.space/api/blocks/tip/height"))
    if tip < 840000:
        raise ValueError("Stale block height")
    if tip < 1050000:
        event = (datetime.now(timezone.utc) + timedelta(minutes=10*(1050000-tip))).date()
        basis = f"현재 블록 {tip:,}에서 10분마다 한 블록이 나온다고 가정한 반감기 {event}"
    else:
        with urlopen("https://mempool.space/api/block-height/1050000", timeout=15) as response:
            block_hash = response.read().decode().strip()
        if not re.fullmatch("[0-9a-f]{64}", block_hash):
            raise ValueError("Invalid halving block hash")
        block = fetch("https://mempool.space/api/block/"+block_hash)
        if block["height"] != 1050000:
            raise ValueError("Unexpected halving block")
        event = datetime.fromtimestamp(block["timestamp"], timezone.utc).date()
        boundaries.append(event)
        basis = f"실제 반감기 {event}"
    peaks, lags = [], []
    for start, end in zip(boundaries, boundaries[1:]):
        days = [d for d in prices if start <= d < end]
        if len(days) < .99*(end-start).days:
            return "과거 사이클 시세가 불완전해 분할 매도 완료 점검일을 산출하지 못했습니다."
        peak = max(days, key=prices.get)
        peaks.append(peak.isoformat())
        lags.append((peak-start).days)
    target = event + timedelta(days=round(median(lags)))
    early = event + timedelta(days=min(lags))
    late = event + timedelta(days=max(lags))
    return (f"2028년 반감기 사이클의 분할 매도 완료 점검일 {target}. "
            f"{basis}에 완료된 {len(lags)}개 사이클의 반감기~일별 최고가 간격 "
            f"({', '.join(map(str,lags))}일)의 중앙값을 더했습니다. 각 반감기부터 다음 반감기 전날까지의 최고가 날짜는 {', '.join(peaks)}입니다. "
            f"과거 최단·최장 간격을 적용한 범위는 {early}~{late}입니다. "
            "표본이 작아 실제 고점은 범위를 벗어날 수 있습니다. 전량 매도 여부는 그때의 신호와 함께 검토합니다. "
            "블록 출처  https://mempool.space/halving")


def run(root, preview=False):
    local = datetime.now(KST)
    day = local.date().isoformat()
    checkpoint = root / "daily-digest.json"
    previous = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
    if not preview and (local.hour < 9 or (previous.get("day") == day and previous.get("language") == "ko")):
        return
    trend, report, market_day, spot, closes = market()
    try:
        mood, mood_note = sentiment(market_day)
    except (OSError, ValueError, KeyError, TypeError):
        mood, mood_note = None, "최신 공포·탐욕 지수를 확인할 수 없습니다."
    try:
        counts, anchors, prices, scenarios = outlook(market_day, closes, spot)
    except (OSError, ValueError, KeyError, TypeError):
        counts, anchors, prices, scenarios = {}, [], {}, "과거 일별 시세를 확인할 수 없어 단기 추정을 유보합니다."
    reviewed, views, comments = cowen_context(root, market_day)
    if reviewed and counts and mood is not None:
        analog = 0
        if all(up/total >= .7 for up, _, total in counts.values()):
            analog = 1
        elif all(down/total >= .7 for _, down, total in counts.values()):
            analog = -1
        candidate, reason = daily_candidate(trend, analog, mood, views)
    else:
        candidate, reason = None, "최신 자막 검토, 과거 비교 또는 심리 자료가 부족해 기존 판단을 유지합니다."
    state = stabilize(previous, local.date(), candidate)
    if previous.get("day") == day and "since" in previous:
        state = previous  # A same-day preview cannot advance or erase an emailed streak.
    label = state["signal"]
    pending = state["pending"]
    headline = f"현재 판단은 {LABELS[label]}입니다. 유지 기준일은 {state['since']}입니다."
    if pending:
        headline += f" {LABELS[pending]} 전환 조건을 {state['count']}일 연속 관찰했습니다."
    raw = LABELS[candidate] if candidate else "자료 부족"
    levels = (f"다음 일봉에서 살펴볼 가격은 최근 20일 최고 종가 {max(closes[:20]):,.0f}달러와 "
              f"최저 종가 {min(closes[:20]):,.0f}달러입니다. 위로 돌파하면 반등 강도를, 아래로 이탈하면 추가 하락 위험을 다시 점검합니다.")
    checklist = readiness(counts, state, local.date(), closes, spot, mood, reviewed, views)
    estimate = historical_buy_timing(prices, anchors, local.date(), state)
    try:
        exit_plan = cycle_exit(prices) if prices else "과거 시세를 확인할 수 없어 사이클 매도 완료 점검일을 유보합니다."
    except (OSError, ValueError, KeyError, TypeError):
        exit_plan = "블록 정보를 확인할 수 없어 2028년 사이클의 분할 매도 완료 점검일을 유보합니다."
    body = "\n\n".join([headline, checklist, estimate, exit_plan, f"오늘의 관찰 결과 · {raw}\n{reason}", "현물 시장과 위험\n" + report,
                       "시장 심리\n" + mood_note, whale_section(root, market_day), "앞으로 7일·30일의 시나리오\n" + scenarios + "\n" + levels,
                       "코웬의 최근 비트코인 발언 · 최신 영상순\n" + comments,
                       "판단 기준 · 가격 추세와 두 기간의 유사 사례(각각 70% 이상)가 일치해야 합니다. "
                       "심리 지수와 코웬의 최근 단기 발언은 반대 신호를 점검하는 데 사용합니다. "
                       "판단은 최소 7일 유지하며, 바꾸려면 같은 전환 조건이 3일 연속 필요합니다. 매수와 매도 사이에는 보유를 거칩니다."])
    subject = f"비트코인 일일 브리핑 | {day} | {LABELS[label]}"
    if preview:
        print(subject + "\n\n" + body)
        return
    message_id = f"<btc-daily-ko-{day}@cowen-monitor.local>"
    if not send_mail(body, subject, message_id=message_id):
        raise RuntimeError("Daily digest email delivery is unconfigured")
    write_json(checkpoint, {**state, "day": day, "language": "ko", "smtp_accepted_at": datetime.now(timezone.utc).isoformat()})
    print("Daily digest accepted by SMTP")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    if not args.preview:
        try:
            print("BTC bottom watch:", bottom_watch.check(args.archive, fetch, send_mail))
        except Exception as exc:
            # Keep daily email independent. The next poll replays unprocessed candles.
            print(f"::warning::BTC bottom watch deferred ({type(exc).__name__}: {exc})")
    run(args.archive, args.preview)
