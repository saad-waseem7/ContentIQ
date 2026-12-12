"""Cluster caption embeddings across each niche and summarize valid feature rows.

Pooling posts by niche provides a larger sample than per-user clustering,
while keeping topic vocabulary scoped to its niche. Cluster summaries use
majority content type, hook type, and topic rather than LLM-generated labels.
"""
import threading
from collections import Counter
from typing import Optional

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.metrics import silhouette_score
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import insight_config as cfg
from app import models

# Cache per niche using the embedded-post count and a lightweight feature-row fingerprint.
# Checking the key costs one COUNT query; embeddings are loaded and KMeans runs only on a miss.
_cluster_cache: dict[str, tuple[tuple, dict, Optional[pd.DataFrame]]] = {}
_cluster_cache_lock = threading.Lock()


def clear_cluster_cache() -> None:
    """Clear cached clusters so tests can exercise a fresh computation."""
    with _cluster_cache_lock:
        _cluster_cache.clear()


def _count_niche_embeddings(db: Session, niche: str) -> int:
    return db.execute(
        select(func.count())
        .select_from(models.Content)
        .join(models.Channel, models.Content.channel_id == models.Channel.id)
        .join(models.User, models.Channel.user_id == models.User.id)
        .where(models.User.niche == niche)
        .where(models.Content.caption_embedding.is_not(None))
    ).scalar_one()


def _feature_fingerprint(niche_df: pd.DataFrame) -> tuple:
    """Include every feature used to summarize a cluster, paired with its content ID."""
    if niche_df.empty:
        return (0, 0)
    columns = ["content_id", "performance_z", "content_type", "hook_type", "primary_topic_tag"]
    rows = pd.util.hash_pandas_object(niche_df[columns], index=False)
    return (len(rows), int(rows.sum()))


def _load_niche_embeddings(db: Session, niche: str) -> dict:
    rows = db.execute(
        select(models.Content.id, models.Content.caption_embedding)
        .join(models.Channel, models.Content.channel_id == models.Channel.id)
        .join(models.User, models.Channel.user_id == models.User.id)
        .where(models.User.niche == niche)
        .where(models.Content.caption_embedding.is_not(None))
    ).all()
    return {str(cid): np.array(vec, dtype=float) for cid, vec in rows}


def _choose_k(matrix: np.ndarray):
    best_k, best_score, best_labels = None, -1.0, None
    for k in cfg.CLUSTER_K_RANGE:
        if k >= len(matrix):
            continue
        km = KMeans(n_clusters=k, random_state=cfg.CLUSTER_RANDOM_STATE, n_init=10)
        labels = km.fit_predict(matrix)
        try:
            score = silhouette_score(matrix, labels)
        except ValueError:
            continue
        if score > best_score:
            best_k, best_score, best_labels = k, score, labels
    return best_k, best_score, best_labels


def _dominant_value(series: pd.Series) -> str:
    counts = Counter(series.dropna())
    return counts.most_common(1)[0][0] if counts else "unknown"


def compute_niche_clusters(embeddings_map: dict, niche_df_valid_with_topic: pd.DataFrame) -> tuple[dict, Optional[pd.DataFrame]]:
    """Cluster supplied embeddings without database access or caching."""
    if len(embeddings_map) < cfg.CLUSTER_MIN_NICHE_POSTS:
        return {"available": False, "reason_unavailable": "Not enough content in this niche to cluster reliably."}, None

    content_ids = sorted(embeddings_map)
    matrix = np.stack([embeddings_map[cid] for cid in content_ids])
    best_k, best_score, labels = _choose_k(matrix)

    if best_k is None or best_score < cfg.CLUSTER_SILHOUETTE_MIN:
        return {
            "available": False,
            "reason_unavailable": "No sufficiently distinct topic clusters were found in this niche's content.",
            "silhouette_score": round(float(best_score), 3) if best_score > -1 else None,
        }, None

    label_df = pd.DataFrame({"content_id": content_ids, "cluster_id": labels})
    merged = label_df.merge(niche_df_valid_with_topic, on="content_id", how="inner")

    clusters = []
    for cluster_id, group in merged.groupby("cluster_id"):
        if len(group) < cfg.CLUSTER_MIN_SAMPLES_PER_CLUSTER:
            continue
        clusters.append({
            "cluster_id": int(cluster_id),
            "n": int(len(group)),
            "mean_performance_z": round(float(group["performance_z"].mean()), 3),
            "dominant_content_type": _dominant_value(group["content_type"]),
            "dominant_hook_type": _dominant_value(group["hook_type"]),
            "dominant_topic_tag": _dominant_value(group["primary_topic_tag"]),
            "is_high_performing": bool(group["performance_z"].mean() > 0.5),
        })
    if not clusters:
        return {
            "available": False,
            "reason_unavailable": "No topic cluster has enough posts with performance history.",
        }, None
    clusters.sort(key=lambda c: c["mean_performance_z"], reverse=True)

    return {
        "available": True, "reason_unavailable": None,
        "k": int(best_k), "silhouette_score": round(float(best_score), 3),
        "clusters": clusters,
    }, label_df


def load_and_compute_niche_clusters(db: Session, niche: str, niche_df_valid_with_topic: pd.DataFrame):
    version = (_count_niche_embeddings(db, niche), _feature_fingerprint(niche_df_valid_with_topic))

    with _cluster_cache_lock:
        cached = _cluster_cache.get(niche)
        if cached is not None and cached[0] == version:
            return cached[1], cached[2]

    embeddings_map = _load_niche_embeddings(db, niche)
    result, label_df = compute_niche_clusters(embeddings_map, niche_df_valid_with_topic)

    with _cluster_cache_lock:
        _cluster_cache[niche] = (version, result, label_df)
    return result, label_df


def build_user_cluster_summary(label_df: Optional[pd.DataFrame], user_content_ids: list) -> list[dict]:
    if label_df is None:
        return []
    user_labels = label_df[label_df["content_id"].isin(user_content_ids)]
    if user_labels.empty:
        return []
    counts = user_labels["cluster_id"].value_counts()
    return [{"cluster_id": int(cid), "user_post_count": int(n)} for cid, n in counts.items()]