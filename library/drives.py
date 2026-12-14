from library.database.manage import get_session
from library.database import tables
from library import instances
import uuid

def save_drive(drive_path: str, machine_id: str) -> str:
    """Registers a drive in the database and returns its uuid."""
    with get_session() as session:
        existing = (
            session.query(tables.drive_record)
            .filter_by(directory=drive_path, machine_id=machine_id)
            .one_or_none()
        )
        if existing:
            return existing.identifier

        drive_id = str(uuid.uuid4())
        session.add(
            tables.drive_record(
                identifier=drive_id,
                machine_id=machine_id,
                directory=drive_path
            )
        )
        session.commit()

    return drive_id

def get_drives() -> list[instances.drive]:
    with get_session() as session:
        records = session.query(tables.drive_record).all()
        # Copy the values out before the session closes.
        rows = [(r.directory, r.identifier, r.machine_id) for r in records]

    return [instances.drive(path, drive_uuid, machine_id) for path, drive_uuid, machine_id in rows]