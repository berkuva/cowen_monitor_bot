"""Send the first eligible daily BTC digest after 09:00 Seoul time."""
import argparse
import calendar
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
from statistics import mean, median
from urllib.request import Request, urlopen

from archive_store import write_json
from monitor import send_mail

KST = timezone(timedelta(hours=9))
BTC = "https://api.exchange.coinbase.com/products/BTC-USD"
HISTORY = "https://api.blockchain.info/charts/market-price?timespan=all&sampled=false&format=json"
HALVINGS = tuple(map(date.fromisoformat, ("2012-11-28", "2016-07-09", "2020-05-11", "2024-04-20")))
PHASES = ("presidential election", "post-election", "midterm", "pre-election")
PROMO = re.compile(r"subscribe|premium|coupon|discount|sponsor|thumbs up|patreon", re.I)


def fetch(url):
    with urlopen(Request(url, headers={"User-Agent": "CowenDailyDigest/1"}), timeout=15) as response:
        return json.load(response)


def signal(price, fast, slow):
    if price > fast > slow:
        return "BUY", "Spot is above the 20-day average, which is above the 50-day average."
    if price < fast < slow:
        return "SELL", "Spot is below the 20-day average, which is below the 50-day average."
    return "HODL", "Spot and the two averages give a mixed or flat trend reading."


def confirmed_halvings(today):
    dates = list(HALVINGS)
    # Discover subsequent halvings by confirmed block height, without projecting a date.
    if today.year >= 2027:
        tip = int(fetch("https://mempool.space/api/blocks/tip/height"))
        for height in range(1050000, tip + 1, 210000):
            url = "https://mempool.space/api/block-height/" + str(height)
            with urlopen(url, timeout=15) as response:
                block_hash = response.read().decode().strip()
            if not re.fullmatch("[0-9a-f]{64}", block_hash):
                raise ValueError("Invalid halving block hash")
            block = fetch("https://mempool.space/api/block/" + block_hash)
            if block["height"] != height:
                raise ValueError("Invalid halving block height")
            dates.append(datetime.fromtimestamp(block["timestamp"], timezone.utc).date())
    return [d for d in dates if d <= today]


def comparison_sets(today, halvings, first_year):
    elapsed = today - halvings[-1]
    # Each prior start must still be inside its own halving cycle.
    offsets = [d + elapsed for d, following in zip(halvings, halvings[1:]) if d + elapsed < following]
    election, season = [], []
    for year in range(first_year, today.year):
        if today.month == 2 and today.day == 29 and not calendar.isleap(year):
            continue
        anchor = today.replace(year=year)
        (election if (today.year - year) % 4 == 0 else season).append(anchor)
    return [(f"Halving · day {elapsed.days:,} after {halvings[-1]}", offsets),
            (f"Election · same date in U.S. {PHASES[today.year % 4]} years", election),
            (f"Seasonality · {today:%b %d} in other election phases", season)]


def evaluate(name, anchors, prices, today, spot):
    observations = []
    for start in anchors:
        end = start + timedelta(days=30)
        if end < today and start in prices and end in prices:
            observations.append((start, prices[end] / prices[start] - 1))
    count = len(observations)
    if not count:
        return 0, f"{name}: no complete 30-day comparisons."
    returns = [value for _, value in observations]
    mid = median(returns)
    up = sum(value > 0 for value in returns)
    down = sum(value < 0 for value in returns)
    vote = 0
    if count >= 3:
        if 3 * up >= 2 * count:
            vote = 1
        elif 3 * down >= 2 * count:
            vote = -1
    direction = {1: "positive", 0: "neutral / insufficient", -1: "negative"}[vote]
    examples = ", ".join(str(start.year) for start, _ in observations)
    return vote, (f"{name}: {direction}. {up}/{count} rose over the next 30 days; median {mid:+.1%}. "
                  f"Applied to today's spot: ${spot*(1+mid):,.0f}. Sample years: {examples}.")


def combined_signal(trend, votes):
    if trend == "BUY" and votes.count(1) >= 2:
        return "BUY"
    if trend == "SELL" and votes.count(-1) >= 2:
        return "SELL"
    return "HODL"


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
    closes = [by_time[today - days * 86400] for days in range(1, 51)]
    price = float(quote["price"])
    if not all(math.isfinite(x) and x > 0 for x in [price, *closes]):
        raise ValueError("Invalid market data")
    fast, slow = mean(closes[:20]), mean(closes)
    label, reason = signal(price, fast, slow)
    text = (f"BTC/USD ${price:,.2f} on Coinbase at {trade.astimezone(KST):%Y-%m-%d %H:%M:%S} KST.\n"
            f"Since the last UTC daily close: {(price/closes[0]-1):+.2%}. "
            f"Versus the close seven sessions ago: {(price/closes[6]-1):+.2%}.\n\n"
            f"Price trend alone: {label}. {reason}\n"
            f"20-day average: ${fast:,.0f}. 50-day average: ${slow:,.0f}. "
            "Both use completed UTC sessions. This simple trend rule can reverse repeatedly in sideways markets.\n"
            f"Source: {BTC}/ticker")
    day = trade.astimezone(timezone.utc).date()
    history = fetch(HISTORY)
    prices = {datetime.fromtimestamp(row["x"], timezone.utc).date(): row["y"]
              for row in history["values"] if math.isfinite(row["y"]) and row["y"] > 0}
    if history.get("status") != "ok" or len(prices) < 1000:
        raise ValueError("Incomplete daily BTC history")
    samples = comparison_sets(day, confirmed_halvings(day), min(prices).year)
    factors = [evaluate(name, anchors, prices, day, price) for name, anchors in samples]
    votes = [vote for vote, _ in factors]
    suggestion = combined_signal(label, votes)
    aligned = votes.count(1 if label == "BUY" else -1) if label != "HODL" else 0
    explanation = (f"{aligned} of 3 historical comparisons agree with the {label} price trend."
                   if label != "HODL" else "The current price trend is mixed.")
    report = [f"Combined signal: {suggestion}. {explanation}", text,
              "What happened over the next 30 days in past comparisons",
              *[description for _, description in factors],
              "BUY or SELL requires an aligned live trend and at least two confirming comparisons. "
              "Each comparison needs at least three observations and two-thirds agreement. Otherwise: HODL. "
              "The dollar equivalents illustrate the historical medians at today's price. "
              "Samples are small and halving and election windows can overlap. This rule has no validated predictive accuracy.",
              "Historical daily BTC/USD: https://www.blockchain.com/explorer/charts/market-price"]
    return suggestion, "\n\n".join(report), day


