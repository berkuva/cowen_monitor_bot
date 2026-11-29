import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from daily_digest import analogs, daily_candidate, features, market, stabilize
from digest_evidence import cowen_context


class DigestTest(unittest.TestCase):
    def test_no_flip_flop_and_legacy_checkpoint(self):
        start = date(2026, 11, 29)
        state = {"day": start.isoformat(), "signal": "BUY"}
        positions = []
        for i in range(1, 16):
            day = start + timedelta(days=i)
            state = {**stabilize(state, day, "SELL"), "day": day.isoformat()}
            positions.append(state["signal"])
        self.assertEqual(positions, ["BUY"]*6 + ["HODL"]*7 + ["SELL"]*2)

    def test_choppy_evidence_never_changes_position(self):
        start = date(2026, 11, 29)
        state = {"day": start.isoformat(), "signal": "HODL"}
        for i in range(1, 45):
            day = start+timedelta(days=i)
            state = {**stabilize(state, day, "BUY" if i % 2 else "SELL"), "day": day.isoformat()}
            self.assertEqual(state["signal"], "HODL")

    def test_gaps_and_unavailable_evidence(self):
        state = {"signal": "HODL", "day": "2026-11-26", "since": "2026-10-01", "pending": "BUY", "count": 2}
        self.assertEqual(stabilize(state, date(2026, 11, 29), "BUY")["count"], 1)
        self.assertEqual(stabilize(state, date(2026, 11, 27), None)["count"], 0)

    def test_trend_uses_50_of_90_closes(self):
        now = datetime.now(timezone.utc)
        today = int(now.timestamp()) // 86400 * 86400
        rows = [[today - i * 86400, 0, 0, 0, 99 if i <= 20 else 85 if i <= 50 else 500]
                for i in range(1, 91)]
        with patch("daily_digest.fetch", side_effect=[rows, {"time": now.isoformat(), "price": 110}]):
            trend, _, _, _, closes = market()
        self.assertEqual(len(closes), 90)
        self.assertEqual(trend, "BUY")

    def test_analogs_no_overlap_or_future(self):
        start = date(2020, 1, 1)
        prices = {start+timedelta(days=i): 100 for i in range(900)}
        today = start + timedelta(days=800)
        matches = analogs(prices, today, features([100]*90))
        self.assertEqual(len(matches), 10)
        self.assertTrue(all(a+timedelta(days=30) < today-timedelta(days=90) for a in matches))
        self.assertTrue(all(abs((a-b).days)>30 for a in matches for b in matches if a!=b))

    def test_contradiction_and_sentiment(self):
        self.assertEqual(daily_candidate("SELL", -1, 55, ["up"])[0], "HODL")
        self.assertEqual(daily_candidate("BUY", 1, 80, [])[0], "HODL")
        self.assertEqual(daily_candidate("SELL", -1, 20, [])[0], "HODL")
        self.assertEqual(daily_candidate("SELL", -1, 35, ["down"])[0], "SELL")

    def test_unsupported_quote_excluded(self):
        video = {"id":"test","title":"Bitcoin","published":"2026-11-28","age":1,
                 "blocks":[{"seconds":15,"text":"Bitcoin might recover if support holds."}]}
        row = {"id":"test","seconds":15,"quote":"price will certainly double","korean":"확실한 상승","stance":"up"}
        with patch("digest_evidence.recent_passages", return_value=[video]), patch("digest_evidence.request_review", return_value=[row]):
            ok, directions, text = cowen_context(Path("."), date(2026,11,29))
        self.assertFalse(ok)
        self.assertEqual(directions, [])
        self.assertNotIn(row["korean"], text)
