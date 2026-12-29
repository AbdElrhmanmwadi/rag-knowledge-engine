from sqlalchemy import delete, func, select

from models.db_schemes.minirag.scheme import DataChunk

from .BaseDataModle import BaseDataModel
from .enums.DatabaseEunm import DataBaseEnum
class ChunkModel(BaseDataModel):
    def __init__(self, db_client: object):
        super().__init__(db_client)
        self.db_client=db_client

    @classmethod
    async def create_instance(cls,db_client)  :
        instance= cls(db_client)
     #   await instance.init_collection()
        return instance

    async def create_chunk(self, chunk: DataChunk):
        async with self.db_client() as session:
            async with session.begin():
                session.add(chunk)
                await session.commit()
                await session.refresh(chunk)
        return chunk
       
    async def get_chunk(self, chunk_id: str):
        async with self.db_client() as session:
            async with session.begin():
                query = select(DataChunk).where(DataChunk.chunk_id == chunk_id)
                result = await session.execute(query)
                chunk = result.scalar_one_or_none()
            return chunk
        
    async def insert_many_chunks(self,chunks:list, batch_size:int=100):
        async with self.db_client() as session:
            async with session.begin():
                for i in range(0, len(chunks), batch_size):
                    batch = chunks[i:i + batch_size]
                    session.add_all(batch)
        return len(chunks)
    
    async def replace_asset_chunks(self, asset_id: int, chunks: list) -> int:
        """Swap a file's chunks for a new set in one transaction.

        Processing the same file twice therefore never duplicates its chunks, and a
        failed insert leaves the previous ones untouched.
        """
        async with self.db_client() as session:
            async with session.begin():
                await session.execute(delete(DataChunk).where(DataChunk.chunk_asset_id == asset_id))
                session.add_all(chunks)
        return len(chunks)

    async def delete_chunks_by_project_id(self, project_id: str):
        async with self.db_client() as session:
            async with session.begin():
                result = await session.execute(
                    delete(DataChunk).where(DataChunk.chunk_project_id == project_id)
                )
        return result.rowcount

    async def delete_chunks_by_asset_id(self, asset_id: int):
        # A processed file's chunks reference its asset (FK), so they must be removed
        # before the asset itself can be deleted.
        async with self.db_client() as session:
            async with session.begin():
                result = await session.execute(
                    delete(DataChunk).where(DataChunk.chunk_asset_id == asset_id)
                )
        return result.rowcount

    async def get_chunk_ids_by_asset_id(self, asset_id: int) -> list[int]:
        async with self.db_client() as session:
            result = await session.execute(
                select(DataChunk.chunk_id).where(DataChunk.chunk_asset_id == asset_id)
            )
            return list(result.scalars().all())

    async def get_chunks_after(self, project_id: int, after_chunk_id: int = 0, limit: int = 100):
        """Next chunks in id order. Unlike OFFSET paging, this cannot skip or repeat rows."""
        async with self.db_client() as session:
            result = await session.execute(
                select(DataChunk)
                .where(DataChunk.chunk_project_id == project_id, DataChunk.chunk_id > after_chunk_id)
                .order_by(DataChunk.chunk_id)
                .limit(limit)
            )
            return result.scalars().all()

    async def get_chunks_by_project_id(self, project_id: str,page_number:int=1,page_size:int=10):
        async with self.db_client() as session:
            async with session.begin():
                query = select(DataChunk).where(DataChunk.chunk_project_id == project_id).order_by(DataChunk.chunk_id).offset((page_number-1)*page_size).limit(page_size)
                result = await session.execute(query)
                chunks = result.scalars().all()
            return chunks
    async def get_chunks_count_by_project_id(self, project_id):
        count = 0
        async with self.db_client() as session:
            async with session.begin():
                query = select(func.count(DataChunk.chunk_id)).where(DataChunk.chunk_project_id == project_id)
                result = await session.execute(query)
                count = result.scalar()
            return count

    async def get_chunk_counts_by_asset(self, project_id) -> dict:
        """Map asset_id -> number of chunks for a project (one grouped query).

        Lets the file listing show per-file processing status without N queries.
        Files with zero chunks simply won't appear in the map (treat as 0).
        """
        async with self.db_client() as session:
            async with session.begin():
                query = (
                    select(DataChunk.chunk_asset_id, func.count(DataChunk.chunk_id))
                    .where(DataChunk.chunk_project_id == project_id)
                    .group_by(DataChunk.chunk_asset_id)
                )
                result = await session.execute(query)
                return {asset_id: count for asset_id, count in result.all()}
