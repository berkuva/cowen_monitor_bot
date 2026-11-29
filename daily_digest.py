"""Send the first eligible daily BTC digest after 09:00 Seoul time."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
from statistics import mean
from urllib.request import Request, urlopen

from archive_store import write_json
from monitor import send_mail

KST = timezone(timedelta(hours=9))
BTC = "https://api.exchange.coinbase.com/products/BTC-USD"
TOPICS = re.compile(r"\b(support|resistance|trend|cycle|risk|bear market|bull market|moving average|higher low|lower low|bottom|peak|momentum|volatility)\b", re.I)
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
            f"Daily trend signal: {label}. {reason}\n"
            f"20-day average: ${fast:,.0f}. 50-day average: ${slow:,.0f}. "
            "Both use completed UTC sessions. This simple trend rule can reverse repeatedly in sideways markets.\n"
            f"Source: {BTC}/ticker")
    return label, text


def excerpt(segments):
    # Join caption fragments before scoring complete sentences, preserving their start times.
    words, offsets = [], []
    for segment in segments:
        for word in segment["text"].split():
            words.append(word)
            offsets.append(segment["start"])
    candidates = []
    start = 0
    for end, word in enumerate(words, 1):
        if not word.rstrip('\"').endswith((".", "?", "!")):
            continue
        sentence = " ".join(words[start:end])
        score = len(set(TOPICS.findall(sentence.lower())))
        if score and 10 <= end-start <= 58 and not PROMO.search(sentence):
            candidates.append((score, start, sentence))
        start = end
    if candidates:
        _, idx, sentence = max(candidates, key=lambda item: (item[0], -item[1]))
        return int(offsets[idx]), sentence


def commentary(root):
    catalog = json.loads((root / "catalog.json").read_text())
    known = {v["id"]: v for group in catalog["groups"].values() for v in group}
    candidates = sorted(known.values(), key=lambda v: v.get("published") or "", reverse=True)
    comments = []
    for video in candidates:
        if not re.search(r"\b(bitcoin|btc)\b", video["title"], re.I):
            continue
        path = root / "records" / (video["id"] + ".json")
        if not path.exists():
            continue
        record = json.loads(path.read_text())
        if record.get("speaker_filter", {}).get("label") != "ben_solo":
            continue
        selection = excerpt(record["transcript"].get("segments", []))
        if selection:
            seconds, sentence = selection
            metadata = record["video"]
            comments.append(f"{metadata['title']} ({metadata['published'][:10]} UTC), {seconds//60}:{seconds%60:02d}\n"
                            f"“{sentence}”\nhttps://www.youtube.com/watch?v={video['id']}&t={seconds}s")
        if len(comments) == 2:
            break
    return "\n\n".join(comments) or "No matching timestamped solo Bitcoin commentary is available in the archive."


def run(root, preview=False):
    local = datetime.now(KST)
    day = local.date().isoformat()
    checkpoint = root / "daily-digest.json"
    previous = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
    if not preview and (local.hour < 9 or previous.get("day") == day):
        return
    label, report = market()
    prior = previous.get("signal")
    if prior:
        report += f"\nPrevious emailed signal ({previous['day']}): {prior}."
    body = report + "\n\nBen Cowen on Bitcoin · dated transcript excerpts\n\n" + commentary(root)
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
