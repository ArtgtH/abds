from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from clickhouse_connect.driver.client import Client

MONTH_INVOICES = "toStartOfMonth(subtractMonths(deadline, 1)) = {month:Date}"
MONTH_PAYMENTS = "toStartOfMonth(subtractMonths(invoice_deadline, 1)) = {month:Date}"
ORPHAN_PAYMENTS = f"""
    SELECT realty_id, user_id, price, invoice_deadline, created_at
    FROM fact_payments_dist
    WHERE {MONTH_PAYMENTS}
      AND (realty_id, invoice_deadline) GLOBAL NOT IN (
          SELECT realty_id, deadline FROM fact_invoice_dist
          WHERE {MONTH_INVOICES}
      )
"""

REFRESH = f"""
    INSERT INTO mart_billing_dist
        (billing_month, realty_id, address, charged, paid, debt)
    SETTINGS insert_distributed_sync = 1, insert_quorum = 2
    SELECT {{month:Date}}, i.realty_id, r.address,
           sum(i.invoice_amount), sum(ifNull(p.payment_amount, 0)),
           toInt64(sum(i.invoice_amount)) - toInt64(sum(ifNull(p.payment_amount, 0)))
    FROM (
        SELECT realty_id, deadline, sum(price) AS invoice_amount
        FROM fact_invoice_dist WHERE {MONTH_INVOICES}
        GROUP BY realty_id, deadline
    ) AS i
    GLOBAL LEFT JOIN (
        SELECT realty_id, invoice_deadline, sum(price) AS payment_amount
        FROM fact_payments_dist WHERE {MONTH_PAYMENTS}
        GROUP BY realty_id, invoice_deadline
    ) AS p ON i.realty_id = p.realty_id AND i.deadline = p.invoice_deadline
    GLOBAL LEFT JOIN dim_realty_dist AS r ON r.id = i.realty_id
    GROUP BY i.realty_id, r.address
"""

QUARANTINE = f"""
    INSERT INTO bad_payments_dist
        (realty_id, user_id, price, invoice_deadline, created_at, quarantined_at)
    SETTINGS insert_distributed_sync = 1, insert_quorum = 2
    SELECT realty_id, user_id, price, invoice_deadline, created_at, now()
    FROM ({ORPHAN_PAYMENTS})
    WHERE (realty_id, user_id, price, invoice_deadline, created_at) GLOBAL NOT IN (
        SELECT realty_id, user_id, price, invoice_deadline, created_at
        FROM bad_payments_dist WHERE {MONTH_PAYMENTS}
    )
"""


def refresh_month(client: Client, month: date) -> None:
    if month.day != 1:
        raise ValueError("The billing month must start on its first day")
    client.command(
        "ALTER TABLE mart_billing ON CLUSTER energosbyt "
        "DROP PARTITION {partition:UInt32} SETTINGS alter_sync = 2",
        parameters={"partition": month.year * 100 + month.month},
    )
    client.command(REFRESH, parameters={"month": month})


def check_totals(expected: tuple[int, int], actual: tuple[int, int]) -> None:
    if expected != actual:
        raise ValueError(
            "Billing validation failed: "
            f"invoice_rows={expected[0]}, mart_rows={actual[0]}, "
            f"invoice_charged={expected[1]}, mart_charged={actual[1]}"
        )


def validate_month(client: Client, month: date) -> dict[str, int | str]:
    parameters = {"month": month}
    expected = client.query(
        f"SELECT count(), sum(price) FROM fact_invoice_dist WHERE {MONTH_INVOICES}",
        parameters=parameters,
    ).result_rows[0]
    actual = client.query(
        "SELECT count(), sum(charged), sum(paid) FROM mart_billing_dist "
        "WHERE billing_month = {month:Date}",
        parameters=parameters,
    ).result_rows[0]
    check_totals(tuple(expected), tuple(actual[:2]))
    orphans = client.query(
        f"SELECT count() FROM ({ORPHAN_PAYMENTS})",
        parameters=parameters,
    ).result_rows[0][0]
    return {
        "month": month.isoformat(),
        "charged": actual[1],
        "paid": actual[2],
        "orphans": orphans,
    }


def quarantine_payments(client: Client, month: date) -> None:
    client.command(QUARANTINE, parameters={"month": month})
