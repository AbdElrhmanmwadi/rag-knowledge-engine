import asyncio
import shutil

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse
from helpers.config import Settings, get_settings
from helpers.auth_dependencies import get_current_user
from helpers.db import get_db
from helpers.process_reset import reset_project_processing_state
from controllers import DataController, ProjectController, ProcessController
import aiofiles
import logging
import os
from models import ResponseStatus
from routes.schemes.common import PathId
from routes.schemes.data import processRequest
from models.ProjectModel import ProjectModel
from models.AssetModel import AssetModel
from models.ChunkModel import ChunkModel
from models.user_model import User
from models.db_schemes.minirag.scheme import Asset
from models.db_schemes.minirag.scheme import DataChunk
from models.enums.AssetTypeEnum import AssetTypeEnum
from controllers.NLPController import NLPController
from services.project_access import get_project_for_user
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger("uvicorn.error")

data_router = APIRouter(
    prefix="/api/v1/data",
    tags=["Data Routes"]
)


async def _write_upload_capped(file: UploadFile, path: str, settings: Settings) -> bool:
    """Write an upload incrementally and reject it once it exceeds the byte cap."""
    max_bytes = settings.FILE_MAX_SIZE * 1024 * 1024
    written = 0
    async with aiofiles.open(path, "wb") as out_file:
        while chunk := await file.read(settings.FILE_DEFAULT_CHUNK_SIZE):
            written += len(chunk)
            if written > max_bytes:
                return False
            await out_file.write(chunk)
    return True


def _load_and_split(controller: ProcessController, file_id: str, chunk_size: int, overlap_size: int):
    """Parse a file and split it into chunks. Blocking: call it from a worker thread."""
    content = controller.get_file_content(file_id=file_id)
    if not content:
        return None
    return controller.process_file_content(
        file_contant=content, file_id=file_id, chunk_size=chunk_size, overlap_size=overlap_size
    )


def _nlp_controller(request: Request) -> NLPController:
    return NLPController(
        vectordb_client=request.app.vectordb_client,
        embedding_client=request.app.embedding_client,
        generation_client=request.app.generation_client,
        template_parser=request.app.template_parser,
    )


@data_router.post("/upload/{project_id}")
async def upload_data(
    request: Request,
    project_id: PathId,
    file: UploadFile,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    app_settings: Settings = Depends(get_settings),
):
    project = await get_project_for_user(
        db, project_id=project_id, user_id=current_user.id, create_if_missing=True
    )
    asset_model = await AssetModel.create_instance(db_client=request.app.db_client)

    is_valid, status_message = await DataController().validate_uploaded_file(file=file)
    if not is_valid:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"status": status_message})
    file_path, file_id = DataController().generate_unique_file_Path(
        orig_file_name=file.filename, project_id=str(project_id)
    )
    try:
        if not await _write_upload_capped(file, file_path, app_settings):
            if os.path.exists(file_path):
                os.remove(file_path)
            return JSONResponse(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                content={"status": ResponseStatus.FILE_SIZE_EXCEEDED.value},
            )
    except Exception as e:
        logger.error(f"Error uploading file: {e}")
        # A failed write leaves a partial file on disk with no matching asset record,
        # so it would just accumulate as orphaned garbage. Remove it before returning.
        try:
            if os.path.exists(file_path):
                os.remove(file_path)
        except Exception as cleanup_err:
            logger.error(f"Error cleaning up partial upload {file_path}: {cleanup_err}")
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status": ResponseStatus.FILE_UPLOAD_FAILED.value},
        )
    asset_resource = Asset(
        asset_project_id=project.project_id,
        asset_type=AssetTypeEnum.FILE.value,
        asset_name=file_id,
        asset_size=os.path.getsize(file_path),
    )
    await asset_model.create_asset(asset=asset_resource)
    return JSONResponse(
        content={
            "signal": ResponseStatus.FILE_UPLOAD_SUCCESS.value,
            "file_id": file_id,
        }
    )


