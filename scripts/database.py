"""Manage the ClickHouse cluster schema, CSV loading and Kafka consumers."""

import argparse
import base64
import http.client
import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
DATA_TABLES = (
    "dim_realty",
    "dim_gauges",
    "dim_tariffs",
    "dim_users",
    "fact_gauge_bindings",
    "fact_invoice",
)
TABLES = (
    *DATA_TABLES,
    "fact_meter_readings",
    "fact_payments",
    "mart_billing",
    "bad_payments",
)
DATABASE = os.getenv("CLICKHOUSE_DATABASE", "energosbyt")
COMPOSE = ("docker", "compose", "--env-file", ".env.local")
USER = os.getenv("CLICKHOUSE_USER", "default")
PASSWORD = os.getenv("CLICKHOUSE_PASSWORD", "")
DEMO_PAYMENT = {
    "realty_id": 999991,
    "user_id": 1,
    "price": 12345,
    "invoice_deadline": "2023-12-10",
    "created_at": "2023-12-15 12:34:56",
}


@dataclass(frozen=True)
class Stream:
    source: str
    topic: str
    target: str
    columns: str


STREAMS = (
    Stream(
        "gauge_readings",
        "gauges",
        "meter_readings",
        "realty_id UInt64, user_id UInt64, tariff_id UInt64, gauge_id UInt64, "
        "reading_date Date, day_kw UInt32, night_kw UInt32, created_at DateTime",
    ),
    Stream(
        "payments",
        "payments",
        "payments",
        "realty_id UInt64, user_id UInt64, price UInt64, "
        "invoice_deadline Date, created_at DateTime",
    ),
)


def execute(sql: str, csv_path: Path | None = None) -> None:
    connection = http.client.HTTPConnection(
        os.getenv("CLICKHOUSE_HOST", "localhost"),
        int(os.getenv("CLICKHOUSE_HTTP_PORT", "8123")),
        timeout=180,
    )
    credentials = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    headers = {"Authorization": f"Basic {credentials}"}
    try:
        path = "/?" + urlencode({"query": sql})
        if csv_path is None:
            connection.request("POST", path, headers=headers)
        else:
            headers["Content-Length"] = str(csv_path.stat().st_size)
            connection.putrequest("POST", path)
            for name, value in headers.items():
                connection.putheader(name, value)
            connection.endheaders()
            with csv_path.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    connection.send(chunk)
        response = connection.getresponse()
        message = response.read().decode()
        if response.status != 200:
            raise RuntimeError(f"ClickHouse rejected {sql!r}: {message}")
    finally:
        connection.close()


def compose(*args: str, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        (*COMPOSE, *args),
        cwd=ROOT,
        check=True,
        text=True,
        capture_output=capture,
    )


def clickhouse(node: int, sql: str) -> None:
    compose(
        "exec",
        "-T",
        f"energosbyt_ch{node}",
        "clickhouse-client",
        "--user",
        USER,
        "--password",
        PASSWORD,
        "--query",
        sql,
    )


def kafka(tool: str, *args: str, capture: bool = False) -> subprocess.CompletedProcess:
    return compose(
        "exec",
        "-T",
        "energosbyt_kafka",
        tool,
        "--bootstrap-server",
        "localhost:9092",
        *args,
        capture=capture,
    )


def create() -> None:
    statements = (ROOT / "sql" / "schema.sql").read_text(encoding="utf-8")
    for statement in statements.split(";"):
        if statement.strip():
            execute(statement.strip())


def kafka_schema() -> None:
    for shard in range(1, 4):
        for stream in STREAMS:
            kafka(
                "kafka-topics",
                "--create",
                "--if-not-exists",
                "--topic",
                f"{stream.topic}_shard{shard}",
                "--partitions",
                "1",
                "--replication-factor",
                "1",
            )
            source = f"{DATABASE}.kafka_{stream.source}_shard{shard}"
            node = 2 * shard - 1
            clickhouse(
                node,
                f"CREATE TABLE IF NOT EXISTS {source} ({stream.columns}) "
                "ENGINE = Kafka SETTINGS "
                "kafka_broker_list = 'energosbyt_kafka:9092', "
                f"kafka_topic_list = '{stream.topic}_shard{shard}', "
                f"kafka_group_name = 'clickhouse_{stream.topic}_shard{shard}', "
                "kafka_format = 'JSONEachRow', kafka_num_consumers = 1, "
                "kafka_max_block_size = 10000, kafka_poll_max_batch_size = 1000, "
                "kafka_flush_interval_ms = 500",
            )
            clickhouse(
                node,
                f"CREATE MATERIALIZED VIEW IF NOT EXISTS {DATABASE}."
                f"mv_kafka_to_{stream.target}_shard{shard} "
                f"TO {DATABASE}.fact_{stream.target} AS SELECT * FROM {source}",
            )


