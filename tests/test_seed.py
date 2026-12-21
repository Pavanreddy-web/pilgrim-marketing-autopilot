from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import ContentPillar, Product, Topic
from scripts.seed import seed_database


def test_seed_is_idempotent_and_preserves_catalog_relations() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    seed_dir = Path(__file__).resolve().parents[1] / "data" / "seed"

    first_counts = seed_database(engine, seed_dir)
    second_counts = seed_database(engine, seed_dir)

    assert first_counts == second_counts == {
        "pillars": 5,
        "topics": 30,
        "products": 8,
    }
    with Session(engine) as session:
        topic = session.scalar(select(Topic).where(Topic.id == "T01"))
        product = session.get(Product, "MM-BCK-03")
        pillar_count = len(session.scalars(select(ContentPillar)).all())

        assert topic is not None
        assert topic.pillar.name == "Millet 101"
        assert product is not None
        assert product.price_inr == 179
        assert product.sweetened_with == "jaggery"
        assert pillar_count == 5

    engine.dispose()
