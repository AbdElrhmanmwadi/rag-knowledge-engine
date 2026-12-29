from abc import ABC,abstractmethod
from typing import List

from models.db_schemes.minirag.scheme.data_chunk import RetrievedDocument

class VectorDBInterface(ABC):
    
    @abstractmethod
    def connect(self):
        pass

    @abstractmethod
    def disconnect(self):
        pass

    @abstractmethod
    def is_collection_existed(self, collection_name: str) -> bool:
        pass

    @abstractmethod
    def list_all_collections(self) -> List:
        pass

    @abstractmethod
    def get_collection_info(self, collection_name: str) -> dict:
        pass

    @abstractmethod
    def delete_collection(self, collection_name: str):
        pass

    @abstractmethod
    def replace_collection(self, source_name: str, target_name: str):
        """Make source_name the new target_name, replacing the old one."""

    @abstractmethod
    def get_indexed_chunk_ids(self, collection_name: str) -> set[int]:
        """Ids of the chunks that already have a vector in the collection."""

    @abstractmethod
    def delete_records(self, collection_name: str, record_ids: list) -> None:
        """Remove the vectors of the given chunks."""

    @abstractmethod
    def create_collection(self, collection_name: str, 
                                embedding_size: int,
                                do_reset: bool = False):
        pass

    @abstractmethod
    def insert_one(self, collection_name: str, text: str, vector: list,
                         metadata: dict = None, 
                         record_id: str = None):
        pass

    @abstractmethod
    def insert_many(self, collection_name: str, texts: list, 
                          vectors: list, metadata: list = None, 
                          record_ids: list = None, batch_size: int = 50):
        pass

    @abstractmethod
    def search_by_vector(self, collection_name: str, vector: list, limit: int) ->list[RetrievedDocument]:
        pass
    

    