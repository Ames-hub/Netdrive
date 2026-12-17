from library import instances, drives as drive_conf
from library.database.manage import get_session
from library.database import tables
import mimetypes

class file_record:
    def __init__(self, file_id:str, ):
        self.file_id = file_id
        all_drives = drive_conf.get_drives()
        self.array = instances.array(all_drives)
        self.record = self.get_record()
        if not self.record:
            self.filename = None
            self.mime_type = None
            self.exists = False
        else:
            self.filename = self.record.filename
            self.mime_type = mimetypes.guess_type(self.filename)[0] or "application/octet-stream"
            self.exists = True

    def get_record(self) -> tables.file_record:
        with get_session() as session:
            record = (
                session.query(tables.file_record)
                .filter(tables.file_record.identifier == self.file_id)
                .one_or_none()
            )
            return record

    def write(self, file: bytes):
        if not self.exists:
            self.exists = True
        return self.array.write_file(file, self.file_id)

    def read(self):
        if not self.exists:
            return None
        return self.array.read_file(self.file_id)

    def write_stream(self, source, size: int):
        """
        Stores a file from a seekable file object of the given size without loading it into RAM.
        """
        if not self.exists:
            self.exists = True
        return self.array.write_stream(source, size, self.file_id)

    def delete(self):
        return self.array.delete_file(self.file_id)

    def stream(self):
        """
        Returns a generator yielding the file's bytes block by block, or None if the file
        does not exist or one of its parts cannot be reached.
        """
        if not self.exists:
            return None
        return self.array.iter_file(self.file_id)