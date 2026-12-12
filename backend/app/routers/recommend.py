from collections import deque
from threading import Lock
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.orm import Session

from app import recommendation_service
from app.config import settings
from app.database import get_db
from app.leaderboard_service import FeatureDataNotBuiltError, UnknownUserError
from app.schemas import FeedbackRequest, RecommendationHistoryResponse, RecommendationResponse
from llm.coach import IdeaGenerationError
from llm.factory import get_llm_client
from ml.idea_scoring import ModelArtifactsNotFoundError

router = APIRouter()

_llm_client = get_llm_client()
_gemini_requests = deque()
_quota_lock = Lock()


def _check_gemini_limit():
    if settings.llm_provider.strip().lower() != "gemini":
        return
    with _quota_lock:
        now = monotonic()
        while _gemini_requests and _gemini_requests[0] <= now - 60:
            _gemini_requests.popleft()
        if len(_gemini_requests) >= 3:
            raise HTTPException(status_code=429, detail="Recommendation limit reached. Try again in a minute.",
                                headers={"Retry-After": "60"})
        _gemini_requests.append(now)


def _to_response(rec) -> RecommendationResponse:
    return RecommendationResponse(
        id=str(rec.id), idea_text=rec.idea_text, format=rec.format, best_time=rec.best_time,
        rationale=rec.rationale, predicted_score=rec.predicted_score, status=rec.status, created_at=rec.created_at,
    )


@router.post("/recommend", response_model=RecommendationResponse, status_code=201)
def create_recommendation(user_id: Annotated[str, Query(max_length=64)], db: Session = Depends(get_db)):
    _check_gemini_limit()
    try:
        rec = recommendation_service.generate_recommendation(db, user_id, _llm_client)
    except FeatureDataNotBuiltError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except ModelArtifactsNotFoundError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except (
        UnknownUserError,
        recommendation_service.NoWinningContentError,
        recommendation_service.UserNotFoundError,
    ) as e:
        raise HTTPException(status_code=404, detail=str(e))
    except IdeaGenerationError:
        raise HTTPException(status_code=502, detail="Failed to generate any valid candidates.") from None
    return _to_response(rec)


@router.get("/recommendations", response_model=RecommendationHistoryResponse)
def get_recommendation_history(user_id: Annotated[str, Query(max_length=64)], db: Session = Depends(get_db)):
    try:
        recs = recommendation_service.get_recommendation_history(db, user_id)
    except recommendation_service.UserNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return RecommendationHistoryResponse(
        user_id=user_id, count=len(recs), recommendations=[_to_response(r) for r in recs]
    )


@router.post("/recommendations/{recommendation_id}/feedback", response_model=RecommendationResponse)
def submit_feedback(recommendation_id: Annotated[str, Path(max_length=64)], payload: FeedbackRequest, db: Session = Depends(get_db)):
    try:
        rec = recommendation_service.update_recommendation_status(db, recommendation_id, payload.status)
    except recommendation_service.UnknownRecommendationError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return _to_response(rec)