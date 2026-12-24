from fastapi import APIRouter, Request

from energosbyt.database import rows
from energosbyt.errors import bad_parameter
from energosbyt.formatting import format_row
from energosbyt.routes.realty import require_realty
from energosbyt.validation import query_date

router = APIRouter(prefix="/realty/{realty_id}/readings", tags=["readings"])


@router.get("")
def list_readings(realty_id: int, request: Request) -> dict:
    start = query_date(request.query_params.get("date_from"), "date_from")
    end = query_date(request.query_params.get("date_to"), "date_to")
    if start > end:
        raise bad_parameter("date_from")
    require_realty(realty_id)
    readings = rows(
        "SELECT reading_date, user_id, tariff_id, gauge_id, day_kw, night_kw "
        "FROM fact_meter_readings_dist FINAL WHERE realty_id = {id:UInt64} "
        "AND reading_date BETWEEN {start:Date} AND {end:Date} "
        "ORDER BY reading_date",
        {"id": realty_id, "start": start, "end": end},
    )
    return {
        "readings": [format_row(reading) for reading in readings],
        "count": len(readings),
    }
