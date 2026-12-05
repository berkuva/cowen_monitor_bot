import unittest
from datetime import date, datetime, timedelta, timezone
import json
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

from daily_digest import whale_section, cowen_whale_reading, confirmation_clock, readiness, historical_buy_timing, analogs, daily_candidate, features, market, stabilize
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

    def test_clock_includes_lock_and_intermediate_hold(self):
        day = date(2026, 11, 29)
        state = {"signal": "HODL", "since": day.isoformat(), "pending": "BUY", "count": 2}
        earliest, note = confirmation_clock(state, day, "BUY")
        self.assertEqual(earliest, day+timedelta(days=7))
        self.assertIn("추가 1일", note)
        state.update(signal="SELL", pending=None, count=0)
        self.assertEqual(confirmation_clock(state, day, "BUY")[0], day+timedelta(days=14))
        self.assertIn("추가 확인 0일", confirmation_clock(state, day, "SELL")[1])

    def test_readiness_unknown_and_separate_horizons(self):
        day = date(2026, 11, 29)
        state = {"signal":"HODL", "since":day.isoformat()}
        text = readiness({7:(7,3,10),30:(4,6,10)}, state, day, [10]*90, 11, None, False, [])
        self.assertIn("[충족] 7일 뒤 상승", text)
        self.assertIn("[미충족] 30일 뒤 상승", text)
        self.assertIn("[미확인] 공포", text)
        self.assertIn("[미확인] 최근 14일", text)

    def test_censored_buy_estimate(self):
        today = date(2026, 11, 29)
        anchors = [today-timedelta(days=200*i) for i in range(1,7)]
        prices = {a+timedelta(days=i): 1000+(i if j<3 else -i)
                  for j,a in enumerate(anchors) for i in range(-49,91)}
        state = {"signal":"HODL","since":today.isoformat()}
        self.assertIn("산출하기 어렵", historical_buy_timing(prices, anchors, today, state))
        self.assertIn("2026-12-06", historical_buy_timing(prices, anchors[:5], today, state))

    def test_whale_score_requires_current_composite_reading(self):
        day = date(2026, 12, 9)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "records").mkdir()
            video = {"id":"new", "published":"2026-12-08T01:02:03+00:00", "title":"Bitcoin update"}
            (root / "catalog.json").write_text(json.dumps({"groups":{"recent":[video]}}))
            record = {"speaker_filter":{"label":"ben_solo"}, "transcript":{"segments":[
                {"start":12, "text":"Last week the whale activity score was at 0.9."},
                {"start":24, "text":"The exchange activity score is at 0.82."}]}}
            path = root / "records/new.json"
            path.write_text(json.dumps(record))
            self.assertEqual(cowen_whale_reading(root, day)[1], "0.602")
            record["transcript"]["segments"].append({"start":39.6, "text":"The whale activity score is currently at 0.65."})
            path.write_text(json.dumps(record))
            self.assertEqual(cowen_whale_reading(root, day)[1:], ("0.65", "new", 39))

    @patch("daily_digest.exchange_note", side_effect=OSError)
    def test_daily_large_addresses_exclude_partial_day_and_handle_outage(self, _exchange):
        data = {"name":"addresses-1k-btc", "sample":False, "points":[
            ["2026-11-27", 50000, 1990], ["2026-12-03", 50000, 2000],
            ["2026-12-04", 50000, 2005], ["2026-12-05", 50000, 8888]]}
        with TemporaryDirectory() as directory:
            with patch("daily_digest.fetch", return_value=data):
                text = whale_section(Path(directory), date(2026,12,5))
                for value in ("2,005개", "전일 대비 +5개", "7일 전 대비 +15개", "0.602", "t=346s"):
                    self.assertIn(value, text)
            with patch("daily_digest.fetch", side_effect=OSError):
                self.assertIn("확인할 수 없습니다", whale_section(Path(directory), date(2026,12,5)))

    def test_unsupported_quote_excluded(self):
        video = {"id":"test","title":"Bitcoin","published":"2026-11-28","age":1,
                 "blocks":[{"seconds":15,"text":"Bitcoin might recover if support holds."}]}
        row = {"id":"test","seconds":15,"quote":"price will certainly double","korean":"확실한 상승","stance":"up"}
        with patch("digest_evidence.recent_passages", return_value=[video]), patch("digest_evidence.request_review", return_value=[row]):
            ok, directions, text = cowen_context(Path("."), date(2026,11,29))
        self.assertFalse(ok)
        self.assertEqual(directions, [])
        self.assertNotIn(row["korean"], text)
