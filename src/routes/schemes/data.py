from typing import Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class processRequest(BaseModel):
    file_id: Optional[str] = None
    chunk_size: int = Field(default=100, ge=20, le=10_000)
    overlap_size: int = Field(default=20, ge=0)
    do_reset: Optional[int] = 0

    @field_validator("chunk_size", "overlap_size", mode="before")
    @classmethod
    def null_means_default(cls, value, info):
        return cls.model_fields[info.field_name].default if value is None else value

    @model_validator(mode="after")
    def overlap_fits_chunk(self) -> "processRequest":
        if self.overlap_size >= self.chunk_size:
            raise ValueError("overlap_size must be smaller than chunk_size")
        return self
