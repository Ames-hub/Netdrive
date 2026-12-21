from library.helpers import get_local_machine_id
from library.database.manage import get_session
from library.database.tables import part_record
from library import storage

local_machine_id = get_local_machine_id()

def check_file_integrity():
    with get_session() as session:
        records = session.query(part_record).all()
        for record in records:
            drive = storage.drive(record.location)
            data = drive.read(record.file_id, record.sequence_number)
            # TODO: Finish this!
            raise NotImplementedError()