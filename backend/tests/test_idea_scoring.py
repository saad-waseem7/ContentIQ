import sys
from pathlib import Path
import numpy as np
from ml import idea_scoring

sys.path.append(str(Path(__file__).resolve().parents[1]))

from datetime import datetime, timezone
import pytest

from ml import config as ml_cfg
from ml.idea_scoring import (
    ModelArtifactsNotFoundError,
    apply_known_category_levels,
    build_idea_feature_row,
    load_classifier,
    resolve_topic,
    score_idea,
)

IDEA = {
    "hook_type": "story",
    "content_type": "carousel",
    "platform": "instagram",
    "primary_topic_tag": "transformation",
    "duration_sec": None,
    "best_posting_window": "Tuesday 7-9pm",
    "sample_caption": "Here's the plan that changed everything.",
    "rationale": "Beat your median by 2x.",
}

USER_CONTEXT = {
    "niche": "fitness",
    "follower_count": 5000,
    "days_since_last_post": 3.0,
    "content_type_share_recent": 0.4,
    "is_first_post_for_user": False,
    "similarity_to_prior_winners": 0.6,
    "planned_posted_at": datetime(2026, 1, 1, 19, 0, tzinfo=timezone.utc),
}

def test_feature_row_has_all_required_columns():
    df = build_idea_feature_row(IDEA, USER_CONTEXT)
    expected_before_prepare = [
        c for c in ml_cfg.CATEGORICAL_FEATURES if c != "primary_topic_tag"
    ] + ml_cfg.NUMERIC_FEATURES
    for col in expected_before_prepare:
        assert col in df.columns, f"missing column: {col}"
    assert "topic_tags" in df.columns
    assert df.shape[0] == 1


def test_none_duration_sec_becomes_numeric_nan_not_object_dtype():
    df = build_idea_feature_row(IDEA, USER_CONTEXT)
    assert df["duration_sec"].dtype.kind in ("f", "i")


def test_apply_known_category_levels_handles_unseen_value_as_nan():
    df = build_idea_feature_row(IDEA, USER_CONTEXT)
    fake_levels = {"content_type": ["short_video", "long_video"]}
    result = apply_known_category_levels(df, fake_levels)
    assert result["content_type"].isna().all()


def test_score_idea_raises_when_artifacts_missing(monkeypatch, tmp_path):
    monkeypatch.setattr("ml.idea_scoring.MODEL_PATH", tmp_path / "missing.txt")
    with pytest.raises(ModelArtifactsNotFoundError):
        load_classifier()


def test_build_idea_feature_row_uses_best_posting_time_when_present():
    ctx = dict(USER_CONTEXT)
    ctx["best_posting_hour"] = 20
    ctx["best_posting_weekday"] = 3  # Thursday
    df = build_idea_feature_row(IDEA, ctx)
    assert df["posting_hour"].iloc[0] == 20
    assert df["posting_day_of_week"].iloc[0] == 3
    assert df["is_weekend"].iloc[0] == 0


def test_build_idea_feature_row_falls_back_to_planned_posted_at_without_best_time():
    ctx = dict(USER_CONTEXT)  # no best_posting_hour/weekday keys
    df = build_idea_feature_row(IDEA, ctx)
    assert df["posting_hour"].iloc[0] == USER_CONTEXT["planned_posted_at"].hour
    assert (df["posting_day_of_week"].iloc[0] == USER_CONTEXT["planned_posted_at"].weekday())


def test_build_idea_feature_row_is_weekend_derived_from_best_weekday():
    ctx = dict(USER_CONTEXT)
    ctx["best_posting_hour"] = 10
    ctx["best_posting_weekday"] = 6  # Sunday
    df = build_idea_feature_row(IDEA, ctx)
    assert df["is_weekend"].iloc[0] == 1


def test_load_classifier_uses_cache_on_second_call(tmp_path, monkeypatch):
    idea_scoring.clear_artifact_cache()

    import lightgbm as lgb
    import pandas as pd
    from ml.data_prep import prepare_model_matrix

    row = build_idea_feature_row(IDEA, USER_CONTEXT)
    other = build_idea_feature_row(dict(IDEA, sample_caption="short"), USER_CONTEXT)
    X = prepare_model_matrix(pd.concat([row, other] * 10, ignore_index=True))
    model = lgb.LGBMClassifier(n_estimators=3, min_child_samples=1, n_jobs=1, verbosity=-1)
    model.fit(X, [1, 0] * 10)
    path = tmp_path / "classifier.txt"
    model.booster_.save_model(str(path))
    monkeypatch.setattr(idea_scoring, "MODEL_PATH", path)

    m1 = idea_scoring.load_classifier()
    m2 = idea_scoring.load_classifier()
    assert m1 is m2
    assert m1[1]["primary_topic_tag"] == ["transformation"]
    assert score_idea(IDEA, USER_CONTEXT, m1) == pytest.approx(model.predict_proba(X)[0, 1])
    path.write_text("invalid classifier")
    with pytest.raises(ModelArtifactsNotFoundError):
        load_classifier()


def test_hashtag_count_comes_from_the_user_context_not_a_hardcoded_zero():
    df = build_idea_feature_row(IDEA, dict(USER_CONTEXT, hashtag_count=2.0))
    assert df["hashtag_count"].iloc[0] == 2.0


def test_hashtag_count_falls_back_to_zero_when_context_has_none():
    assert build_idea_feature_row(IDEA, USER_CONTEXT)["hashtag_count"].iloc[0] == 0
    assert build_idea_feature_row(IDEA, dict(USER_CONTEXT, hashtag_count=None))["hashtag_count"].iloc[0] == 0


def test_resolve_topic_maps_display_spelling_onto_the_trained_level():
    levels = {"primary_topic_tag": ["debt_payoff", "quick_recipes"]}
    assert resolve_topic("Quick Recipes", levels) == "quick_recipes"
    assert resolve_topic("something new", levels) == "something_new"  # unknown stays unknown


class _TopicRecordingClassifier:
    def __init__(self):
        self.seen = []

    def predict(self, X):
        self.seen.append(X["primary_topic_tag"].iloc[0])
        return np.array([0.6])


def test_score_idea_sees_the_trained_topic_level_when_typed_with_different_spelling(monkeypatch):
    classifier = _TopicRecordingClassifier()
    snapshot = (classifier, {"primary_topic_tag": ["transformation"]})

    score_idea(dict(IDEA, primary_topic_tag="Transformation"), USER_CONTEXT, snapshot)
    score_idea(dict(IDEA, primary_topic_tag="never seen topic"), USER_CONTEXT, snapshot)

    assert classifier.seen[0] == "transformation"
    assert classifier.seen[1] != classifier.seen[1]  # NaN: an unknown topic is scored as missing