@data_router.post("/process/{project_id}")
async def process_endpoint(
    request: Request,
    project_id: PathId,
    process_request: processRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    chunk_size = process_request.chunk_size
    overlap_size = process_request.overlap_size
    do_reset = process_request.do_reset
    project = await get_project_for_user(
        db, project_id=project_id, user_id=current_user.id, create_if_missing=True
    )
    asset_model = await AssetModel.create_instance(db_client=request.app.db_client)
    nlp_Controller = _nlp_controller(request)

    project_file_ids = {}

    if process_request.file_id:
        asset_record = await asset_model.get_asset_record(
            asset_project_id=project.project_id,
            asset_name=process_request.file_id,
        )
        if asset_record is None:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={
                    "signal": ResponseStatus.FILE_ID_ERROR.value,
                },
            )
        project_file_ids = {
            asset_record.asset_id: asset_record.asset_name
        }

    else:
        project_file = await asset_model.get_all_project_asset(
            asset_project_id=project.project_id, asset_type=AssetTypeEnum.FILE.value
        )
        project_file_ids = {
            record.asset_id: record.asset_name
            for record in project_file
        }
    if len(project_file_ids) == 0:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseStatus.NO_FILES_ERROR.value,
            },
        )

    # Text beyond this limit is cut off before embedding, so larger chunks would
    # silently lose their tail. Split them smaller instead.
    max_chunk_size = get_settings().INPUT_DAFAULT_MAX_CHARACTERS
    if max_chunk_size and chunk_size > max_chunk_size:
        chunk_size = max_chunk_size
        overlap_size = min(overlap_size, chunk_size // 2)

    process_controller = ProcessController(project_id=str(project_id))
    chunk_model = await ChunkModel.create_instance(db_client=request.app.db_client)
    collection_name = nlp_Controller.create_collection_name(project_id=project.project_id)
    no_records = 0
    no_files = 0
    skipped_files = []
    reset_pending = do_reset == 1

    for asset_id, file_id in project_file_ids.items():
        try:
            file_chunks = await asyncio.to_thread(
                _load_and_split, process_controller, file_id, chunk_size, overlap_size
            )
        except Exception:
            logger.exception("Could not read file %s", file_id)
            file_chunks = None
        if not file_chunks:
            # Missing, unreadable or empty: skip it rather than fail the other files.
            logger.warning("No text extracted from file %s, skipping it", file_id)
            skipped_files.append(file_id)
            continue

        if reset_pending:
            # Only once there is something to replace the old data with.
            await reset_project_processing_state(
                chunk_model=chunk_model,
                vectordb_client=request.app.vectordb_client,
                collection_name=collection_name,
                project_id=project.project_id,
            )
            reset_pending = False

        # PostgreSQL text cannot hold NUL bytes, which some PDFs contain.
        file_chunks_records = [
            DataChunk(
                chunk_text=chunk.page_content.replace("\x00", ""),
                chunk_metadata=chunk.metadata,
                chunk_order=i + 1,
                chunk_project_id=project.project_id,
                chunk_asset_id=asset_id,
            )
            for i, chunk in enumerate(file_chunks)
        ]

        old_chunk_ids = await chunk_model.get_chunk_ids_by_asset_id(asset_id=asset_id)
        no_records += await chunk_model.replace_asset_chunks(asset_id=asset_id, chunks=file_chunks_records)
        await request.app.vectordb_client.delete_records(
            collection_name=collection_name, record_ids=old_chunk_ids
        )
        no_files += 1

    if no_files == 0:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseStatus.FILE_PROCESS_FAILED.value,
                "message": "No text could be read from this file. It may be empty or damaged.",
                "skipped_files": skipped_files,
            },
        )

    # The project's text changed, so previously cached answers may be wrong.
    await nlp_Controller.drop_answer_cache(project)

    return JSONResponse(
        content={
            "signal": ResponseStatus.FILE_PROCESS_SUCCESS.value,
            "inserted_chunks": no_records,
            "processed_files": no_files,
            "skipped_files": skipped_files,
        }
    )