def load() -> None:
    for table in DATA_TABLES:
        path = ROOT / "data" / f"{table}.csv"
        if not path.is_file():
            raise FileNotFoundError(f"Run 'make gen' first: {path} is missing")
    for table in DATA_TABLES:
        execute(f"TRUNCATE TABLE {DATABASE}.{table} ON CLUSTER energosbyt")
    # Finish every replicated truncate before new CSV blocks are inserted.
    for node in range(1, 7):
        for table in DATA_TABLES:
            clickhouse(node, f"SYSTEM SYNC REPLICA {DATABASE}.{table}")
    for table in DATA_TABLES:
        execute(
            f"INSERT INTO {DATABASE}.{table}_dist "
            "SETTINGS insert_distributed_sync = 1, insert_deduplicate = 0 "
            "FORMAT CSVWithNames",
            ROOT / "data" / f"{table}.csv",
        )
        print(f"Loaded {table}", flush=True)
    for node in range(1, 7):
        for table in DATA_TABLES:
            clickhouse(node, f"SYSTEM SYNC REPLICA {DATABASE}.{table}")


def drop_tables() -> None:
    for shard in range(1, 4):
        for stream in STREAMS:
            node = 2 * shard - 1
            clickhouse(
                node,
                f"DROP VIEW IF EXISTS {DATABASE}."
                f"mv_kafka_to_{stream.target}_shard{shard}",
            )
            clickhouse(
                node,
                f"DROP TABLE IF EXISTS {DATABASE}."
                f"kafka_{stream.source}_shard{shard} SYNC",
            )
    for table in reversed(TABLES):
        execute(
            f"DROP TABLE IF EXISTS {DATABASE}.{table}_dist ON CLUSTER energosbyt SYNC"
        )
        execute(f"DROP TABLE IF EXISTS {DATABASE}.{table} ON CLUSTER energosbyt SYNC")
    execute(f"DROP DATABASE IF EXISTS {DATABASE} ON CLUSTER energosbyt SYNC")


def clean_keeper() -> None:
    keeper = (
        "exec",
        "-T",
        "energosbyt_ch1",
        "clickhouse",
        "keeper-client",
        "--host",
        "energosbyt_keeper1",
        "--port",
        "9181",
        "--no-confirmation",
    )
    for path in ("/clickhouse/tables",):
        exists = compose(*keeper, "--query", f"exists {path}", capture=True)
        if exists.stdout.strip() == "1":
            compose(*keeper, "--query", f"rmr {path} 100000")
    queue = "/clickhouse/task_queue/ddl"
    # Keep the queue parent: its sequence counter must not move backwards.
    jobs = compose(*keeper, "--query", f"ls {queue}", capture=True).stdout.split()
    for job in jobs:
        if job.startswith("query-"):
            compose(*keeper, "--query", f"rmr {queue}/{job} 100000")


def clean_kafka() -> None:
    groups = set(
        kafka(
            "kafka-consumer-groups",
            "--list",
            capture=True,
        ).stdout.splitlines()
    )
    groups &= {
        f"clickhouse_{stream.topic}_shard{shard}"
        for shard in range(1, 4)
        for stream in STREAMS
    }
    deadline = time.monotonic() + 90
    while True:
        state = kafka(
            "kafka-consumer-groups",
            "--describe",
            "--all-groups",
            "--state",
            capture=True,
        ).stdout
        active = [
            fields[0]
            for line in state.splitlines()
            if (fields := line.split())
            and fields[0] in groups
            and fields[-1].isdigit()
            and int(fields[-1]) > 0
        ]
        if not active:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Kafka consumers have not stopped: {active}")
        time.sleep(2)
    for shard in range(1, 4):
        for stream in STREAMS:
            group = f"clickhouse_{stream.topic}_shard{shard}"
            if group in groups:
                kafka(
                    "kafka-consumer-groups",
                    "--delete",
                    "--group",
                    group,
                )
            kafka(
                "kafka-topics",
                "--delete",
                "--if-exists",
                "--topic",
                f"{stream.topic}_shard{shard}",
            )
    remaining = (
        set(
            kafka(
                "kafka-consumer-groups",
                "--list",
                capture=True,
            ).stdout.splitlines()
        )
        & groups
    )
    if remaining:
        raise RuntimeError(f"Kafka groups were not removed: {sorted(remaining)}")


def drop() -> None:
    drop_tables()
    clean_keeper()
    clean_kafka()


def demo_orphan() -> None:
    shard = (DEMO_PAYMENT["realty_id"] - 1) % 3 + 1
    subprocess.run(
        (
            *COMPOSE,
            "exec",
            "-T",
            "energosbyt_kafka",
            "kafka-console-producer",
            "--bootstrap-server",
            "localhost:9092",
            "--topic",
            f"payments_shard{shard}",
        ),
        cwd=ROOT,
        input=json.dumps(DEMO_PAYMENT) + "\n",
        text=True,
        check=True,
    )


def demo_fix() -> None:
    predicate = (
        "realty_id = 999991 AND user_id = 1 AND price = 12345 "
        "AND invoice_deadline = '2023-12-10' "
        "AND created_at = '2023-12-15 12:34:56'"
    )
    for table in ("fact_payments", "bad_payments"):
        for node in (1, 3, 5):
            clickhouse(
                node,
                f"ALTER TABLE {DATABASE}.{table} DELETE WHERE {predicate} "
                "SETTINGS mutations_sync = 2",
            )


def main() -> None:
    commands = {
        "create": create,
        "kafka-schema": kafka_schema,
        "load": load,
        "drop": drop,
        "demo-orphan": demo_orphan,
        "demo-fix": demo_fix,
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=commands)
    commands[parser.parse_args().command]()


if __name__ == "__main__":
    main()
