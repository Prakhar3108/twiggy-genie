"""Create the tables and load the Twiggy dataset. Safe to run on every start."""
import json
from pathlib import Path

from sqlalchemy import func, select

from .db import Base, engine, session_scope
from .models import Dish, Restaurant

DATA = Path(__file__).resolve().parent.parent / "data"


def load_json(name: str) -> list[dict]:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def init_db() -> None:
    Base.metadata.create_all(engine)
    with session_scope() as db:
        if db.scalar(select(func.count()).select_from(Dish)):
            return
        db.bulk_insert_mappings(Restaurant, load_json("restaurants.json"))
        db.flush()
        db.bulk_insert_mappings(Dish, load_json("dishes.json"))


if __name__ == "__main__":
    init_db()
    print("Database ready.")
