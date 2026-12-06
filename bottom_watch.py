"""Monitor supported BTC lows, their invalidations and subsequent recoveries."""
from datetime import datetime, timedelta, timezone
import json
import math

from archive_store import write_json

BTC = "https://api.exchange.coinbase.com/products/BTC-USD"
START = int(datetime(2026, 12, 5, tzinfo=timezone.utc).timestamp())
WATCH_PRICE = 40_811
HOUR = 3600
KST = timezone(timedelta(hours=9))


def positive(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Invalid BTC price")
    return value


def advance(state, hour, low, close):
    if low <= WATCH_PRICE and low <= state.get("low", math.inf):
        state.update(low=low, low_hour=hour, rebound=False, retest=None, held=0, strong=0)
    elif "low" in state:
        base = state["low"]
        if state["rebound"] and low <= base * 1.035:
            state.update(retest=low, held=0)
        elif state["retest"] is not None:
            state["held"] = state["held"] + 1 if close >= base * 1.05 else 0
        state["rebound"] |= close >= base * 1.05
        state["strong"] = state["strong"] + 1 if close >= base * 1.10 else 0
    state["through"] = hour


def check(root, fetch, send_mail, now=None):
    path = root / "btc-cycle-bottom-2025.json"
    saved = json.loads(path.read_text()) if path.exists() else {}
    state = dict(saved)
    result = "watching"
    now = now or datetime.now(timezone.utc)
    current = int(now.timestamp()) // HOUR * HOUR
    first = state.get("through", START - HOUR) + HOUR
    if first > current:
        raise ValueError("Watch checkpoint is in the future")
    # Fetch in bounded pages so even a long scheduler outage can be replayed.
    for start in range(first, current + 1, 240 * HOUR):
        end = min(start + 239 * HOUR, current)
        rows = fetch(f"{BTC}/candles?granularity=3600&start={start}&end={end+HOUR}")
        candles = {int(row[0]): row for row in rows}
        for hour in range(start, end + 1, HOUR):
            row = candles[hour]
            low, high, close = map(positive, (row[1], row[2], row[4]))
            positive(row[5])  # Ignore placeholder candles with zero trading volume.
            if not low <= close <= high:
                raise ValueError("Invalid BTC candle")
            # The existing checkpoint's SMTP receipt identifies the active candidate.
            if state.get("smtp_accepted_at"):
                base = state["low"]
                if low >= base:
                    if hour < current:
                        state["through"] = hour
                    continue
                when = datetime.fromtimestamp(hour, KST)
                body = (f"기존 저점 후보 ${base:,.2f}가 무효화됐습니다.\n"
                        f"Coinbase BTC-USD에서 {when:%Y-%m-%d %H}시 시간봉 저가가 "
                        f"${low:,.2f}로 기존 후보를 밑돌았습니다 (한국시간).\n"
                        "더 낮아진 가격을 추적하고, 새 저점에서 반등 조건이 충족되면 다시 알려드립니다.\n"
                        f"시세 출처 {BTC}/candles?granularity=3600")
                if not send_mail(body, "비트코인 저점 후보 무효화",
                                 message_id=f"<btc-bottom-break-{state['low_hour']}@cowen-monitor.local>"):
                    raise RuntimeError("Bottom invalidation email not configured")
                state.pop("smtp_accepted_at")
                state.update(previous_low=base, low=low, low_hour=hour, rebound=False,
                             retest=None, held=0, strong=0)
                # Persist the receipt before subsequent candle reads or candidate delivery.
                write_json(path, state)
                result = "invalidation accepted"
            if hour == current:
                live_low = low
            else:
                advance(state, hour, low, close)

    if state.get("smtp_accepted_at"):
        result = "already delivered"
    elif "low" in state and live_low > state["low"] and current - state["low_hour"] >= 24 * HOUR:
        retested = state["held"] >= 2
        sustained = state["strong"] >= 48
        if retested or sustained:
            ticker = fetch(BTC + "/ticker")
            trade = datetime.fromisoformat(ticker["time"].replace("Z", "+00:00"))
            spot = positive(ticker["price"])
            if not -30 <= (now - trade).total_seconds() <= 600 or int(trade.timestamp()) // HOUR != current // HOUR:
                raise ValueError("Stale BTC quote")
            if spot >= state["low"] * (1.05 if retested else 1.10):
                basis = (f"5% 이상 반등 후 첫 저점보다 높은 가격({state['retest']:,.0f}달러)에서 재시험했고, "
                         "이후 두 시간봉 이상이 첫 저점 대비 5% 위에서 연속 마감했습니다."
                         if retested else "48개 시간봉이 연속으로 첫 저점보다 10% 이상 높은 가격에서 마감했습니다.")
                low_time = datetime.fromtimestamp(state["low_hour"], KST)
                body = (f"이번 비트코인 사이클의 저점 후보가 포착됐습니다.\n\n"
                        f"후보 저점 {state['low']:,.2f}달러 · {low_time:%Y-%m-%d %H}시 시간봉 (한국시간)\n"
                        f"현물 {spot:,.2f}달러 · {trade.astimezone(KST):%Y-%m-%d %H:%M} 한국시간\n"
                        f"저점 대비 반등 {spot/state['low']-1:+.1%}\n\n{basis}\n"
                        f"{state['low']:,.2f}달러를 다시 밑돌면 이 저점 판단은 무효입니다.\n\n"
                        "코웬은 12월 5일 방송에서 4분기 저점을 기본 경로로 보고 밸런스 가격을 약 36,450달러로 "
                        "언급했습니다. 위 확인 조건은 이 이메일을 위한 독립적인 판단 기준입니다.\n"
                        "https://www.youtube.com/watch?v=7Y5evXvChrM&t=1526s\n"
                        "https://www.youtube.com/watch?v=7Y5evXvChrM&t=4476s\n"
                        f"시세 출처 {BTC}/ticker")
                subject = "비트코인 사이클 저점 후보 포착"
                if "previous_low" in state:
                    subject = "비트코인 새 저점 후보 포착"
                    body = f"직전 무효화된 후보 ${state['previous_low']:,.2f}\n\n" + body
                if not send_mail(body, subject,
                                 message_id=f"<btc-bottom-candidate-{state['low_hour']}@cowen-monitor.local>"):
                    raise RuntimeError("Bottom alert email not configured")
                state["smtp_accepted_at"] = trade.isoformat()
                result = "SMTP accepted"
    if state != saved:
        write_json(path, state)
    return result
