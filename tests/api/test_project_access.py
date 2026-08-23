import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from services.project_access import (
    check_project_access,
    get_project_for_user,
    get_translation_job_for_user,
    user_has_project_access,
)
from models.db_schemes.minirag.scheme import Project
from models.db_schemes.minirag.scheme.translation_job import TranslationJob
from fastapi import HTTPException


class TestUserHasProjectAccess:
    def test_owner_has_access(self):
        project = Project(project_id=1, owner_id=10)
        assert user_has_project_access(project, 10) is True

    def test_non_owner_denied(self):
        project = Project(project_id=1, owner_id=10)
        assert user_has_project_access(project, 11) is False


class TestCheckProjectAccess:
    def test_owner_passes(self):
        project = Project(project_id=1, owner_id=10)
        check_project_access(project, 10)

    def test_non_owner_raises_403(self):
        project = Project(project_id=1, owner_id=10)
        with pytest.raises(HTTPException) as exc_info:
            check_project_access(project, 99)
        assert exc_info.value.status_code == 403


class TestGetProjectForUser:
    @pytest.mark.asyncio
    async def test_not_found_no_create(self, mock_db):
        mock_db.scalar = AsyncMock(return_value=None)
        with pytest.raises(HTTPException) as exc_info:
            await get_project_for_user(mock_db, project_id=5, user_id=1, create_if_missing=False)
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_forbidden(self, mock_db):
        mock_db.scalar = AsyncMock(return_value=Project(project_id=5, owner_id=2))
        with pytest.raises(HTTPException) as exc_info:
            await get_project_for_user(mock_db, project_id=5, user_id=1, create_if_missing=False)
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_creates_when_missing(self, mock_db):
        mock_db.scalar = AsyncMock(return_value=None)
        project = await get_project_for_user(mock_db, project_id=7, user_id=3, create_if_missing=True)
        assert project.project_id == 7
        assert project.owner_id == 3
        mock_db.add.assert_called_once()
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_returns_existing_project_for_owner(self, mock_db):
        existing = Project(project_id=10, owner_id=5)
        mock_db.scalar = AsyncMock(return_value=existing)
        project = await get_project_for_user(mock_db, project_id=10, user_id=5, create_if_missing=False)
        assert project.project_id == 10


class TestGetTranslationJobForUser:
    @pytest.mark.asyncio
    async def test_not_found(self, mock_db):
        mock_db.scalar = AsyncMock(return_value=None)
        with pytest.raises(HTTPException) as exc_info:
            await get_translation_job_for_user(mock_db, job_id=999, user_id=1)
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_wrong_owner(self, mock_db):
        job = TranslationJob(job_id=1, project_id=10)
        project = Project(project_id=10, owner_id=2)

        async def scalar_side_effect(query):
            if hasattr(query, '_where_criteria'):
                return job
            return project

        mock_db.scalar = AsyncMock(side_effect=[job, project])
        with pytest.raises(HTTPException) as exc_info:
            await get_translation_job_for_user(mock_db, job_id=1, user_id=1)
        assert exc_info.value.status_code == 403
