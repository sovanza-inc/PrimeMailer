import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./data/prime_emails.db")

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {},
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    from src.core.models import (
        Workspace, EmailAccount, Lead, Campaign, CampaignStep,
        EmailLog, TrackingEvent, Suppression
    )
    Base.metadata.create_all(bind=engine)
    _ensure_default_workspace()


def _ensure_default_workspace():
    """Create a 'default' workspace if none exists."""
    from src.core.models import Workspace
    db = SessionLocal()
    try:
        if not db.query(Workspace).first():
            db.add(Workspace(
                name="Default",
                slug="default",
                description="Default workspace",
                is_default=True,
            ))
            db.commit()
    finally:
        db.close()
