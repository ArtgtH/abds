from fastapi import APIRouter

from energosbyt.database import one
from energosbyt.errors import not_found

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/{user_id}")
def get_user(user_id: int) -> dict:
    user = one(
        "SELECT id, fio, phone, phone_prev FROM dim_users_dist FINAL "
        "WHERE id = {id:UInt64} LIMIT 1",
        {"id": user_id},
    )
    if user is None:
        raise not_found()
    return user
