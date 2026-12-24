import unittest
from datetime import date
from unittest.mock import patch

from scripts import streamer


class StreamerTests(unittest.TestCase):
    def test_topics_follow_fact_sharding(self) -> None:
        self.assertEqual(
            [streamer.topic_for("gauges", realty) for realty in (1, 2, 3, 4, 1000)],
            [
                "gauges_shard1",
                "gauges_shard2",
                "gauges_shard3",
                "gauges_shard1",
                "gauges_shard1",
            ],
        )

    def test_daily_shares_preserve_monthly_consumption_in_leap_year(self) -> None:
        shares = [streamer.daily_share(123, date(2024, 2, day)) for day in range(1, 30)]
        self.assertEqual(sum(shares), 123)
        self.assertLessEqual(max(shares) - min(shares), 1)

    def test_partial_payments_preserve_invoice_amount(self) -> None:
        invoice = {
            "realty_id": "1",
            "user_id": "1",
            "price": "93001",
            "deadline": "2026-11-10",
        }
        payments = list(streamer.payment_rows(invoice, date(2026, 11, 5)))
        self.assertEqual(len(payments), 2)
        self.assertEqual(sum(row["price"] for row in payments), 93001)
        self.assertTrue(
            all(row["invoice_deadline"] == invoice["deadline"] for row in payments)
        )

    def test_unpaid_invoice_has_no_payment(self) -> None:
        invoice = {
            "realty_id": "10",
            "user_id": "10",
            "price": "93000",
            "deadline": "2026-11-10",
        }
        self.assertEqual(list(streamer.payment_rows(invoice, date(2026, 11, 5))), [])

    def test_readings_and_payments_are_interleaved_and_routed(self) -> None:
        invoices = {
            "2023-11": [
                {
                    "realty_id": str(identifier),
                    "user_id": str(identifier),
                    "tariff_id": "1",
                    "gauge_id": str(identifier),
                    "day_kw": "120",
                    "night_kw": "60",
                    "price": "87000",
                    "deadline": "2023-12-10",
                }
                for identifier in (1, 2, 3)
            ]
        }
        with patch.object(streamer, "LAST_DAY", date(2023, 11, 2)):
            records = list(streamer.events(invoices))
        streams = [topic.split("_")[0] for topic, _ in records]
        self.assertEqual(streams[0], "gauges")
        self.assertIn("payments", streams[:4])
        self.assertEqual(streams[-1], "gauges")
        readings = {
            (row["realty_id"], row["reading_date"])
            for topic, row in records
            if topic.startswith("gauges")
        }
        self.assertEqual(len(readings), 6)
        for topic, row in records:
            self.assertEqual(int(topic[-1]), (row["realty_id"] - 1) % 3 + 1)


if __name__ == "__main__":
    unittest.main()
