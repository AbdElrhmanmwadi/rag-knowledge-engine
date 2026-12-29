from pydantic import BaseModel, Field, field_validator
from typing import Optional
class PushRequest(BaseModel):
    do_reset:Optional[int]=0
class searchRequest(BaseModel):
    text:str
    limit:int=Field(default=5,ge=1,le=200)
    stream:bool=False

    @field_validator("limit",mode="before")
    @classmethod
    def null_limit_means_default(cls,value):
        return 5 if value is None else value
class TranslationRequest(BaseModel):
    page_number: Optional[int] = 1
    page_size: Optional[int] = 10
    target_language: Optional[str] = "Arabic"
    source_language: Optional[str] = None
    temperature: Optional[float] = 0.5
    max_retries: Optional[int] = 3
    retry_delay_seconds: Optional[float] = 5.0
