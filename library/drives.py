from library.database.manage import get_session
from library.database import tables
from library import storage
import secrets
import uuid

GIGABYTE_BYTES = 1000000000

def save_drive(drive_path: str, machine_id: str, label: str=None, for_replication:bool=False, for_parity:bool=False, max_usage:int=100) -> str:
    """Registers a drive in the database and returns its uuid."""
    # TODO: Make this check the machine where the drive is supposed to exist to ensure the drive directory DOES exist.
    with get_session() as session:
        existing = (
            session.query(tables.drive_record)
            .filter_by(directory=drive_path, machine_id=machine_id)
            .one_or_none()
        )
        if existing:
            return existing.identifier

        if for_parity and for_replication:
            raise AttributeError("Cannot be both a replication and parity drive!")

        if label is None:
            label = str(secrets.token_hex(3))
        drive_id = str(uuid.uuid4())
        session.add(
            tables.drive_record(
                identifier=drive_id,
                machine_id=machine_id,
                directory=drive_path,
                replication=for_replication,
                parity=for_parity,
                max_usage=max_usage,
                label=label,
            )
        )
        session.commit()

    return drive_id

def delete_drive(drive_id:str) -> bool:
    with get_session() as session:
        existing_drive = (
            session.query(tables.drive_record)
            .filter(tables.drive_record.identifier == drive_id)
            .one_or_none()
        )
        if not existing_drive:
            return False

        session.delete(existing_drive)
        session.commit()
    return True
    
def get_drives(
        allow_parity_drives:bool=False,
        allow_replication_drives:bool=False,
        exclude:list[str]=[],
        allow_untrusted:bool=False
    ) -> list[storage.drive]:
    
    with get_session() as session:
        records = session.query(tables.drive_record)
        
        if not allow_parity_drives:
            records = records.filter(tables.drive_record.parity == False)
        if not allow_replication_drives:
            records = records.filter(tables.drive_record.replication == False)
        if not allow_untrusted:
            records = records.filter(tables.drive_record.trustworthy == True)

        for drive_id in exclude:
            records = records.filter(tables.drive_record.identifier != drive_id)

        records = records.all()

        # Copy the values out before the session closes.
        rows = [(r.directory, r.identifier, r.machine_id) for r in records]

    return [storage.drive(drive_uuid) for _, drive_uuid, _ in rows]

def get_parity_drives():
    with get_session() as session:
        drives = (
            session.query(tables.drive_record)
            .filter(tables.drive_record.parity == True)
            .all()
        )
    return [
        storage.drive(d.identifier) for d in drives
    ]

def get_free_parity_drive(parity_drives: list[storage.drive]) -> storage.drive | None:
    """
    Returns the parity drive with the most available storage
    """
    # TODO: Check this works as intended
    best = max(parity_drives, key=lambda d: d.available_bytes, default=None)
    if best is None or best.unwritten_bytes < GIGABYTE_BYTES or best.available_bytes < 0:
        return None
    return best