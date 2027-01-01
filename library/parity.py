from library.database.manage import get_session
from datetime import datetime, timedelta
from library.database import tables
from library import storage, drives
from zfec import Encoder, Decoder
from sqlalchemy import or_
import asyncio
import hashlib
import logging
import queue

last_run = datetime.min
run_counts = 250
# How many parts a file is split into while generating parity.
DATA_BLOCKS = 4

repair_queue = queue.SimpleQueue()
parity_make_queue = queue.SimpleQueue()

def check_okay():
    """
    Checks if the parity config is okay. This returns True if parity is disabled, but otherwise is meant to be.
    Returns false if parity is impossible, but meant to be available.
    """
    parity_drives = drives.get_parity_drives()
    # If there's some parity drives set, but none are free, return False
    if len(parity_drives) > 0:
        drive = drives.get_free_parity_drive(parity_drives)
        if not drive:
            logging.warning("No parity drive is free for usage! Please add more to fix this problem.")
            return False

    # If there's parity drives, but one or more of the parity drive's machine is not responding, return false.
    for drive in parity_drives:
        if not drive.online:
            logging.warning(f"Parity drive {drive.uuid} is not responding! Lots of data is unlikely to be able to be reconstructed.")
            return False

    return True

def check_available():
    """
    Checks if there's space to write parity files to, or parity drives to write into. 
    """
    parity_drives = drives.get_parity_drives()
    if not len(parity_drives) > 0:
        return False
    drive = drives.get_free_parity_drive(parity_drives)
    if not drive:
        return False
    return True

async def parity_worker():
    """
    A bot that constantly checks files to see if they have parity files that need to be made, and 
    """
    logging.info("Parity worker awake!")
    # Checks if the last run happened less than some hours ago
    running = True
    global last_run, run_counts
    while running:
        # Make sure there are some parity drives to even use in the first place
        if not check_available():
            await asyncio.sleep(120)
            continue

        # Repair whatever files need repair
        try:
            file_id = repair_queue.get_nowait()
            pf = parityfile(file_id)
            if pf.check_has_parity():
                await asyncio.to_thread(pf.reconstruct_file)
            else:
                logging.warning(f"Cannot use parity to repair file for file under ID {file_id} as parity file is missing.")
        except queue.Empty:
            pass

        # Make whatever files need their parity files
        try:
            file_id = parity_make_queue.get_nowait()
            pf = parityfile(file_id)
            if not pf.check_has_parity():
                await asyncio.to_thread(pf.create_parity)
        except queue.Empty:
            pass

        # The bot's main "Check everything" loop
        try:
            if datetime.now() - last_run < timedelta(hours=6):
                continue

            week_ago = datetime.now() - timedelta(days=7)

            with get_session() as session:
                # Every 250 runs, run a full scan of all files instead of just recent ones.
                if run_counts >= 250:
                    all_files = (
                        session.query(tables.file_record)
                        .all()
                    )
                    run_counts = 0
                else:
                    # Get files modified or made this week
                    all_files = (
                        session.query(tables.file_record)
                        .filter(
                            or_(
                                tables.file_record.creation_time > week_ago,
                                tables.file_record.last_modified > week_ago
                            )
                        )
                        .all()
                    )

            results = []
            # For each file, check if its got a parity file, and if not, add one.
            for file in all_files:
                pf = parityfile(file.identifier)
                has_parity = pf.check_has_parity()
                if not has_parity:
                    success = pf.create_parity()
                    logging.info(f"Parity worker created parity for file {file.identifier}")
                    results.append({"file": file.identifier, "success": success})

            for result in results:
                if not result['success']:
                    logging.warning(f"Worker tried and failed to create a parity file for file under ID {result['file']}")

            last_run = datetime.now()
            run_counts += 1
        except KeyboardInterrupt:
            running = False
    return True

