from library.database.manage import get_session
from library.database import tables
from library import helpers
import requests
import logging
import shutil
import math
import uuid
import os

ROOT_DIR = helpers.get_root_dir()
config_dir = os.path.join(ROOT_DIR, "settings.json")
local_machine_id = helpers.get_local_machine_id()
STREAM_BLOCK_SIZE = 64 * 1024  # Bytes held in RAM at a time while streaming a download.

def read_range(source, start: int, length: int, block_size: int = STREAM_BLOCK_SIZE):
    """
    Yield `length` bytes of a seekable file object, starting at `start`, one block at a time.
    """
    source.seek(start)
    remaining = length

    while remaining > 0:
        block = source.read(min(block_size, remaining))

        if not block:
            raise OSError("The upload ended before all of its bytes could be read.")

        remaining -= len(block)
        yield block

class drive:
    def __init__(self, directory: str, drive_uuid: str, machine_id: str):
        self.path = directory
        self.uuid = drive_uuid
        self.machine = machine(machine_id)
        self.online = False
        self.free = 0

        if self.machine.identifier == local_machine_id:
            if os.path.isdir(directory):
                self.online = True
                self.free = shutil.disk_usage(directory).free
        elif self.machine.host:
            # The folder lives on another machine, so ask that machine how much room is left.
            try:
                response = requests.get(f"{self.machine.host}/chunk-usage/{self.uuid}", timeout=5)
                if response.status_code == 200:
                    self.online = True
                    self.free = response.json()["free"]
            except (requests.RequestException, ValueError, KeyError):
                pass

        self.low_storage = self.free < 15_000_000_000  # Low storage = true if less than 15GB free.

    def get_record(self) -> tables.drive_record:
        with get_session() as session:
            record = (
                session.query(tables.drive_record)
                .filter(tables.drive_record.directory == self.path)
                .one_or_none()
            )
        return record

    def delete(self, file_id: str):
        file_path = os.path.join(self.path, file_id)

        if self.machine.identifier == local_machine_id:
            try:
                os.remove(file_path)
                return True
            except FileNotFoundError:
                return True
            except OSError as err:
                logging.error("OS Error attempting to delete file", exc_info=err)
                return False

        try:
            response = requests.delete(
                f"{self.machine.host}/chunk/{self.uuid}/{file_id}",
                timeout=30
            )
            # TODO: Make this log if status code is not 200 or 404
            return response.status_code in (200, 404)
        except requests.RequestException as err:
            logging.error("Error attempting to make remote machine delete file", exc_info=err)
            return False

    def read(self, file_id: str):
        file_path = os.path.join(self.path, file_id)
        if self.machine.identifier == local_machine_id:
            with open(file_path, "rb") as f:
                try:
                    data = f.read()
                except Exception as err:
                    logging.error("Error attempting to read file", exc_info=err)
                    return False
        else:
            response = requests.get(f"{self.machine.host}/chunk/{self.uuid}/{file_id}", timeout=30)
            if response.status_code != 200:
                logging.error(f"There was an {response.status_code} error attempting to read a file from a remote machine")
                return False
            return response.content
        
        return data

    def iter_read(self, file_id: str, block_size: int = STREAM_BLOCK_SIZE):
        """
        Yield this drive's piece of a file one block at a time instead of loading it all at once.
        """
        if self.machine.identifier == local_machine_id:
            with open(os.path.join(self.path, file_id), "rb") as f:
                while True:
                    block = f.read(block_size)

                    if not block:
                        break

                    yield block
        else:
            response = requests.get(
                f"{self.machine.host}/chunk/{self.uuid}/{file_id}",
                stream=True,
                timeout=30
            )

            try:
                if response.status_code != 200:
                    raise OSError(f"Remote machine returned {response.status_code} when streaming a chunk")

                for block in response.iter_content(chunk_size=block_size):
                    if block:
                        yield block
            finally:
                response.close()

    def write(self, chunk: bytes, file_id: str):
        """
        Write a binary piece of data to the drive. Make sure to write down the sequence that you had it write for later reconstruction.
        """
        file_path = os.path.join(self.path, file_id)
        if self.machine.identifier == local_machine_id:
            with open(file_path, "wb") as f:
                try:
                    f.write(chunk)
                except Exception as err:
                    logging.error("There was an error attempting to write to write a file to the file system", exc_info=err)
                    return False
            success = True
        else:
            try:
                response = requests.post(
                    f"{self.machine.host}/chunk/{self.uuid}/{file_id}",
                    data=chunk,
                    timeout=30
                )
            except requests.RequestException as err:
                logging.error("Error attempting to make remote machine write file", exc_info=err)
                return False
            # TODO: Make this log if status code is not 200
            success = response.status_code == 200
        
        return success

    def write_stream(self, blocks, file_id: str) -> bool:
        """
        Write this drive's piece of a file from a generator of byte blocks, without holding
        the whole piece in memory.
        """
        file_path = os.path.join(self.path, file_id)

        if self.machine.identifier == local_machine_id:
            try:
                with open(file_path, "wb") as f:
                    for block in blocks:
                        f.write(block)
            except OSError as err:
                logging.error("There was an error attempting to write a file to the file system", exc_info=err)

                try:
                    os.remove(file_path)
                except OSError:
                    pass

                return False

            return True

        try:
            # A generator body is sent with chunked transfer encoding, so no length is needed.
            response = requests.post(
                f"{self.machine.host}/chunk/{self.uuid}/{file_id}",
                data=blocks,
                timeout=30
            )
        except (requests.RequestException, OSError) as err:
            logging.error("Error attempting to make remote machine write file", exc_info=err)
            return False

        return response.status_code == 200

