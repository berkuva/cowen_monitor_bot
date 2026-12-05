from datetime import date
import unittest

from whale_metrics import deposit_concentrations, network_note


class WhaleMetricsTests(unittest.TestCase):
    def test_mixed_ranking_and_closed_days(self):
        def table(day, arrivals):
            rows = []
            for rank in range(1, 21):
                direction, sign = ("arrival", "+") if rank <= arrivals else ("departure", "−")
                rows.append(f'<tr><td class="n">{rank}</td><td>{sign}{21-rank}.00 {direction}</td></tr>')
            return f'<h2 id="d{day}">Day</h2><table><tbody>{"".join(rows)}</tbody></table>'

        dates = ["2026-12-02", "2026-12-03", "2026-12-04"]
        totals = '<b data-hero="sum" data-d="2026-12-03"></b>' + "".join(
            f'<a data-k="day|{d}|*" data-v="100000000000"></a>' for d in dates)
        tables = "".join(table(d, n) for d, n in zip(dates, [12, 7, 11]))
        current, prior = deposit_concentrations(tables, totals, date(2026, 12, 5))
        self.assertEqual(current, (date(2026, 12, 3), 7, 119, 122, 1000))
        self.assertEqual(prior, (date(2026, 12, 2), 10, 155, 155, 1000))
        self.assertEqual(deposit_concentrations(tables.replace('20</td>', '19</td>'), totals,
                                                date(2026, 12, 5)), [])

    def test_network_joins_on_date_and_checks_units(self):
        def load(url):
            key = url.split("/")[-1].split(".")[0]
            value = {"whale-volume": 8_000_000, "whale-transactions": 4, "transfer-volume": 10_000_000}[key]
            points = [["2026-12-02", 1, value], ["2026-12-05", 1, value]]
            if key != "transfer-volume":
                points.append(["2026-12-03", 1, value])
            return {"name": key, "sample": False, "points": points}

        result = network_note(load, date(2026, 12, 5))
        self.assertIn("2026-12-02 UTC (갱신 지연)", result)
        self.assertIn("80.00%", result)
        self.assertIn("200.0만 달러", result)
        with self.assertRaises(ValueError):
            network_note(lambda u: dict(load(u), name="wrong-series"), date(2026, 12, 5))
