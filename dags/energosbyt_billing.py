from contextlib import closing
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import clickhouse_connect
from airflow.exceptions import AirflowException
from airflow.sdk import dag, get_current_context, task
from airflow.sdk.bases.hook import BaseHook

from energosbyt.billing import quarantine_payments, refresh_month, validate_month


def ch_client():
    connection = BaseHook.get_connection("energosbyt_ch")
    if not connection.host or not connection.port or not connection.schema:
        raise AirflowException(
            "Connection energosbyt_ch requires host, port and schema"
        )
    return clickhouse_connect.get_client(
        host=connection.host,
        port=connection.port,
        username=connection.login,
        password=connection.password or "",
        database=connection.schema,
    )


@dag(
    dag_id="energosbyt_billing",
    schedule="0 3 11 * *",
    start_date=datetime(2023, 11, 1, tzinfo=ZoneInfo("Europe/Moscow")),
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=False,
    default_args={"retries": 2, "retry_delay": timedelta(seconds=15)},
)
def energosbyt_billing():
    @task
    def refresh_billing_month() -> str:
        interval = get_current_context()["data_interval_start"]
        month = interval.date().replace(day=1)
        with closing(ch_client()) as client:
            refresh_month(client, month)
        return month.isoformat()

    @task
    def validate_billing(month: str) -> dict:
        with closing(ch_client()) as client:
            try:
                return validate_month(client, date.fromisoformat(month))
            except ValueError as error:
                raise AirflowException(str(error)) from error

    @task.branch
    def pick_path(report: dict) -> str:
        return "quarantine" if report["orphans"] else "publish"

    @task
    def quarantine(report: dict) -> dict:
        with closing(ch_client()) as client:
            quarantine_payments(client, date.fromisoformat(report["month"]))
        print(f"Платежи-сироты помещены в карантин: {report}")
        return report

    @task
    def publish(report: dict) -> dict:
        print(f"Витрина месяца {report['month']} опубликована: {report}")
        return report

    @task(trigger_rule="none_failed_min_one_success")
    def summary() -> None:
        instance = get_current_context()["ti"]
        reports = instance.xcom_pull(task_ids=["quarantine", "publish"])
        report = next((value for value in reports if value is not None), None)
        if report is None:
            raise AirflowException("Neither billing branch returned its report")
        print(f"Сводка месяца: {report}")

    month = refresh_billing_month()
    report = validate_billing(month)
    path = pick_path(report)
    branches = [quarantine(report), publish(report)]
    path >> branches
    branches >> summary()


energosbyt_billing()
