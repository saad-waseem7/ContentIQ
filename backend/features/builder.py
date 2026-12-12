"""Build feature rows from content posts with metric data.

History-derived features and labels use strictly earlier posts. The current
post's metrics supply its performance outcome.

Database loading is separate from ``compute_feature_table`` so leakage tests
can exercise the feature logic without a live database.
"""
import uuid

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
import features.content_features as cf
import features.config as cfg
from features.common import compute_performance_raw


def _load_raw_data(db: Session) -> pd.DataFrame:
    content_rows = db.execute(
        select(
            models.Content.id.label("content_id"),
            models.Content.content_type,
            models.Content.title,
            models.Content.caption,
            models.Content.hashtags,
            models.Content.topic_tags,
            models.Content.hook_type,
            models.Content.duration_sec,
            models.Content.posted_at,
            models.Channel.user_id,
            models.Channel.platform,
            models.Channel.follower_count,
            models.User.niche,
        )
        .join(models.Channel, models.Content.channel_id == models.Channel.id)
        .join(models.User, models.Channel.user_id == models.User.id)
    ).all()
    content_df = pd.DataFrame(content_rows, columns=[
        "content_id", "content_type", "title", "caption", "hashtags", "topic_tags", "hook_type",
        "duration_sec", "posted_at", "user_id", "platform", "follower_count", "niche",
    ])
    metric_rows = db.execute(
        select(
            models.Metric.content_id, models.Metric.captured_at,
            models.Metric.likes, models.Metric.comments, models.Metric.shares,
            models.Metric.saves, models.Metric.reach,
        )
    ).all()
    metrics_df = pd.DataFrame(metric_rows, columns=[
        "content_id", "captured_at", "likes", "comments", "shares", "saves", "reach",
    ])
    metrics_df = metrics_df.sort_values("captured_at").groupby("content_id", as_index=False).tail(1)

    return content_df.merge(metrics_df, on="content_id", how="inner")


def _load_embeddings(db: Session) -> dict[uuid.UUID, np.ndarray]:
    rows = db.execute(
        select(models.Content.id, models.Content.caption_embedding)
        .where(models.Content.caption_embedding.is_not(None))
    ).all()
    return {content_id: np.array(vec, dtype=float) for content_id, vec in rows}


def _compute_expanding_group_stats(df: pd.DataFrame) -> pd.DataFrame:
    """Compute each post's baseline within its group using only earlier posts.

    The current post is added to history only after its score and label are set.
    """
    df = df.sort_values(["user_id", "platform", "content_type", "posted_at"]).reset_index(drop=True)

    z_scores = pd.Series(index=df.index, dtype=float)
    labels = pd.Series(index=df.index, dtype=object)
    has_history = pd.Series(index=df.index, dtype=bool)
    n_prior = pd.Series(0, index=df.index, dtype=int)

    for _, group in df.groupby(["user_id", "platform", "content_type"], sort=False):
        prior = []
        for idx, row in group.iterrows():
            posted_at = row["posted_at"]
            history = [score for posted, captured, score in prior
                       if posted < posted_at and captured <= posted_at]
            n_prior[idx] = len(history)
            if len(history) >= cfg.MIN_GROUP_SIZE_FOR_ZSCORE:
                mean = np.mean(history)
                std = np.std(history, ddof=1)
                p75 = np.percentile(history, 75)
                z_scores[idx] = (row["performance_raw"] - mean) / std if std > 0 else 0.0
                labels[idx] = bool(row["performance_raw"] > p75)
                has_history[idx] = True
            else:
                z_scores[idx] = np.nan
                labels[idx] = np.nan
                has_history[idx] = False
            prior.append((row["posted_at"], row["captured_at"], row["performance_raw"]))

    df["performance_z"] = z_scores
    df["label_overperformer"] = labels
    df["has_sufficient_group_history"] = has_history
    df["n_prior_in_group"] = n_prior
    return df


