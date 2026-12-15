"""Publish daily readings and invoice payments in batched Kafka requests."""

import calendar
import csv
import json
import os
import signal
from collections import defaultdict
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from threading import Event

from confluent_kafka import KafkaError, Message, Producer

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
FIRST_DAY = date(2023, 11, 1)
LAST_DAY = date(2026, 10, 31)
STOP = Event()
Record = dict[str, int | str]


def request_stop(_signum: int, _frame: object) -> None:
    STOP.set()


def invoices_by_month() -> dict[str, list[dict[str, str]]]:
    result: dict[str, list[dict[str, str]]] = defaultdict(list)
    with (DATA_DIR / "fact_invoice.csv").open(newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            result[row["created_at"][:7]].append(row)
    return result


def topic_for(stream: str, realty_id: int) -> str:
    return f"{stream}_shard{(realty_id - 1) % 3 + 1}"


def daily_share(total: int, day: date) -> int:
    days = calendar.monthrange(day.year, day.month)[1]
    return total * day.day // days - total * (day.day - 1) // days


def payment_rows(invoice: dict[str, str], day: date) -> Iterator[Record]:
    realty_id = int(invoice["realty_id"])
    if realty_id % 10 == 0:
        return
    price = int(invoice["price"])
    parts = (price,) if realty_id % 10 != 1 else (price // 2, price - price // 2)
    for index, part in enumerate(parts):
        yield {
            "realty_id": realty_id,
            "user_id": int(invoice["user_id"]),
            "price": part,
            "invoice_deadline": invoice["deadline"],
            "created_at": f"{day.isoformat()} 12:{index:02d}:00",
        }


def events(invoices: dict[str, list[dict[str, str]]]) -> Iterator[tuple[str, Record]]:
    totals: dict[tuple[int, str], int] = defaultdict(int)
    day = FIRST_DAY
    while day <= LAST_DAY:
        for invoice in invoices[day.strftime("%Y-%m")]:
            realty_id = int(invoice["realty_id"])
            for field in ("day_kw", "night_kw"):
                totals[realty_id, field] += daily_share(int(invoice[field]), day)
            reading: Record = {
                "realty_id": realty_id,
                "user_id": int(invoice["user_id"]),
                "tariff_id": int(invoice["tariff_id"]),
                "gauge_id": int(invoice["gauge_id"]),
                "reading_date": day.isoformat(),
                "day_kw": totals[realty_id, "day_kw"],
                "night_kw": totals[realty_id, "night_kw"],
                "created_at": f"{day.isoformat()} 09:00:00",
            }
            topic = topic_for("gauges", realty_id)
            yield topic, reading
            if (realty_id * 37 + day.toordinal()) % 100 < 3:
                yield (
                    topic,
                    {
                        **reading,
                        "day_kw": totals[realty_id, "day_kw"] + 1,
                        "night_kw": totals[realty_id, "night_kw"] + 2,
                        "created_at": f"{day.isoformat()} 12:00:00",
                    },
                )
            if day.day == 1:
                for payment in payment_rows(invoice, day + timedelta(days=5)):
                    yield topic_for("payments", realty_id), payment
        day += timedelta(days=1)


class Publisher:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.producer = Producer(
            {
                "bootstrap.servers": (
                    f"{os.getenv('KAFKA_HOST', 'localhost')}:"
                    f"{os.getenv('KAFKA_PORT', '9092')}"
                ),
                "linger.ms": 20,
                "batch.num.messages": 10000,
                "queue.buffering.max.messages": 100000,
                "compression.type": "lz4",
                "enable.idempotence": True,
            }
        )

    def delivered(self, error: KafkaError | None, _message: Message) -> None:
        if error is not None:
            self.errors.append(str(error))
            STOP.set()

    def send(self, topic: str, record: Record) -> None:
        payload = json.dumps(record, separators=(",", ":")).encode()
        while not STOP.is_set():
            try:
                self.producer.produce(topic, value=payload, on_delivery=self.delivered)
                return
            except BufferError:
                self.producer.poll(0.1)

    def finish(self) -> None:
        remaining = self.producer.flush(30)
        if remaining or self.errors:
            raise RuntimeError(
                f"Kafka delivery failed: {remaining} pending; {self.errors[:3]}"
            )


def main() -> None:
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    publisher = Publisher()
    sent = 0
    for topic, record in events(invoices_by_month()):
        if STOP.is_set():
            break
        publisher.send(topic, record)
        sent += 1
        if sent % 1000 == 0:
            publisher.producer.poll(0)
    publisher.finish()
    print(f"Delivered {sent} readings and payments", flush=True)


if __name__ == "__main__":
    main()
