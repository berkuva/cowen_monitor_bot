from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from bottom_watch import HOUR, START, check


class BottomWatchTest(TestCase):
    def run_market(self, root, prices, mail, current_low=None, missing=None):
        end = START + len(prices) * HOUR
        now = datetime.fromtimestamp(end+90, timezone.utc)
        spot = prices[-1][1]
        def fetch(url):
            if url.endswith("ticker"):
                return {"time": now.isoformat(), "price": spot}
            values = prices + [(current_low or spot, spot)]
            return [[START+i*HOUR, low, max(low, close)+10, close, close, 1]
                    for i, (low, close) in enumerate(values) if i != missing]
        return check(root, fetch, mail, now)

    def test_higher_low_and_smtp_retry(self):
        prices = [(40_000, 41_000)] + [(41_000, 41_500)]*21
        prices += [(41_000, 42_500), (40_900, 41_800), (42_100, 42_600), (42_200, 42_800)]
        with TemporaryDirectory() as tmp:
            root, mail = Path(tmp), Mock(return_value=True)
            self.assertEqual(self.run_market(root, prices[:-1], mail), "watching")
            self.assertEqual(self.run_market(root, prices, mail, current_low=39999), "watching")
            mail.assert_not_called()
            mail.return_value = False
            with self.assertRaises(RuntimeError):
                self.run_market(root, prices, mail)
            mail.return_value = True
            self.assertEqual(self.run_market(root, prices, mail), "SMTP accepted")
            self.assertEqual(self.run_market(root, prices, mail), "already delivered")
            self.assertEqual(mail.call_count, 2)

    def test_sustained_recovery_and_gap(self):
        prices = [(39_000, 39_500)] + [(43_000, 44_000)]*48
        with TemporaryDirectory() as tmp:
            root, mail = Path(tmp), Mock(return_value=True)
            with self.assertRaises(KeyError):
                self.run_market(root, prices, mail, missing=12)
            self.assertEqual(self.run_market(root, prices[:-1], mail), "watching")
            self.assertEqual(self.run_market(root, prices, mail), "SMTP accepted")

    def test_recovery_resets_on_lower_low(self):
        prices = [(40_000, 41_000)] + [(44_100,45_000)]*47 + [(37_000,42_000)]
        with TemporaryDirectory() as tmp:
            mail = Mock(return_value=True)
            self.assertEqual(self.run_market(Path(tmp), prices, mail), "watching")
            mail.assert_not_called()