@data_router.get("/files/{project_id}")
async def list_files(
    request: Request,
    project_id: PathId,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        project = await get_project_for_user(
            db, project_id=project_id, user_id=current_user.id, create_if_missing=False
        )
    except HTTPException as exc:
        # A brand-new project has no row yet, so get_project_for_user raises 404. For a
        # read that is not an error — return an empty list so the client doesn't treat a
        # new/empty project as a failure and spam-retry. Ownership failures (403) on
        # existing projects still propagate.
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            return JSONResponse(
                content={
                    "signal": ResponseStatus.FILE_LIST_SUCCESS.value,
                    "files": [],
                }
            )
        raise
    asset_model = await AssetModel.create_instance(db_client=request.app.db_client)
    chunk_model = await ChunkModel.create_instance(db_client=request.app.db_client)

    project_files = await asset_model.get_all_project_asset(
        asset_project_id=project.project_id, asset_type=AssetTypeEnum.FILE.value
    )
    # One grouped query for all files; chunk_count>0 means the file was processed
    # (split into chunks). chunk_counts is keyed by the numeric asset_id.
    chunk_counts = await chunk_model.get_chunk_counts_by_asset(project_id=project.project_id)
    files_list = [
        {
            # file_id is the asset_name — the identifier every other /data endpoint
            # (upload, process, delete, file info) expects. The numeric DB id is asset_id.
            "file_id": record.asset_name,
            "asset_id": record.asset_id,
            "file_size": record.asset_size,
            "file_name": record.asset_name,
            "file_type": record.asset_type,
            "chunk_count": chunk_counts.get(record.asset_id, 0),
            "processed": chunk_counts.get(record.asset_id, 0) > 0,
            "file_created_at": record.created_at.isoformat() if getattr(record, "created_at", None) is not None else None,
            "file_updated_at": record.updated_at.isoformat() if getattr(record, "updated_at", None) is not None else None,
        }
        for record in project_files
    ]
    return JSONResponse(
        content={
            "signal": ResponseStatus.FILE_LIST_SUCCESS.value,
            "files": files_list,
        }
    )


@data_router.delete("/delete/{project_id}/{file_id}")
async def delete_file(
    request: Request,
    project_id: PathId,
    file_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_project_for_user(
        db, project_id=project_id, user_id=current_user.id, create_if_missing=False
    )
    asset_model = await AssetModel.create_instance(db_client=request.app.db_client)
    asset_record = await asset_model.get_asset_record(
        asset_project_id=project.project_id, asset_name=file_id
    )
    if asset_record is None:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseStatus.FILE_ID_ERROR.value,
            },
        )
    # If the file was processed, its chunks reference the asset (FK). Delete them
    # first, otherwise deleting the asset raises a ForeignKeyViolation (500).
    chunk_model = await ChunkModel.create_instance(db_client=request.app.db_client)
    nlp_controller = _nlp_controller(request)
    chunk_ids = await chunk_model.get_chunk_ids_by_asset_id(asset_id=asset_record.asset_id)
    await chunk_model.delete_chunks_by_asset_id(asset_id=asset_record.asset_id)
    await request.app.vectordb_client.delete_records(
        collection_name=nlp_controller.create_collection_name(project_id=project.project_id),
        record_ids=chunk_ids,
    )
    # Cached answers may quote the deleted file.
    await nlp_controller.drop_answer_cache(project)
    deleted_asset = await asset_model.delete_asset_by_id(asset_id=asset_record.asset_id)
    if deleted_asset is None:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "signal": ResponseStatus.FILE_PROCESS_FAILED.value,
            },
        )
    file_path = os.path.join(
        ProjectController().get_project_files_path(project_id=str(project_id)),
        file_id,
    )
    try:
        if os.path.exists(file_path):
            os.remove(file_path)
    except Exception as e:
        logger.error(f"Error deleting file: {e}")
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status": ResponseStatus.FILE_PROCESS_FAILED.value},
        )

    return JSONResponse(
        content={
            "signal": ResponseStatus.FILE_PROCESS_SUCCESS.value,
            "deleted_file": file_id,
        }
    )


@data_router.delete("/delete_all/{project_id}")
async def delete_all_files(
    request: Request,
    project_id: PathId,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_project_for_user(
        db, project_id=project_id, user_id=current_user.id, create_if_missing=False
    )
    # Vectors and cached answers live in their own tables, outside the project's cascade.
    nlp_controller = _nlp_controller(request)
    await nlp_controller.drop_answer_cache(project)
    await nlp_controller.reset_vector_db_collection(project)
    project_model = await ProjectModel.create_instance(db_client=request.app.db_client)
    project = await project_model.delete_project_by_id(project_id=str(project_id))
    if project is None:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseStatus.PROJECT_ID_ERROR.value,
            },
        )
    project_path = ProjectController().get_project_files_path(project_id=str(project_id))
    try:
        if os.path.exists(project_path):
            shutil.rmtree(project_path)
    except Exception as e:
        logger.error(f"Error deleting project: {e}")
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status": ResponseStatus.PROJECT_DELETE_FAILED.value},
        )

    return JSONResponse(
        content={
            "signal": ResponseStatus.PROJECT_DELETE_SUCCESS.value,
            "deleted_project": project_id,
        }
    )


@data_router.get("/file/{project_id}/{file_id}")
async def get_file_info(
    request: Request,
    project_id: PathId,
    file_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_project_for_user(
        db, project_id=project_id, user_id=current_user.id, create_if_missing=False
    )
    asset_model = await AssetModel.create_instance(db_client=request.app.db_client)

    asset_record = await asset_model.get_asset_record(
        asset_project_id=project.project_id,
        asset_name=file_id,
    )

    if asset_record is None:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "signal": ResponseStatus.FILE_ID_ERROR.value,
                "message": "File not found",
            },
        )

    file_path = os.path.join(
        ProjectController().get_project_files_path(project_id=str(project_id)),
        file_id,
    )

    file_exists = os.path.exists(file_path)

    file_size = None
    if file_exists:
        try:
            file_size = os.path.getsize(file_path)
        except Exception as e:
            logger.error(f"Error reading file size: {e}")

    return JSONResponse(
        content={
            "signal": ResponseStatus.FILE_LIST_SUCCESS.value,
            "file": {
                "file_id": asset_record.asset_name,
                "asset_id": asset_record.asset_id,
                "project_id": project.project_id,
                "file_size": file_size or asset_record.asset_size,
                "asset_type": asset_record.asset_type,
                "exists_on_disk": file_exists,
                "asset_config": asset_record.asset_config or {},
            },
        }
    )
