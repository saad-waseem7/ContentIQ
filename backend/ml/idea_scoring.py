import threading
from pathlib import Path
from typing import Optional

import lightgbm as lgb
import pandas as pd

import features.config as feat_cfg
import features.content_features as cf
from features.topics import match_topic, normalize_topic
from ml import config as ml_cfg
from ml.data_prep import prepare_model_matrix

MODEL_PATH = Path(__file__).resolve().parents[1] / "data" / "classifier.txt"


class ModelArtifactsNotFoundError(Exception):
    """The serving classifier is absent or incompatible."""


_classifier_cache = {}
_artifact_cache_lock = threading.Lock()


def clear_artifact_cache() -> None:
    with _artifact_cache_lock:
        _classifier_cache.clear()


def load_classifier() -> tuple[lgb.Booster, dict]:
    """Read the booster and its own ordered category levels as one snapshot."""
    try:
        with _artifact_cache_lock:
            stat = MODEL_PATH.stat()
            version = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            cached = _classifier_cache.get(MODEL_PATH)
            if cached and cached[0] == version:
                return cached[1]

            booster = lgb.Booster(model_file=str(MODEL_PATH))
            if booster.feature_name() != ml_cfg.CATEGORICAL_FEATURES + ml_cfg.NUMERIC_FEATURES:
                raise ValueError("Unexpected model features")
            if booster.params.get("objective") != "binary" or booster.pandas_categorical is None:
                raise ValueError("Expected a binary classifier with categorical metadata")
            levels = dict(zip(ml_cfg.CATEGORICAL_FEATURES, booster.pandas_categorical, strict=True))
            snapshot = (booster, levels)
            _classifier_cache[MODEL_PATH] = (version, snapshot)
            return snapshot
    except (OSError, ValueError, lgb.basic.LightGBMError) as exc:
        raise ModelArtifactsNotFoundError(
            "Classifier unavailable. Run scripts/train_model.py first."
        ) from exc


def _follower_tier(follower_count: Optional[float]) -> str:
    if follower_count is None or pd.isna(follower_count):
        return "unknown"
    return pd.cut([follower_count], bins=feat_cfg.FOLLOWER_BUCKETS, labels=feat_cfg.FOLLOWER_BUCKET_LABELS, right=False)[0]


def build_idea_feature_row(idea: dict, user_context: dict) -> pd.DataFrame:
    posted_at = user_context["planned_posted_at"]
    caption = idea["sample_caption"]

    best_hour = user_context.get("best_posting_hour")
    best_weekday = user_context.get("best_posting_weekday")
    posting_hour = best_hour if best_hour is not None else cf.posting_hour(posted_at)
    posting_day_of_week = best_weekday if best_weekday is not None else cf.posting_day_of_week(posted_at)
    is_weekend = posting_day_of_week >= 5

    row = {
        "content_type": idea["content_type"],
        "hook_type": idea["hook_type"],
        "platform": idea["platform"],
        "niche": user_context["niche"],
        "duration_bucket": cf.duration_bucket(idea.get("duration_sec")),
        "follower_tier": _follower_tier(user_context.get("follower_count")),
        "topic_tags": [idea["primary_topic_tag"]],
        "duration_sec": idea.get("duration_sec"),
        "caption_length_chars": cf.caption_length_chars(caption),
        "caption_length_words": cf.caption_length_words(caption),
        "hashtag_count": user_context.get("hashtag_count") if user_context.get("hashtag_count") is not None else 0,
        "emoji_count": cf.emoji_count(caption),
        "has_cta": cf.has_cta(caption),
        "posting_hour": posting_hour,
        "posting_day_of_week": posting_day_of_week,
        "is_weekend": is_weekend,
        "sentiment_score": cf.sentiment_score(caption),
        "follower_count": user_context.get("follower_count"),
        "days_since_last_post": user_context.get("days_since_last_post"),
        "is_first_post_for_user": user_context.get("is_first_post_for_user", False),
        "content_type_share_recent": user_context.get("content_type_share_recent"),
        "similarity_to_prior_winners": user_context.get("similarity_to_prior_winners"),
    }
    df = pd.DataFrame([row])
    for col in ml_cfg.NUMERIC_FEATURES:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def apply_known_category_levels(X: pd.DataFrame, category_levels: dict) -> pd.DataFrame:
    X = X.copy()
    for col, levels in category_levels.items():
        if col in X.columns:
            # Keep training category codes; unseen values become missing for the model.
            X[col] = pd.Categorical(X[col], categories=levels)
    return X


def resolve_topic(topic: str, category_levels: dict) -> str:
    """Maps a topic onto the exact level the model was trained on when they differ only in
    case, spaces or hyphens; otherwise returns it normalized (and it stays unknown)."""
    return match_topic(topic, category_levels.get("primary_topic_tag", [])) or normalize_topic(topic)


def score_idea(idea: dict, user_context: dict, snapshot: tuple) -> float:
    classifier, category_levels = snapshot
    idea = {**idea, "primary_topic_tag": resolve_topic(idea["primary_topic_tag"], category_levels)}
    raw_df = build_idea_feature_row(idea, user_context)
    X = apply_known_category_levels(prepare_model_matrix(raw_df), category_levels)
    return float(classifier.predict(X)[0])