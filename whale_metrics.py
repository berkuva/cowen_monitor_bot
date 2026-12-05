"""Daily BTC whale measures from public closed-day transaction and exchange tables."""
from datetime import date
from html.parser import HTMLParser
import math
import re
from urllib.request import Request, urlopen

LARGEST = "https://askthetape.com/m/exchange-netflow/largest/"
ARRIVALS = "https://askthetape.com/m/exchange-arrivals-live/"
NETWORK = "https://algoros.ai/metrics/whale-volume/"


def read_page(url):
    with urlopen(Request(url, headers={"User-Agent": "CowenDailyDigest/1"}), timeout=12) as response:
        return response.read().decode("utf-8")


class ArrivalTotals(HTMLParser):
    """Read the day explicitly marked closed and the all-exchange totals in satoshis."""

    def __init__(self):
        super().__init__()
        self.closed = None
        self.totals = {}

    def handle_starttag(self, tag, attrs):
        row = dict(attrs)
        if tag == "b" and row.get("data-hero") == "sum":
            self.closed = date.fromisoformat(row["data-d"])
        key = row.get("data-k", "").split("|")
        if tag == "a" and len(key) == 3 and key[0] == "day" and key[2] == "*":
            self.totals[date.fromisoformat(key[1])] = int(row["data-v"]) / 100_000_000


def deposit_concentrations(ranking_html, totals_html, today):
    totals = ArrivalTotals()
    totals.feed(totals_html)
    readings = []
    for day, table in re.findall(r'<h2 id="d([\d-]+)">(?:(?!<h2).)*?<tbody>(.*?)</tbody>',
                                 ranking_html, re.S):
        day = date.fromisoformat(day)
        total = totals.totals.get(day, 0)
        if not totals.closed or day > totals.closed or day >= today or total <= 0:
            continue
        rows = re.findall(r'<tr>(.*?)</tr>', table, re.S)
        transfers = []
        for rank, row in enumerate(rows, 1):
            number = re.search(r'<td class="n">(\d+)</td>', row)
            amount = re.search(r'>([+−])([\d,]+\.\d\d) (arrival|departure)</td>', row)
            if not number or int(number[1]) != rank or not amount:
                break
            inbound = amount[3] == "arrival"
            if inbound != (amount[1] == "+"):
                break
            transfers.append((float(amount[2].replace(",", "")), inbound))
        if len(transfers) != 20 or len(rows) != 20:
            continue
        if any(a[0] < b[0] for a, b in zip(transfers, transfers[1:])):
            continue
        deposits = [amount for amount, inbound in transfers if inbound][:10]
        seen = sum(deposits)
        if seen > total:
            continue
        # Unlisted arrivals are at most as large as the twentieth printed move.
        # The provider rounds listed amounts to two BTC decimal places.
        ceiling = min(total, seen + (10 - len(deposits)) * transfers[-1][0])
        readings.append((day, len(deposits), seen, ceiling, total))
    return sorted(readings, reverse=True)


def exchange_note(today):
    readings = deposit_concentrations(read_page(LARGEST), read_page(ARRIVALS), today)
    if not readings:
        raise ValueError("No matching closed exchange day")
    first = readings[0]
    lines = []
    for day, count, amount, ceiling, total in [first] + [
            r for r in readings[1:] if first[1] < 10 and r[1] == 10][:1]:
        prefix = f"{day} UTC" + (" (갱신 지연)" if (today-day).days > 2 and day == first[0] else "")
        if count == 10:
            lines.append(f"{prefix} · 상위 10건 확인 · {amount:,.2f} / {total:,.2f} BTC ≈ {amount/total:.2%}")
        else:
            lines.append(f"{prefix} · 입금 {count}건 확인 · 추정 범위 약 {amount/total:.2%}~{ceiling/total:.2%}")
    return ("거래소 고래 비율 · 추적 거래소 전체 입금액 중 가장 큰 입금 10건의 비중\n" +
            "\n".join(lines) + "\n공개 입출금 상위 20건에서 거래소별 순입금을 골라 같은 날의 총입금액으로 나눴습니다. "
            "입금이 10건 미만이면 빠진 각 건의 최대값을 표의 20번째 금액으로 잡습니다. "
            "두 표가 같은 거래소 주소를 추적한다고 가정한 추정치입니다. 주소 분류 차이와 금액 반올림의 영향을 받습니다.\n" + LARGEST + "\n" + ARRIVALS)


def network_note(fetch, today):
    series = {}
    for name in ("whale-volume", "transfer-volume", "whale-transactions"):
        data = fetch(f"https://algoros.ai/data/{name}.json")
        if data["name"] != name or data.get("sample") is not False:
            raise ValueError("Unexpected network series")
        series[name] = {date.fromisoformat(d): v for d, _, v in data["points"]
                        if type(v) in (float, int) and math.isfinite(v) and v >= 0}
    common = set.intersection(*(set(values) for values in series.values()))
    day = max(d for d in common if d < today)
    whale, total, count = (series[name][day] for name in ("whale-volume", "transfer-volume", "whale-transactions"))
    if total <= 0 or whale > total or int(count) != count or bool(count) != bool(whale):
        raise ValueError("Inconsistent network values")
    prefix = f"{day} UTC" + (" (갱신 지연)" if (today-day).days > 2 else "")
    text = (f"{prefix} · 100만 달러 이상 전송이 전체 온체인 전송액의 {whale/total:.2%} "
            f"({whale/1e8:,.2f}억 / {total/1e8:,.2f}억 달러) · {count:,.0f}건")
    if count:
        text += f" · 건당 평균 {whale/count/1e4:,.1f}만 달러"
    return text + "\n거래소 내부 이동과 같은 소유자의 지갑 간 이동도 포함될 수 있습니다.\n" + NETWORK