class parityfile:
    def __init__(self, file_id:str):
        self.parity_drives = drives.get_parity_drives()
        self.parity_drive_count = len(self.parity_drives)
        self.file_id = file_id

    def check_has_parity(self):
        with get_session() as session:
            record = (
                session.query(tables.parity_record)
                .filter(tables.parity_record.file_id == self.file_id)
                .first()
            )
            # TODO: have this physically verify that the parity file exists
        return record is not None

    def get_parity_enabled(self) -> bool:
        return self.parity_drive_count > 0  # Parity enabled if drive count > 0

    def delete(self):
        with get_session() as session:
            records = (
                session.query(tables.parity_record)
                .filter(tables.parity_record.file_id == self.file_id)
                .all()
            )
            for file in records:
                try:
                    drive = storage.drive(file.location)
                    drive.delete(file.parity_id, file.sequence_number)
                except storage.errors.DriveNotFound:
                    pass
                session.delete(file)
        return True
    
    def create_parity(self) -> bool:
        """
        Builds and saves parity one group of parts at a time.
        """
        with get_session() as session:
            parts = (
                session.query(tables.part_record)
                .filter(tables.part_record.file_id == self.file_id)
                .order_by(tables.part_record.sequence_number)
                .all()
            )

        if not parts:
            return False

        parity_id = storage.gen_file_id()
        parity_count = self.parity_drive_count
        records = []

        for group, start in enumerate(range(0, len(parts), DATA_BLOCKS)):
            blocks = []
            for part in parts[start:start + DATA_BLOCKS]:
                parts_drive = storage.drive(part.location)
                data = parts_drive.read(
                    file_id=self.file_id, sequence_id=part.sequence_number
                )
                if not data:
                    return False
                blocks.append(data)

            k = len(blocks)  # The last group may have fewer parts
            size = max(len(block) for block in blocks)
            blocks = [block.ljust(size, b"\x00") for block in blocks]
            parity_blocks = Encoder(k, k + parity_count).encode(
                blocks, list(range(k, k + parity_count))
            )

            used = set()  # Each parity block in a group goes on a different drive
            for index, parity_block in enumerate(parity_blocks):
                available = [d for d in self.parity_drives if d.uuid not in used]
                drive = drives.get_free_parity_drive(available)
                if not drive:
                    return False

                sequence = group * parity_count + index
                if not drive.write(parity_block, file_id=parity_id, sequence_id=sequence, write_record=False):
                    return False

                used.add(drive.uuid)
                records.append(tables.parity_record(
                    parity_id=parity_id,
                    file_id=self.file_id,
                    location=drive.uuid,
                    sequence_number=sequence,
                    parity_count=parity_count,
                ))

        # Only record parity once every block has been written.
        with get_session() as session:
            session.add_all(records)
            session.commit()
        return True

    def reconstruct_file(self) -> bool:
        """
        Rebuilds any missing or corrupted data parts, one group at a time.
        """
        with get_session() as session:
            parts = (
                session.query(tables.part_record)
                .filter(tables.part_record.file_id == self.file_id)
                .order_by(tables.part_record.sequence_number)
                .all()
            )
            parity = (
                session.query(tables.parity_record)
                .filter(tables.parity_record.file_id == self.file_id)
                .all()
            )

        if not parts or not parity:
            logging.warning(f"Nothing to rebuild file {self.file_id} from")
            return False

        parity_count = parity[0].parity_count  # May differ from today's drive count
        success = True

        for group, start in enumerate(range(0, len(parts), DATA_BLOCKS)):
            group_parts = parts[start:start + DATA_BLOCKS]
            k = len(group_parts)
            good = {}  # zfec block number ->  bytes
            missing = []
            used = set()  # Drives already holding a good part of this group

            for number, part in enumerate(group_parts):
                data = storage.drive(part.location).read(self.file_id, part.sequence_number)
                if data is not False and hashlib.sha256(data).hexdigest() == part.sha256:
                    good[number] = data
                    used.add(part.location)
                else:
                    missing.append(number)

            if not missing:
                continue

            for record in parity:
                if len(good) == k:
                    break
                if record.sequence_number // parity_count != group:
                    continue
                data = storage.drive(record.location).read(record.parity_id, record.sequence_number)
                if data:
                    good[k + record.sequence_number % parity_count] = data

            if len(good) < k:
                logging.error(f"Too many blocks lost in group {group} of file {self.file_id}")
                success = False
                continue

            numbers = list(good)
            size = max(len(block) for block in good.values())
            blocks = [good[n].ljust(size, b"\x00") for n in numbers]
            decoded = Decoder(k, k + parity_count).decode(blocks, numbers)

            for number in missing:
                part = group_parts[number]
                data = self.trim(decoded[number], part.sha256)
                if data is None or not self.restore_part(part, data, used):
                    success = False

        if success:
            logging.info(f"Successfully reconstructed file under ID {self.file_id} using parity data.")
        return success

    def trim(self, data: bytes, expected: str) -> bytes | None:
        """Removes zero padding by finding the length that matches the part's hash."""
        if hashlib.sha256(data).hexdigest() == expected:
            return data

        start = len(data.rstrip(b"\x00"))
        digest = hashlib.sha256(memoryview(data)[:start])
        for length in range(start, len(data)):
            if digest.hexdigest() == expected:
                return data[:length]
            digest.update(b"\x00")
        return None

    def restore_part(self, part, data: bytes, used: set) -> bool:
        with get_session() as session:
            records = (
                session.query(tables.drive_record)
                .filter(
                    tables.drive_record.parity.is_(False),
                    tables.drive_record.replication.is_(False),
                )
                .all()
            )

        candidates = [storage.drive(r.identifier) for r in records]
        candidates = [
            d for d in candidates
            if d.online and d.available_bytes - storage.DRIVE_RESERVE_BYTES >= len(data)
        ]
        candidates.sort(key=lambda d: (d.uuid in used, -d.free))

        for target in candidates:
            if target.write(data, self.file_id, part.sequence_number, write_record=False):
                with get_session() as session:
                    session.query(tables.part_record).filter(
                        tables.part_record.part_id == part.part_id
                    ).update({"location": target.uuid})
                    session.commit()
                used.add(target.uuid)
                return True

        logging.error(f"No drive could take the rebuilt part of file {self.file_id}")
        return False