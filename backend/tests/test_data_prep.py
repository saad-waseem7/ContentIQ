import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

import uuid
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from ml import config as cfg
from ml.data_prep import prepare_model_matrix, temporal_train_test_split


def _make_row(user_id, days_offset, **overrides):
    base = {
        "content_id": uuid.uuid4(),
        "user_id": user_id,
        "niche": "fitness",
        "platform": "instagram",
        "content_type": "carousel",
        "hook_type": "story",
        "duration_bucket": "not_applicable",
        "follower_tier": "under_5k",
        "duration_sec": None,
        "caption_length_chars": 50,
        "caption_length_words": 10,
        "hashtag_count": 2,
        "emoji_count": 1,
        "has_cta": False,
        "posting_hour": 10,
        "posting_day_of_week": 1,
        "is_weekend": False,
        "sentiment_score": 0.0,
        "follower_count": 1000,
        "days_since_last_post": 1.0,
        "is_first_post_for_user": False,
        "content_type_share_recent": 0.5,
        "similarity_to_prior_winners": 0.1,
        "topic_tags": ["transformation"],
        "posted_at": datetime(2026, 1, 1, tzinfo=timezone.utc)
        + timedelta(days=days_offset),
        "performance_z": 0.0,
        "label_overperformer": False,
    }
    base.update(overrides)
    return base


def test_split_keeps_test_rows_strictly_later_than_train_rows_per_user():
    user_id = uuid.uuid4()
    df = pd.DataFrame([_make_row(user_id, i) for i in range(10)])

    train, test = temporal_train_test_split(df)
    assert (
        train[train["user_id"] == user_id]["posted_at"].max()
        < test[test["user_id"] == user_id]["posted_at"].min()
    )


def test_prepare_model_matrix_excludes_leakage_columns():
    df = pd.DataFrame([_make_row(uuid.uuid4(), 0)])
    X = prepare_model_matrix(df)
    for leaked_col in cfg.LEAKAGE_EXCLUDED_COLUMNS:
        assert leaked_col not in X.columns


def test_temporal_split_excludes_pending_labels_and_test_only_categories():
    from ml.data_prep import split_model_matrices

    user = uuid.uuid4()
    df = pd.DataFrame([_make_row(user, i) for i in (0, 1, 2, 3, 3)])
    df["captured_at"] = df.posted_at + timedelta(days=2)
    df.loc[4, "niche"] = "held_out"
    train, test = temporal_train_test_split(df)
    assert train.index.tolist() == [0, 1]
    assert test.index.tolist() == [3, 4]
    train_x, test_x = split_model_matrices(train, test)
    assert train_x.niche.cat.categories.tolist() == ["fitness"]
    assert pd.isna(test_x.loc[4, "niche"])
    assert train_x.duration_sec.dtype.kind == "f"


@pytest.mark.parametrize("positive_rows, message", [
    ([8], "Training requires both"),
    ([1], "ROC-AUC requires both"),
    ([1, 8], "tracking unavailable"),
])
def test_failed_training_preserves_served_model(tmp_path, monkeypatch, positive_rows, message):
    from scripts import train_model

    rows = [_make_row("creator", i, content_id=str(i), label_overperformer=i in positive_rows)
            for i in range(10)]
    source = tmp_path / "features.parquet"
    pd.DataFrame(rows).to_parquet(source)
    model = tmp_path / "classifier.txt"
    model.write_bytes(b"previous")
    monkeypatch.setattr(train_model, "FEATURES_PATH", source)
    monkeypatch.setattr(train_model, "MODEL_ARTIFACT_PATH", model)

    def unavailable(name):
        raise RuntimeError("tracking unavailable")

    monkeypatch.setattr(train_model.mlflow, "set_tracking_uri", lambda uri: None)
    monkeypatch.setattr(train_model.mlflow, "set_experiment", unavailable)
    with pytest.raises((ValueError, RuntimeError), match=message):
        train_model.main()
    assert model.read_bytes() == b"previous"


def test_baseline_uses_global_rate_for_unseen_format():
    from ml.data_prep import content_type_average_baseline

    train = pd.DataFrame({"content_type": ["text", "image"], "label": [True, False]})
    test = pd.DataFrame({"content_type": ["text", "video"]})
    assert content_type_average_baseline(train, test, "label").tolist() == [1.0, 0.5]
