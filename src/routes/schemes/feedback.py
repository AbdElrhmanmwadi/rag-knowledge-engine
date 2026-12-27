from typing import Optional

from pydantic import BaseModel, Field

from routes.schemes.common import MAX_DB_INT


class FeedbackRequest(BaseModel):
    question: str
    answer: str
    rating: int                 # 1 = 👍 helpful, -1 = 👎 not helpful
    session_id: Optional[int] = Field(default=None, ge=1, le=MAX_DB_INT)
    comment: Optional[str] = None