def _compute_user_context_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute cadence and recent-format features from each user's earlier posts.

    These span platforms and formats because they describe overall posting behavior.
    """
    df = df.sort_values(["user_id", "posted_at", "content_id"]).reset_index(drop=True)

    days_since_last = pd.Series(index=df.index, dtype=float)
    is_first_post = pd.Series(index=df.index, dtype=bool)
    content_type_share = pd.Series(index=df.index, dtype=float)

    for _, group in df.groupby("user_id", sort=False):
        recent_types: list[str] = []
        prev_posted_at = None
        for posted_at, simultaneous in group.groupby("posted_at", sort=False):
            window = recent_types[-cfg.RECENT_POSTS_WINDOW:]
            for idx, row in simultaneous.iterrows():
                is_first_post[idx] = prev_posted_at is None
                if prev_posted_at is not None:
                    days_since_last[idx] = (posted_at - prev_posted_at).total_seconds() / 86400
                if window:
                    content_type_share[idx] = window.count(row["content_type"]) / len(window)
            recent_types.extend(simultaneous["content_type"])
            prev_posted_at = posted_at

    df["days_since_last_post"] = days_since_last
    df["is_first_post_for_user"] = is_first_post
    df["content_type_share_recent"] = content_type_share
    return df


def _compute_semantic_similarity_feature(df: pd.DataFrame, embeddings: dict) -> pd.DataFrame:
    """Compare each embedding with its user's centroid of strictly prior overperforming posts."""
    df = df.sort_values(["user_id", "posted_at", "content_id"]).reset_index(drop=True)
    similarity = pd.Series(index=df.index, dtype=float)

    for _, group in df.groupby("user_id", sort=False):
        prior_winners = []
        for idx, row in group.iterrows():
            own_vec = embeddings.get(row["content_id"])
            posted_at = row["posted_at"]
            available = [vec for posted, captured, vec in prior_winners
                         if posted < posted_at and captured <= posted_at]
            if own_vec is not None and available:
                centroid = np.mean(available, axis=0)
                c_norm, o_norm = np.linalg.norm(centroid), np.linalg.norm(own_vec)
                similarity[idx] = float(np.dot(own_vec, centroid) / (c_norm * o_norm)) if c_norm > 0 and o_norm > 0 else np.nan
            else:
                similarity[idx] = np.nan

            if own_vec is not None and row.get("label_overperformer") is True:
                prior_winners.append((row["posted_at"], row["captured_at"], own_vec))

    df["similarity_to_prior_winners"] = similarity
    return df


def _apply_content_features(df: pd.DataFrame) -> pd.DataFrame:
    df["caption_length_chars"] = df["caption"].apply(cf.caption_length_chars)
    df["caption_length_words"] = df["caption"].apply(cf.caption_length_words)
    df["hashtag_count"] = df["hashtags"].apply(cf.hashtag_count)
    df["emoji_count"] = df["caption"].apply(cf.emoji_count)
    df["has_cta"] = df["caption"].apply(cf.has_cta)
    df["duration_bucket"] = df["duration_sec"].apply(cf.duration_bucket)
    df["posting_hour"] = df["posted_at"].apply(cf.posting_hour)
    df["posting_day_of_week"] = df["posted_at"].apply(cf.posting_day_of_week)
    df["is_weekend"] = df["posted_at"].apply(cf.is_weekend)
    df["sentiment_score"] = df["caption"].apply(cf.sentiment_score)
    df["follower_tier"] = df["follower_count"].apply(
        lambda x: pd.cut([x], bins=cfg.FOLLOWER_BUCKETS, labels=cfg.FOLLOWER_BUCKET_LABELS, right=False)[0]
        if pd.notna(x) else "unknown"
    )
    return df


def compute_feature_table(raw_df: pd.DataFrame, embeddings: dict) -> pd.DataFrame:
    """Build features from supplied rows and embeddings without database access."""
    df = raw_df.copy()
    df = compute_performance_raw(df)
    df = _compute_expanding_group_stats(df)
    df = _compute_user_context_features(df)
    df = _compute_semantic_similarity_feature(df, embeddings)
    df = _apply_content_features(df)
    return df


def build_feature_table(db: Session) -> pd.DataFrame:
    raw_df = _load_raw_data(db)
    embeddings = _load_embeddings(db)
    return compute_feature_table(raw_df, embeddings)