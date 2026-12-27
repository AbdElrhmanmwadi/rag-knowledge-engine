from typing import Annotated

from fastapi import Path

# Primary keys are PostgreSQL INTEGER columns: a larger value fails in the driver
# (500), so it is rejected during request validation (422) instead.
MAX_DB_INT = 2_147_483_647

PathId = Annotated[int, Path(ge=1, le=MAX_DB_INT)]
