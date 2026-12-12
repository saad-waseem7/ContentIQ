import uuid
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from app import models, schemas
from sqlalchemy import update

def get_or_create_user(db: Session, user_in: schemas.UserIngest) -> models.User:
    user_id = user_in.id or uuid.uuid4()
    statement = pg_insert(models.User).values(id=user_id, niche=user_in.niche, goal=user_in.goal)
    db.execute(statement.on_conflict_do_nothing(index_elements=["id"]))
    return db.get(models.User, user_id)


def get_or_create_channel(db: Session, channel_in: schemas.ChannelIngest) -> models.Channel:
    if channel_in.id is not None:
        existing = db.get(models.Channel, channel_in.id)
        if existing is not None:
            return existing
    if db.get(models.User, channel_in.user_id) is None:
        raise ValueError(f"user_id {channel_in.user_id} does not exist")
    channel_id = channel_in.id or uuid.uuid4()
    statement = pg_insert(models.Channel).values(
        id=channel_id,
        user_id=channel_in.user_id,
        platform=channel_in.platform,
        handle=channel_in.handle,
        follower_count=channel_in.follower_count,
    )
    db.execute(statement.on_conflict_do_nothing(index_elements=["id"]))
    return db.get(models.Channel, channel_id)


class DuplicateContentError(Exception):
    """A content row with this id already exists. Ingest creates content and never overwrites it."""


def create_content_with_metrics(db: Session, content_in: schemas.ContentIngest) -> tuple[models.Content, int]:
    if db.get(models.Channel, content_in.channel_id) is None:
        raise ValueError(f"channel_id {content_in.channel_id} does not exist")
    statement = pg_insert(models.Content).values(
        **content_in.model_dump(exclude={"metrics", "id"}), id=content_in.id or uuid.uuid4()
    )
    inserted = db.scalar(statement.on_conflict_do_nothing(index_elements=["id"]).returning(models.Content))
    if inserted is None:
        raise DuplicateContentError(f"content {content_in.id} already exists")

    metrics_created = 0
    for m in content_in.metrics:
        db.add(models.Metric(id=uuid.uuid4(), content_id=inserted.id, **m.model_dump(exclude={"captured_at"}), captured_at=m.captured_at))
        metrics_created += 1
    db.flush()

    return inserted, metrics_created

def upsert_user_baseline(
    db: Session,
    user_id: uuid.UUID,
    platform: str,
    content_type: str,
    rolling_median_perf: float,
    p25: float,
    p75: float,
) -> None:
    stmt = pg_insert(models.UserBaseline).values(
        user_id=user_id,
        platform=platform,
        content_type=content_type,
        rolling_median_perf=rolling_median_perf,
        p25=p25,
        p75=p75,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "platform", "content_type"],
        set_={
            "rolling_median_perf": stmt.excluded.rolling_median_perf,
            "p25": stmt.excluded.p25,
            "p75": stmt.excluded.p75,
            "updated_at": func.now(),
        },
    )
    db.execute(stmt)


def bulk_update_content_embeddings(db: Session, id_to_embedding: dict[uuid.UUID, list[float]]) -> None:
    for content_id, embedding in id_to_embedding.items():
        db.execute(
            update(models.Content).where(models.Content.id == content_id).values(caption_embedding=embedding)
        )    