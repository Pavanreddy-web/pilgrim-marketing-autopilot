from collections.abc import Generator

from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.providers.llm import HTTPXLLMProvider
from app.services.generation import GenerationService


def get_db_session() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def get_generation_service() -> GenerationService:
    return GenerationService(HTTPXLLMProvider())
