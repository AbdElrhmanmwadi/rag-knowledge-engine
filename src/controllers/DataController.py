import os

from .BaseController import BaseController
from .ProjectController import ProjectController
from fastapi import UploadFile
from helpers.file_registry import is_supported_content_type, is_supported_file
from models import ResponseStatus
import re
class DataController(BaseController):
    def __init__(self):
        super().__init__()
    async def validate_uploaded_file(self, file: UploadFile):
        file_name = file.filename or ""

        if not is_supported_file(file_name):
            return False, ResponseStatus.FILE_TYPE_NOT_SUPPORTED.value

        if not is_supported_content_type(file_name, file.content_type):
            return False, ResponseStatus.FILE_TYPE_NOT_SUPPORTED.value

        # Content-Length / UploadFile.size is client-controlled or may be absent.
        # The route also enforces this cap while streaming the body to disk.
        file_size = file.size
        if file_size is not None and file_size > self.app_settings.FILE_MAX_SIZE*1024*1024:
            return False, ResponseStatus.FILE_SIZE_EXCEEDED.value

        return True, ResponseStatus.FILE_VALIDATED_SUCCESS.value
    

    
        
    def generate_unique_file_Path(self, orig_file_name: str, project_id: str):

        random_key = self.generate_random_string()
        project_path = ProjectController().get_project_files_path(project_id=project_id)

        cleaned_file_name = self.get_clean_file_name(
            orig_file_name=orig_file_name
        )

        new_file_path = os.path.join(
            project_path,
            random_key + "_" + cleaned_file_name
        )

        while os.path.exists(new_file_path):
            random_key = self.generate_random_string()
            new_file_path = os.path.join(
                project_path,
                random_key + "_" + cleaned_file_name
            )

        return new_file_path,random_key + "_" + cleaned_file_name

    def get_clean_file_name(self, orig_file_name: str):

        # Spaces become underscores, so the name stays readable.
        name = re.sub(r"\s+", "_", orig_file_name.strip())
        stem, extension = os.path.splitext(re.sub(r"[^\w.-]", "", name))
        # File systems allow 255 bytes and an Arabic letter takes two.
        return stem[:100] + extension
