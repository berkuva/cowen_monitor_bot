import unittest
from datetime import date, timedelta
from daily_digest import HALVINGS, combined_signal, comparison_sets, evaluate


class CycleSignalTest(unittest.TestCase):
    def test_calendar_windows(self):
        today = date(2026, 11, 29)
        halving, election, season = comparison_sets(today, HALVINGS, 2010)
        self.assertEqual(halving[1], [d + timedelta(days=953) for d in HALVINGS[:-1]])
        self.assertEqual([d.year for d in election[1]], [2010, 2014, 2018, 2022])
        self.assertTrue(set(election[1]).isdisjoint(season[1]))
        self.assertEqual(len(season[1]), 12)
        comparison_sets(date(2028, 2, 29), HALVINGS, 2010)

    def test_cohort_vote_requires_finished_endpoints(self):
        today = date(2026, 11, 29)
        anchors = [today.replace(year=y) for y in range(2017, 2020)]
        prices = {start: 100 for start in anchors}
        prices.update({start + timedelta(days=30): end for start, end in zip(anchors, [99, 105, 101])})
        self.assertEqual(evaluate("test", anchors, prices, today, 1)[0], 1)
        self.assertEqual(evaluate("test", anchors, prices, anchors[-1] + timedelta(days=30), 1)[0], 0)
        del prices[anchors[-1]]
        self.assertEqual(evaluate("test", anchors, prices, today, 1)[0], 0)

    def test_price_and_confirmation(self):
        for trend, votes, expected in [
            ("SELL", [-1, 0, -1], "SELL"), ("BUY", [1, -1, 1], "BUY"),
            ("SELL", [1, 0, 0], "HODL"), ("HODL", [1, 1, 1], "HODL"),
        ]:
            self.assertEqual(combined_signal(trend, votes), expected)
