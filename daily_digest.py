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
from monitor import send_mail
from digest_evidence import cowen_context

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
        return 0, False, f"충분히 비슷한 사례가 {len(anchors)}개뿐이어서 단기 추정을 유보합니다."
    lines = [f"7일·30일 수익률, 30일 변동성, 90일 고점 대비 낙폭이 비슷했던 과거 {len(anchors)}개 시점을 골랐습니다."]
    votes = []
    for horizon in (7, 30):
        returns = [prices[a+timedelta(days=horizon)]/prices[a]-1 for a in anchors]
        mid = median(returns)
        low, _, high = quantiles(returns, n=4, method="inclusive")
        up = sum(r > 0 for r in returns)
        down = sum(r < 0 for r in returns)
        votes.append(1 if up/len(returns) >= .7 else -1 if down/len(returns) >= .7 else 0)
        lines.append(f"{horizon}일 뒤 · 상승 {up}/{len(returns)}회, 중앙값 {mid:+.1%}. 현재가에 적용한 중앙값은 "
                     f"{spot*(1+mid):,.0f}달러, 가운데 절반의 범위는 {spot*(1+low):,.0f}~{spot*(1+high):,.0f}달러입니다.")
    lines.append("유사도순 비교 날짜  " + ", ".join(d.isoformat() for d in anchors))
    lines.append("과거 사례의 분포이며 예측 확률로 검증된 수치는 아닙니다. 출처  https://www.blockchain.com/explorer/charts/market-price")
    return votes[0] if votes[0] == votes[1] else 0, True, "\n".join(lines)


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
        analog, enough, scenarios = outlook(market_day, closes, spot)
    except (OSError, ValueError, KeyError, TypeError):
        analog, enough, scenarios = 0, False, "과거 일별 시세를 확인할 수 없어 단기 추정을 유보합니다."
    reviewed, views, comments = cowen_context(root, market_day)
    if reviewed and enough and mood is not None:
        candidate, reason = daily_candidate(trend, analog, mood, views)
    else:
        candidate, reason = None, "최신 자막 검토, 과거 비교 또는 심리 자료가 부족해 기존 판단을 유지합니다."
    state = stabilize(previous, local.date(), candidate)
    label = state["signal"]
    pending = state["pending"]
    headline = f"현재 판단은 {LABELS[label]}입니다. 유지 기준일은 {state['since']}입니다."
    if pending:
        headline += f" {LABELS[pending]} 전환 조건을 {state['count']}일 연속 관찰했습니다."
    raw = LABELS[candidate] if candidate else "자료 부족"
    levels = (f"다음 일봉에서 살펴볼 가격은 최근 20일 최고 종가 {max(closes[:20]):,.0f}달러와 "
              f"최저 종가 {min(closes[:20]):,.0f}달러입니다. 위로 돌파하면 반등 강도를, 아래로 이탈하면 추가 하락 위험을 다시 점검합니다.")
    body = "\n\n".join([headline, f"오늘의 관찰 결과 · {raw}\n{reason}", "현물 시장과 위험\n" + report,
                       "시장 심리\n" + mood_note, "앞으로 7일·30일의 시나리오\n" + scenarios + "\n" + levels,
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
    run(args.archive, args.preview)
