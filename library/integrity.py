from library.helpers import get_local_machine_id
from library.database.manage import get_session
from library.database.tables import part_record
from library import storage, parity
import hashlib
import logging

local_machine_id = get_local_machine_id()

def check_files():
    with get_session() as session:
        records = session.query(part_record).all()
        for record in records:
            drive = storage.drive(record.location)
            data = drive.read(record.file_id, record.sequence_number)
            if not data:
                current_sha256 = None
            else:
                current_sha256 = hashlib.sha256(data).hexdigest()
            if record.sha256 != current_sha256:
                pf = parity.parityfile(record.file_id)
                if pf.check_has_parity():
                    parity.repair_queue.put(record.file_id)
                    logging.info(f"Damage detected for file '{record.file_id}', beginning parity reconstruction.")
                else:
                    logging.warning(f"Damage detected for file '{record.file_id}', no parity file to recreate data from.")