class array:
    def __init__(self, drives: list[drive]):
        self.drives = drives
        self.accepting_drives = None

    def write_file(self, file: bytes, file_id: str | None = None) -> bool:
        if not self.drives:
            logging.warning("No drives have been registered with Netdrive for a write to be done!")
            return False

        if self.accepting_drives is None:
            accepting_drives = self.drives.copy()

            while accepting_drives:
                chunk_size = math.ceil(len(file) / len(accepting_drives))
                available = [
                    drive for drive in accepting_drives
                    if drive.free >= chunk_size
                ]

                if len(available) == len(accepting_drives):
                    break

                accepting_drives = available

            self.accepting_drives = accepting_drives

        accepting_drives = self.accepting_drives

        if not accepting_drives:
            logging.warning("There are no accepting drives for a file write!")
            return False

        chunk_size = math.ceil(len(file) / len(accepting_drives))

        if file_id is None:
            file_id = str(uuid.uuid4())

        write_okays: list[drive] = []

        for i, drive in enumerate(accepting_drives):
            start = i * chunk_size
            end = start + chunk_size

            chunk = file[start:end]

            if not drive.write(chunk, file_id=file_id):
                logging.warning("A Drive write failed when trying to write a file, undoing the write.")
                for successful_drive in write_okays:
                    successful_drive.delete(file_id)
                return False

            write_okays.append(drive)

        # All chunks were successfully written. We now register their locations in the database.
        try:
            with get_session() as session:
                for sequence, drive in enumerate(write_okays):
                    record = tables.part_record(
                        file_id=file_id,
                        part_sequence=sequence,
                        location=drive.uuid
                    )
                    session.add(record)
                session.commit()
        except Exception as err:
            logging.error("Error attempting to save the part records of a file", exc_info=err)
            # Database registration failed. Clean up the written chunks.
            for successful_drive in write_okays:
                successful_drive.delete(file_id)

            return False

        return True

    def write_stream(self, source, size: int, file_id: str | None = None, block_size: int = STREAM_BLOCK_SIZE) -> bool:
        """
        Same job as write_file, but the data comes from a seekable file object of the given
        size, read one block at a time, so the whole file is never held in RAM.
        """
        if not self.drives:
            logging.warning("No drives have been registered with Netdrive for a write to be done!")
            return False

        accepting_drives = self.drives.copy()

        while accepting_drives:
            chunk_size = math.ceil(size / len(accepting_drives))
            available = [
                target_drive for target_drive in accepting_drives
                if target_drive.free >= chunk_size
            ]

            if len(available) == len(accepting_drives):
                break

            accepting_drives = available

        if not accepting_drives:
            logging.warning("There are no accepting drives for a file write!")
            return False

        chunk_size = math.ceil(size / len(accepting_drives))

        if file_id is None:
            file_id = str(uuid.uuid4())

        write_okays = []

        for i, target_drive in enumerate(accepting_drives):
            start = i * chunk_size
            length = max(0, min(chunk_size, size - start))

            blocks = read_range(source, start, length, block_size)

            if not target_drive.write_stream(blocks, file_id=file_id):
                logging.warning("A Drive write failed when trying to write a file, undoing the write.")
                for successful_drive in write_okays:
                    successful_drive.delete(file_id)
                return False

            write_okays.append(target_drive)

        # All chunks were successfully written. We now register their locations in the database.
        try:
            with get_session() as session:
                for sequence, target_drive in enumerate(write_okays):
                    record = tables.part_record(
                        file_id=file_id,
                        part_sequence=sequence,
                        location=target_drive.uuid
                    )
                    session.add(record)
                session.commit()
        except Exception as err:
            logging.error("Error attempting to save the part records of a file", exc_info=err)
            for successful_drive in write_okays:
                successful_drive.delete(file_id)

            return False

        return True

    def read_file(self, file_id: str) -> bytes | None:
        with get_session() as session:
            records = (
                session.query(tables.part_record)
                .filter_by(file_id=file_id)
                .order_by(tables.part_record.part_sequence.asc())
                .all()
            )

            if not records:
                return None

            # Copy the information before closing the session.
            parts = [
                (record.part_sequence, record.location)
                for record in records
            ]

        # Create a lookup table for our available drives.
        drive_lookup = {
            drive.uuid: drive
            for drive in self.drives
        }

        chunks = []

        # TODO: Make this refuse to read a file if any drive is offline (and no data parity exists from which to grab the missing data)
        for sequence, location in parts:
            target_drive = drive_lookup.get(location)

            if target_drive is None:
                return None

            chunk = target_drive.read(file_id)

            if chunk is False or chunk is None:
                return None

            chunks.append((sequence, chunk))

        # Reconstruct the original file.
        chunks.sort(key=lambda part: part[0])

        return b"".join(chunk for _, chunk in chunks)

    def iter_file(self, file_id: str, block_size: int = STREAM_BLOCK_SIZE):
        """
        This will make a generator that yields a file's bytes one block at a time, part by part in
        sequence order. Make sure that the database lookup and drive checks always happen immediately, so a missing
        file or drive returns None here instead of failing halfway through a transfer or smth
        """
        with get_session() as session:
            records = (
                session.query(tables.part_record)
                .filter_by(file_id=file_id)
                .order_by(tables.part_record.part_sequence.asc())
                .all()
            )

            if not records:
                return None

            parts = [
                (record.part_sequence, record.location)
                for record in records
            ]

        drive_lookup = {
            drive.uuid: drive
            for drive in self.drives
        }

        targets = []

        for sequence, location in parts:
            target_drive = drive_lookup.get(location)

            if target_drive is None:
                return None

            targets.append(target_drive)

        def blocks():
            for target_drive in targets:
                yield from target_drive.iter_read(file_id, block_size)

        return blocks()

    def delete_file(self, file_id: str) -> bool:
        with get_session() as session:
            records = (
                session.query(tables.part_record)
                .filter_by(file_id=file_id)
                .all()
            )

            if not records:
                logging.warning(f"Attempted to delete a file with ID {file_id} that did not exist in the database.")
                return False

            locations = [record.location for record in records]

        drive_lookup = {
            drive.uuid: drive
            for drive in self.drives
        }

        success = True

        for location in locations:
            target_drive = drive_lookup.get(location)

            if target_drive is None:
                success = False
                continue

            try:
                if not target_drive.delete(file_id):
                    success = False
            except Exception as err:
                logging.error("Error attempting to delete a file", exc_info=err)
                success = False

        # Only remove database records if every chunk was deleted.
        if success:
            with get_session() as session:
                session.query(tables.part_record) \
                    .filter_by(file_id=file_id) \
                    .delete()
                session.commit()

        return success

class machine:
    def __init__(self, machine_id: str):
        self.identifier = machine_id
        self.record = self.get_data()
        # Only needed to reach drives on OTHER machines.
        self.host = self.record.host if self.record else None

    def get_data(self):
        with get_session() as session:
            record = (
                session.query(tables.machine_record)
                .filter(tables.machine_record.identifier == self.identifier)
                .one_or_none()
            )
        return record