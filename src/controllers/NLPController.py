import re
import asyncio
import uuid
from typing import List

from models.db_schemes.minirag.scheme.project import Project
from models.db_schemes.minirag.scheme.data_chunk import DataChunk
from stores.LLMEnum import DocumentTypeEnum
from helpers.provider_errors import raise_if_provider_unavailable
from helpers.observability import traceable
from helpers.streaming import aiter_in_thread

from .BaseController import BaseController
import json
import logging

logger = logging.getLogger(__name__)

# Cohere accepts at most 96 texts per embedding request.
INDEX_BATCH_SIZE = 96

# One indexing run at a time per project (the API is a single process).
_index_locks: dict[int, asyncio.Lock] = {}

def language_instruction(query: str) -> str:
    """Name the answer's language outright, as the last thing the model reads.

    "Reply in the user's language" alone is often ignored when the documents are
    in another language: English questions about Arabic files got Arabic answers.
    """
    if re.search(r"[\u0621-\u064A]", query):
        language = "Arabic"
    elif query.isascii():
        language = "English, or the question's own language if that is not English"
    else:
        language = "the language of the question"
    return f"(Answer in {language}, unless the user asks for another language.)"


class NLPController(BaseController):
    def __init__(self,vectordb_client,embedding_client,generation_client,template_parser):
        super().__init__()
        self.vectordb_client = vectordb_client
        self.embedding_client = embedding_client
        self.generation_client = generation_client
        self.template_parser = template_parser
    def create_collection_name(self,project_id:str):
            return f"collection_{self.vectordb_client.default_vector_size}_{project_id}".strip()

    async def reset_vector_db_collection(self,project:Project):
            collection_name = self.create_collection_name(project_id= project.project_id)
            
            return  await self.vectordb_client.delete_collection(collection_name=collection_name)    
    async def get_vectordb_collection_info(self,project:Project):
            collection_name = self.create_collection_name(project_id= project.project_id)
            collection_info =  await self.vectordb_client.get_collection_info(collection_name=collection_name)

            return  json.loads(json.dumps(collection_info, default=lambda x: x.__dict__))    
    async def index_into_vectordb(self,project:Project,chunks:List[DataChunk],collection_name:str=None) -> bool:
            """Embed the chunks and insert them. Returns False if any of them was not stored."""
            collection_name = collection_name or self.create_collection_name(project_id= project.project_id)
            texts=[c.chunk_text for c in chunks]
            metadata=[c.chunk_metadata for c in chunks]
            record_ids=[c.chunk_id for c in chunks]  # Extract integer chunk_ids
            vectors=await asyncio.to_thread(
                self.embedding_client.embed_text,text=texts,document_type=DocumentTypeEnum.DOCUMENT.value
            )
            if not vectors or len(vectors)!=len(texts):
                logger.error("Embedding returned %s vectors for %s chunks", len(vectors or []), len(texts))
                return False
            return await self.vectordb_client.insert_many(collection_name=collection_name,
                                            texts=texts,vectors=vectors,metadata=metadata,record_ids=record_ids)

    async def index_project(self, project: Project, chunk_model, do_reset: bool = False) -> int | None:
            """Bring the project's vector collection up to date with its chunks.

            Without do_reset only chunks that have no vector yet are embedded. With it
            (or when there is no collection) a new collection is built on the side and
            swapped in once complete, so searches keep working on the old one and a
            failure half way never leaves a partial index.

            Returns the number of indexed chunks, or None when indexing failed.
            """
            live_name = self.create_collection_name(project_id=project.project_id)
            async with _index_locks.setdefault(project.project_id, asyncio.Lock()):
                rebuild = do_reset or not await self.vectordb_client.is_collection_existed(collection_name=live_name)
                target_name = f"{live_name}_build" if rebuild else live_name
                indexed = set() if rebuild else await self.vectordb_client.get_indexed_chunk_ids(collection_name=live_name)
                count = 0
                try:
                    if rebuild:
                        # do_reset clears whatever an interrupted earlier build left behind.
                        await self.vectordb_client.create_collection(
                            collection_name=target_name,
                            embedding_size=self.embedding_client.embedding_size,
                            do_reset=True,
                        )
                    after_id = 0
                    while page := await chunk_model.get_chunks_after(
                        project_id=project.project_id, after_chunk_id=after_id, limit=INDEX_BATCH_SIZE
                    ):
                        after_id = page[-1].chunk_id
                        chunks = [c for c in page if c.chunk_id not in indexed]
                        if not chunks:
                            continue
                        if not await self.index_into_vectordb(project=project, chunks=chunks, collection_name=target_name):
                            raise RuntimeError("the vector store rejected a batch")
                        count += len(chunks)
                    await self.vectordb_client.create_vector_index(collection_name=target_name)
                    if rebuild:
                        await self.vectordb_client.replace_collection(source_name=target_name, target_name=live_name)
                except Exception as exc:
                    logger.exception("Indexing project %s failed after %s chunks", project.project_id, count)
                    if rebuild:
                        await self.vectordb_client.delete_collection(collection_name=target_name)
                    raise_if_provider_unavailable(exc)
                    return None
                # Cached answers were produced from the previous index.
                await self.drop_answer_cache(project)
                return count

    async def drop_answer_cache(self, project: Project) -> None:
            await self.vectordb_client.delete_collection(
                collection_name=self.create_cache_collection_name(project)
            )
    @traceable(run_type="chain", name="condense_query")
    async def condense_query(self, query: str, history: list = None) -> str:
        """Rewrite a follow-up question into a standalone one using chat history.

        Lets retrieval resolve pronouns/ellipsis ("and its size?") that the raw
        message lacks. Falls back to the original query if there is no history or
        the model call fails, so retrieval is never worse than before.
        """
        if not history:
            return query
        lines = []
        for turn in history[-6:]:
            content = (turn.get("content") or "").strip()
            if not content:
                continue
            speaker = "User" if (turn.get("role") or "").lower() == "user" else "Assistant"
            lines.append(f"{speaker}: {content}")
        if not lines:
            return query
        transcript = "\n".join(lines)
        instruction = (
            "Rewrite the user's latest question into a standalone question "
            "ONLY if the conversation history is required to resolve references "
            'such as pronouns ("it", "they", "that").\n\n'
            "Do NOT change the user's intent.\n"
            "Do NOT add new assumptions or details.\n"
            "If the latest question is already understandable on its own, "
            "return it exactly as written.\n"
            "Keep the original language.\n"
            "Return ONLY the rewritten question.\n\n"
            f"Conversation:\n{transcript}\n\n"
            f"Latest question: {query}\n\n"
            "Standalone question:"
        )
        try:
            result = await asyncio.to_thread(
                self.generation_client.genarate_text,
                prompt=instruction, max_output_tokens=128, chat_history=[]
            )
        except Exception as e:
            logger.warning(f"condense_query failed, using original query: {e}")
            return query
        text = getattr(result, "content", None)
        if text is None:
            text = result if isinstance(result, str) else getattr(result, "text", None)
        text = (str(text).strip() if text is not None else "")
        return text or query

    @traceable(run_type="retriever", name="search_in_vectordb")
    async def search_in_vectordb(self,project:Project,text:str,limit:int,query_vector=None):
            collection_name = self.create_collection_name(project_id= project.project_id)
            # Reuse a precomputed query embedding when the caller already has one
            # (e.g. the answer-cache lookup embedded the same query moments ago).
            if query_vector is None:
                vectors=await asyncio.to_thread(self.embedding_client.embed_text,text=text,document_type=DocumentTypeEnum.QUERY.value)
                if not vectors or len(vectors)==0:
                    return False
                if isinstance(vectors,list) and len(vectors)>0:
                    query_vector=vectors[0]
            if query_vector is None:
                return False
            # When reranking is on, pull a wider candidate set so the reranker has
            # something to reorder; the final result is still trimmed back to `limit`.
            rerank_enabled = getattr(self.app_settings, "RERANK_ENABLED", False)
            fetch_limit = max(limit, self.app_settings.RERANK_CANDIDATE_LIMIT) if rerank_enabled else limit
            search_results=await self.vectordb_client.search_by_vector(collection_name=collection_name,
                                                                       vector=query_vector ,
                                                                       limit=fetch_limit)
            if search_results is None:
                return False
            if rerank_enabled and search_results:
                search_results = await self._rerank_results(query=text, documents=search_results, top_n=limit)
            return search_results
    def create_cache_collection_name(self, project: Project):
        # Keyed by the project's UUID, not its id: ids can be reused after a project is
        # deleted, and a new owner must never see the previous owner's answers.
        return f"cache_{self.embedding_client.embedding_size}_{uuid.UUID(str(project.project_uuid)).hex}"

    async def _embed_query(self, query: str):
        """Embed a query string, returning a single vector or None on failure."""
        vectors = await asyncio.to_thread(
            self.embedding_client.embed_text, text=query, document_type=DocumentTypeEnum.QUERY.value
        )
        if not vectors or len(vectors) == 0:
            return None
        return vectors[0]

    @traceable(run_type="retriever", name="cache_lookup")
    async def cache_lookup(self, project: Project, query: str, threshold: float):
        """Look up a semantically similar cached answer.

        Returns a tuple ``(hit, query_vector)`` where ``hit`` is the cached
        RetrievedDocument when score >= threshold (else None), and ``query_vector``
        is the embedding computed for this query so the caller can reuse it for
        retrieval on a miss (saves a second embedding call). Returns ``(None, None)``
        when the backend does not support caching or embedding fails.
        """
        if not hasattr(self.vectordb_client, "cache_insert"):
            logger.warning("Vector backend does not support answer caching; skipping lookup")
            return None, None
        # Embed first (even if the cache is empty) so the vector can be reused.
        query_vector = await self._embed_query(query)
        if query_vector is None:
            return None, None
        cache_name = self.create_cache_collection_name(project)
        if not await self.vectordb_client.is_collection_existed(collection_name=cache_name):
            return None, query_vector
        results = await self.vectordb_client.search_by_vector(
            collection_name=cache_name, vector=query_vector, limit=1
        )
        if results and results[0].score >= threshold:
            return results[0], query_vector
        return None, query_vector

    @traceable(run_type="chain", name="cache_store")
    async def cache_store(self, project: Project, query: str, answer: str, sources: list):
        """Persist a (question -> answer) pair into the project's answer cache."""
        if not hasattr(self.vectordb_client, "cache_insert"):
            return False
        query_vector = await self._embed_query(query)
        if query_vector is None:
            return False
        cache_name = self.create_cache_collection_name(project)
        await self.vectordb_client.create_cache_collection(
            collection_name=cache_name,
            embedding_size=self.embedding_client.embedding_size,
            do_reset=False,
        )
        return await self.vectordb_client.cache_insert(
            collection_name=cache_name,
            text=query,
            vector=query_vector,
            metadata={"answer": answer, "sources": sources or []},
        )

    def _rerank_client(self):
        """First configured client that can rerank (Cohere). None if neither can."""
        for client in (self.generation_client, self.embedding_client):
            if hasattr(client, "rerank_documents"):
                return client
        return None

    async def _rerank_results(self, query: str, documents: list, top_n: int) -> list:
        """Reorder vector hits with a reranker and keep the top_n.

        Any failure (no rerank-capable client, API error, empty result) falls back
        to the original vector-search order so retrieval never returns fewer or no
        documents because of reranking.
        """
        client = self._rerank_client()
        if client is None:
            return documents[:top_n]
        texts = [getattr(doc, "text", "") or "" for doc in documents]
        try:
            ranked_indices = await asyncio.to_thread(
                client.rerank_documents,
                query,
                texts,
                self.app_settings.RERANK_MODEL_ID,
                top_n,
            )
        except Exception as e:
            logger.warning(f"Rerank failed, using vector-search order: {e}")
            return documents[:top_n]
        if not ranked_indices:
            return documents[:top_n]
        return [documents[i] for i in ranked_indices if 0 <= i < len(documents)]
    def _build_history_messages(self, history):
        """Convert a neutral [{'role','content'}] history into provider-formatted messages.

        Roles other than user/assistant (and empty content) are skipped. The final
        user query is appended later by the generation client, so it is not added here.
        """
        if not history:
            return []
        enums = self.generation_client.enums
        role_map = {
            "user": enums.USER.value,
            "assistant": enums.ASSISTANT.value,
        }
        messages = []
        for turn in history:
            role = role_map.get((turn.get("role") or "").lower())
            content = (turn.get("content") or "").strip()
            if not role or not content:
                continue
            messages.append(
                self.generation_client.constract_prompt(prompt=content, role=role)
            )
        return messages

    async def _build_rag_prompt(self,query:str,project:Project,limit:int=30,history:list=None,documents:list=None,template_group:str="rag"):
        """Build (full_prompt, chat_history) for a RAG answer, or None on failure.

        Shared by the blocking and streaming answer paths so both send the model
        byte-identical prompts.
        """
        # Reuse documents the caller already retrieved (the agent's retrieve node searched
        # with the same query/limit); only hit the vector DB when none were supplied.
        retreved_documant = documents if documents else await self.search_in_vectordb(project=project,text=query,limit=limit)
        if not retreved_documant or len(retreved_documant)==0:
            logger.warning(f"No documents retrieved for query: {query}")
            return None
        logger.info(f"Retrieved {len(retreved_documant)} documents")
        system_promit=self.template_parser.get(template_group,"system_prompt")
        if not system_promit:
            logger.error("Failed to get system_prompt from template parser")
            return None
        document_prompts = []
        for idx, doc in enumerate(retreved_documant):
            doc_prompt = self.template_parser.get(template_group,"documant_prompt",{
                 "doc_number":idx+1,
                 "chunk_text":self.generation_client.process_text(doc.text),
                 "page_number":doc.meta_data.get("page") if doc.meta_data else None,
                 })
            if doc_prompt:
                document_prompts.append(doc_prompt)
        if not document_prompts:
            logger.error("Failed to generate document prompts")
            return None
        document_prompt="\n".join(document_prompts)
        footer_prompt=self.template_parser.get(template_group,"footer_prompt",{
            "query":query
        })
        if not footer_prompt:
            logger.error("Failed to get footer_prompt from template parser")
            return None
        chat_history=[
        self.generation_client.constract_prompt(prompt=system_promit,role=self.generation_client.enums.SYSTEM.value),]
        chat_history.extend(self._build_history_messages(history))
        full_prompt="\n\n".join([document_prompt, footer_prompt, language_instruction(query)])
        logger.info(f"Generated full prompt with {len(document_prompts)} documents")
        return full_prompt,chat_history

    @traceable(run_type="chain", name="answer_rag_question")
    async def answer_rag_question(self,query:str,project:Project,limit:int=30,history:list=None,documents:list=None,template_group:str="rag"):
        answer = None
        built = await self._build_rag_prompt(query=query,project=project,limit=limit,history=history,documents=documents,template_group=template_group)
        if built is None:
            return None,None,None
        full_prompt,chat_history = built
        try:
            answer = await asyncio.to_thread(
                self.generation_client.genarate_text,
                prompt=full_prompt,
                chat_history=chat_history,
                max_output_tokens=None,
                # Deterministic (greedy) decoding for RAG answers: sampling
                # randomness is what occasionally made the model dump its raw
                # document context verbatim instead of synthesizing an answer.
                temperature=0,
            )
        except Exception as e:
            logger.error(f"Error generating text: {str(e)}")
            raise_if_provider_unavailable(e)
            answer = None
        return answer,full_prompt,chat_history

    @traceable(run_type="chain", name="answer_rag_question_stream")
    async def answer_rag_question_stream(self,query:str,project:Project,limit:int=30,history:list=None,documents:list=None,template_group:str="rag"):
        """Yield answer text chunks; yields nothing when no prompt could be built
        (the caller falls back to its no-context message)."""
        built = await self._build_rag_prompt(query=query,project=project,limit=limit,history=history,documents=documents,template_group=template_group)
        if built is None:
            return
        full_prompt,chat_history = built
        sync_stream = self.generation_client.genarate_text_stream(
            prompt=full_prompt,
            chat_history=chat_history,
            max_output_tokens=None,
            # Same deterministic decoding as the blocking path.
            temperature=0,
        )
        # The provider generator blocks on the network; iterate it on a worker
        # thread so the event loop keeps flushing SSE events.
        async for chunk in aiter_in_thread(sync_stream):
            yield chunk