def commentary(root, today):
    # Search complete caption sentences. Tie-break equal matches by publication date.
    phase_terms = (r"presidential election|election year", r"post[- ]election|year after the election",
                   r"mid[- ]?term", r"pre[- ]election|year before the election")
    quarter = (today.month - 1) // 3 + 1
    season = [today.strftime("%B"), f"Q{quarter}", ("first", "second", "third", "fourth")[quarter-1] + " quarter"]
    if today.month == 11 and 20 <= today.day:
        season.append("Thanksgiving")
    patterns = {"Halving": r"halv(?:ing|ening)s?", "Election cycle": phase_terms[today.year % 4],
                "Seasonality": "|".join(season + ["seasonality"])}
    patterns = {name: re.compile(r"\b(?:" + pattern + r")\b", re.I) for name, pattern in patterns.items()}
    analysis = re.compile(r"\b(?:historically|historical|prior|previous|average|typically|tends?|cycles?|returns?|bottoms?|peaks?|tops?|lows?|highs?|rall(?:y|ies)|years?)\b", re.I)
    best = {}
    for path in (root / "records").glob("*.json"):
        record = json.loads(path.read_text())
        video = record["video"]
        if (record.get("speaker_filter", {}).get("label") != "ben_solo"
                or not re.search(r"\b(bitcoin|btc)\b", video["title"], re.I)):
            continue
        transcript = record["transcript"]
        if re.search(r"dominance|eth/btc", video["title"], re.I):
            continue
        eligible = {name: pat for name, pat in patterns.items() if pat.search(transcript["text"])}
        if not eligible:
            continue
        words = []
        for segment in transcript.get("segments", []):
            for word in segment["text"].split():
                if not words:
                    seconds = int(segment["start"])
                words.append(word)
                if not word.rstrip('"').endswith((".", "?", "!")):
                    continue
                sentence = " ".join(words)
                length = len(words)
                words = []
                if (not 10 <= length <= 65 or PROMO.search(sentence) or sentence.endswith("?")
                        or re.search(r'someone (?:says|asks)|\bchat says|["“]', sentence, re.I)):
                    continue
                cues = set(analysis.findall(sentence.lower()))
                if not cues:
                    continue
                for name, pattern in eligible.items():
                    if not pattern.search(sentence):
                        continue
                    # Prefer actual timing or market behavior over topic mentions and chart setup.
                    if name == "Halving":
                        direct = re.search(r"(?:after|since|from|following) (?:the |each |a )?halv|post[- ]halv", sentence, re.I)
                    else:
                        direct = re.search(r"drop|sell off|higher|lower|rall(?:y|ied)|fall|ris[ei]|declin|bottom|peak", sentence, re.I)
                    score = (bool(direct), min(3, len(cues)), video["published"], -seconds)
                    if name not in best or score > best[name][0]:
                        best[name] = (score, f"{video['title']} ({video['published'][:10]} UTC), {seconds//60}:{seconds%60:02d}\n"
                                      f"“{sentence}”\nhttps://www.youtube.com/watch?v={video['id']}&t={seconds}s")
    return "\n\n".join(name + " · " + (best[name][1] if name in best else
                         "No matching timestamped comment found in indexed solo Bitcoin videos.")
                         for name in patterns)


def run(root, preview=False):
    local = datetime.now(KST)
    day = local.date().isoformat()
    checkpoint = root / "daily-digest.json"
    previous = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
    if not preview and (local.hour < 9 or previous.get("day") == day):
        return
    label, report, market_day = market()
    prior = previous.get("signal")
    if prior:
        report += f"\nPrevious emailed signal ({previous['day']}): {prior}."
    body = report + "\n\nBen Cowen on Bitcoin · historical commentary cited for context. The combined signal above is computed by the bot.\n\n" + commentary(root, market_day)
    subject = f"Daily Bitcoin brief | {day} KST | {label}"
    if preview:
        print(subject + "\n\n" + body)
        return
    message_id = f"<btc-daily-{day}@cowen-monitor.local>"
    if not send_mail(body, subject, message_id=message_id):
        raise RuntimeError("Daily digest email delivery is unconfigured")
    write_json(checkpoint, {"day": day, "signal": label, "smtp_accepted_at": datetime.now(timezone.utc).isoformat()})
    print("Daily digest accepted by SMTP")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    run(args.archive, args.preview)
