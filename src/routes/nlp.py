from fastapi import APIRouter, Depends, status, Request
from fastapi.responses import JSONResponse, StreamingResponse
import logging

from helpers.provider_errors import provider_error_message
from controllers import NLPController
from models.ChunkModel import ChunkModel
from models.enums.ResponseEnums import ResponseStatus
from routes.schemes.common import PathId
from routes.schemes.nlp import PushRequest, searchRequest
from models.user_model import User
from helpers.auth_dependencies import get_current_user
from helpers.db import get_db
from helpers.streaming import sse
from services.project_access import get_project_for_user
from sqlalchemy.ext.asyncio import AsyncSession

nlp_router = APIRouter(
    prefix="/api/v1/nlp",
    tags=["api-v1", "nlp"],
)

logger = logging.getLogger("uvicorn.error")


@nlp_router.post("/index/push/{project_id}")
async def index_project(
    request: Request,
    project_id: PathId,
    Push_Request: PushRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_project_for_user(
        db, project_id=project_id, user_id=current_user.id, create_if_missing=True
    )
    chunk_model = await ChunkModel.create_instance(db_client=request.app.db_client)

    nlp_controller = NLPController(
        embedding_client=request.app.embedding_client,
        vectordb_client=request.app.vectordb_client,
        generation_client=request.app.generation_client,
        template_parser=request.app.template_parser,
    )
    indexed_chunks = await nlp_controller.index_project(
        project=project, chunk_model=chunk_model, do_reset=bool(Push_Request.do_reset)
    )
    if indexed_chunks is None:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseStatus.INSERT_INTO_VECTORDB_ERROR.value,
            },
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "signal": ResponseStatus.INSERT_INTO_VECTORDB_SUCCESS.value,
            "indexed_chunks": indexed_chunks,
        },
    )


@nlp_router.get("/index/info/{project_id}")
async def get_project_index_info(
    request: Request,
    project_id: PathId,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_project_for_user(
        db, project_id=project_id, user_id=current_user.id, create_if_missing=False
    )

    nlp_controller = NLPController(
        embedding_client=request.app.embedding_client,
        vectordb_client=request.app.vectordb_client,
        generation_client=request.app.generation_client,
        template_parser=request.app.template_parser,
    )
    collection_info = await nlp_controller.get_vectordb_collection_info(project=project)
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "signal": ResponseStatus.GET_VECTORDB_COLLECTION_INFO_SUCCESS.value,
            "collection_info": collection_info,
        },
    )


@nlp_router.post("/index/search/{project_id}")
async def search_project_index(
    request: Request,
    project_id: PathId,
    search_request: searchRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_project_for_user(
        db, project_id=project_id, user_id=current_user.id, create_if_missing=False
    )

    nlp_controller = NLPController(
        embedding_client=request.app.embedding_client,
        vectordb_client=request.app.vectordb_client,
        generation_client=request.app.generation_client,
        template_parser=request.app.template_parser,
    )
    search_result = await nlp_controller.search_in_vectordb(
        project=project, text=search_request.text, limit=search_request.limit
    )
    if search_result is False:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseStatus.VECTOR_SEARCH_FAILED.value,
            },
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "signal": ResponseStatus.VECTOR_SEARCH_SUCCESS.value,
            "search_result": [
                {
                    "text": result.text,
                    "score": result.score,
                    "meta_data": result.meta_data,
                }
                for result in search_result
            ],
        },
    )


@nlp_router.post("/index/answer/{project_id}")
async def answer_rag_question(
    request: Request,
    project_id: PathId,
    search_request: searchRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await get_project_for_user(
        db, project_id=project_id, user_id=current_user.id, create_if_missing=False
    )

    nlp_controller = NLPController(
        embedding_client=request.app.embedding_client,
        vectordb_client=request.app.vectordb_client,
        generation_client=request.app.generation_client,
        template_parser=request.app.template_parser,
    )

    if search_request.stream:
        # SSE: stream the answer token-by-token. Auth/project-access already ran
        # above, so 401/403/404 still arrive as plain JSON; only mid-generation
        # behavior uses events. delta* then a final done (or a no-context done).
        async def event_stream():
            produced = False
            try:
                async for chunk in nlp_controller.answer_rag_question_stream(
                    query=search_request.text, project=project, limit=search_request.limit,
                    template_group="rag_chat",
                ):
                    if chunk:
                        produced = True
                        yield sse("delta", {"text": chunk})
            except Exception as exc:
                logger.exception("RAG answer stream failed for project_id=%s", project_id)
                yield sse("error", {"detail": provider_error_message(exc) or "Answer generation failed"})
                return
            if not produced:
                # No documents / no answer — mirror the non-stream 400 message.
                yield sse("done", {
                    "answer": "",
                    "signal": ResponseStatus.RAG_ANSWER_FAILED.value,
                    "message": "No answer could be generated from the retrieved documents",
                })
            else:
                yield sse("done", {"signal": ResponseStatus.RAG_ANSWER_SUCCESS.value})

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    # The prompt and history stay server-side: they hold the system prompt.
    rag_answer, _full_prompt, _chat_history = await nlp_controller.answer_rag_question(
        query=search_request.text, project=project, limit=search_request.limit,
        template_group="rag_chat",
    )
    if not rag_answer:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "signal": ResponseStatus.RAG_ANSWER_FAILED.value,
                "message": "No answer could be generated from the retrieved documents",
            },
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "signal": ResponseStatus.RAG_ANSWER_SUCCESS.value,
            "answer": rag_answer,
        },
    )
