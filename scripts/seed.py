import argparse
import csv
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import ContentPillar, Product, Topic
from app.db.session import SessionLocal, engine

DEFAULT_DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "seed"


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def seed_database(database_engine: Engine, data_dir: Path = DEFAULT_DATA_DIR) -> dict[str, int]:
    pillars = _read_csv(data_dir / "content_pillars.csv")
    products = _read_csv(data_dir / "products.csv")
    topics = _read_csv(data_dir / "topics.csv")

    with Session(database_engine) as session, session.begin():
        pillars_by_name: dict[str, ContentPillar] = {}
        for row in pillars:
            pillar = session.get(ContentPillar, _slug(row["pillar"]))
            if pillar is None:
                pillar = ContentPillar(id=_slug(row["pillar"]), name=row["pillar"])
                session.add(pillar)
            pillar.name = row["pillar"]
            pillar.description = row["description"]
            pillar.share_of_posts = Decimal(row["share_of_posts"].rstrip("%"))
            pillar.channels[:] = [
                channel.strip()
                for channel in row["best_channels"].split(";")
                if channel.strip()
            ]
            pillars_by_name[pillar.name] = pillar

        for row in products:
            product = session.get(Product, row["sku"])
            if product is None:
                product = Product(sku=row["sku"], name=row["name"])
                session.add(product)
            product.name = row["name"]
            product.price_inr = Decimal(row["price_inr"])
            product.pack_size = row["pack_size"]
            product.key_facts = [fact.strip() for fact in row["key_facts"].split(";")]
            product.sweetened_with = row["sweetened_with"]

        for row in topics:
            pillar = pillars_by_name.get(row["pillar"])
            if pillar is None:
                raise ValueError(f"Topic {row['topic_id']} references unknown pillar {row['pillar']!r}")
            topic = session.get(Topic, row["topic_id"])
            if topic is None:
                topic = Topic(id=row["topic_id"], title=row["topic"], source="seed")
                session.add(topic)
            topic.title = row["topic"]
            topic.pillar = pillar
            topic.source = "seed"

    with Session(database_engine) as session:
        return {
            "pillars": session.scalar(select(func.count()).select_from(ContentPillar)) or 0,
            "topics": session.scalar(select(func.count()).select_from(Topic)) or 0,
            "products": session.scalar(select(func.count()).select_from(Product)) or 0,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Idempotently load the Track 01 seed data.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    args = parser.parse_args()

    counts = seed_database(engine, args.data_dir)
    print(
        "Seed complete: "
        + ", ".join(f"{name}={count}" for name, count in counts.items())
    )


if __name__ == "__main__":
    main()
