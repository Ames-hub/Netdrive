from library.database.manage import get_session
from library.database import tables
from library import helpers
import threading
import requests
import logging
import shutil
import queue
import math
import uuid
import os

ROOT_DIR = helpers.get_root_dir()
config_dir = os.path.join(ROOT_DIR, "settings.json")
local_machine_id = helpers.get_local_machine_id()
STREAM_BLOCK_SIZE = 64 * 1024  # Bytes held in RAM at a time while streaming a download.
DRIVE_RESERVE_BYTES = 2_000_000_000  # Never fill a drive past this much free space.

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
        self.determine_open_space()

    def determine_open_space(self):
        if self.machine.identifier == local_machine_id:
            if os.path.isdir(self.path):
                self.online = True
                self.free = shutil.disk_usage(self.path).free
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
                self.determine_open_space()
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
            self.determine_open_space()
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
                self.determine_open_space()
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

class array_writer:
    """
    Incrementally writes a file across multiple drives.

    Uses a bounded queue and a background worker so that incoming data
    can be written directly to local or remote drives without storing
    the complete upload in memory or on a temporary file.
    """

    QUEUE_SIZE = 8

    def __init__(self, storage_array: array, file_id: str):
        self.array = storage_array
        self.file_id = file_id

        self.drives = [
            (target_drive, target_drive.free - DRIVE_RESERVE_BYTES)
            for target_drive in storage_array.drives
            if target_drive.online
            and target_drive.free > DRIVE_RESERVE_BYTES
        ]
        logging.info(
            f"Upload {self.file_id}: {len(self.drives)} drives available, %.2f GB total usable capacity",
            sum(capacity for _, capacity in self.drives) / (1024 ** 3)
        )

        self.drive_index = 0
        self.current_drive = None
        self.remaining_capacity = 0

        self.queue = None
        self.worker = None
        self.worker_finished = None
        self.worker_result = False
        self.worker_error = None

        self.completed_drives = []
        self.total_written = 0

        self.finished = False
        self.aborted = False

        if not self.drives:
            raise OSError("There are no drives available for a file upload.")

    def _start_drive(self):
        """
        Starts writing to the next available drive.
        """
        if self.drive_index >= len(self.drives):
            raise OSError("There is not enough available storage for this upload.")

        target_drive, capacity = self.drives[self.drive_index]
        logging.info(f"Upload {self.file_id}: selecting drive {target_drive.uuid} with %.2f GB available", capacity / (1024 ** 3))

        self.current_drive = target_drive
        self.remaining_capacity = capacity

        self.queue = queue.Queue(maxsize=self.QUEUE_SIZE)
        self.worker_finished = threading.Event()
        self.worker_result = False
        self.worker_error = None

        self.worker = threading.Thread(
            target=self._write_worker,
            daemon=True
        )
        self.worker.start()

    def _queue_blocks(self):
        """
        Generator consumed by drive.write_stream().
        """
        while True:
            block = self.queue.get()

            try:
                if block is None:
                    return

                yield block
            finally:
                self.queue.task_done()

    def _write_worker(self):
        """
        Sends queued blocks to the current drive.
        """
        blocks = self._queue_blocks()

        try:
            self.worker_result = self.current_drive.write_stream(
                blocks,
                file_id=self.file_id
            )

        except Exception as err:
            self.worker_error = err
            logging.error(
                "An error occurred while writing an upload to a drive.",
                exc_info=err
            )

        finally:
            blocks.close()

            # Release any blocks that were queued but never consumed.
            while True:
                try:
                    self.queue.get_nowait()
                    self.queue.task_done()
                except queue.Empty:
                    break

            self.worker_finished.set()

    def _enqueue(self, block):
        """
        Adds a block to the queue, applying backpressure if the drive
        cannot consume data quickly enough.
        """
        while True:
            if self.worker_finished.is_set():
                if self.worker_error:
                    raise OSError("The drive encountered an error during upload.") from self.worker_error

                if not self.worker_result:
                    raise OSError("The drive failed to write the upload.")

                raise OSError("The drive stopped accepting upload data unexpectedly.")

            try:
                self.queue.put(block, timeout=0.1)
                return
            except queue.Full:
                continue

    def _finish_drive(self):
        """
        Finishes the current drive's portion and waits for its write to complete.
        """
        if self.current_drive is None:
            return

        target_drive = self.current_drive

        if not self.worker_finished.is_set():
            self._enqueue(None)

        self.worker.join()

        if self.worker_error:
            raise OSError("The drive encountered an error during upload.") from self.worker_error

        if not self.worker_result:
            raise OSError("The drive failed to write its portion of the upload.")

        self.completed_drives.append(target_drive)

        self.current_drive = None
        self.remaining_capacity = 0
        self.queue = None
        self.worker = None
        self.worker_finished = None

        self.drive_index += 1

    def write(self, data: bytes) -> int:
        """
        Accepts incoming file data and distributes it across available drives.
        """
        if self.finished or self.aborted:
            raise ValueError("Cannot write to a closed upload.")

        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("Upload data must be bytes-like.")

        data = memoryview(data)
        written = 0

        try:
            while written < len(data):

                if self.current_drive is None:
                    self._start_drive()

                amount = min(
                    len(data) - written,
                    self.remaining_capacity,
                    STREAM_BLOCK_SIZE
                )

                if amount <= 0:
                    self._finish_drive()
                    continue

                block = bytes(data[written:written + amount])

                self._enqueue(block)

                written += amount
                self.total_written += amount
                self.remaining_capacity -= amount

                if self.remaining_capacity == 0:
                    self._finish_drive()

            return written

        except Exception:
            self.abort()
            raise

    def flush(self):
        """
        Checks for errors reported by the storage worker.

        Pending data is completed by finish().
        """
        if self.finished or self.aborted:
            return

        if self.worker_finished and self.worker_finished.is_set():
            if self.worker_error:
                raise OSError("The drive encountered an error during upload.") from self.worker_error

            if not self.worker_result:
                raise OSError("The drive failed to write the upload.")

    def finish(self) -> bool:
        """
        Completes the physical upload.

        Database registration is deliberately handled separately by
        NetdriveFilesystem.save_file(), so file metadata and part records
        can be committed together in one transaction.
        """
        if self.finished:
            return True

        if self.aborted:
            raise ValueError("Cannot finish an aborted upload.")

        try:
            # Empty files still need a physical chunk.
            if self.total_written == 0 and not self.completed_drives:
                self._start_drive()

            if self.current_drive is not None:
                self._finish_drive()

            # All physical writes succeeded. Database registration happens
            # later, alongside the file metadata transaction.
            self.finished = True
            return True

        except Exception as err:
            logging.error(
                "Failed to finalize a distributed file upload.",
                exc_info=err
            )

            self.abort()
            raise OSError("Failed to finalize the uploaded file.") from err

    def abort(self):
        """
        Stops the upload and deletes all chunks written so far.
        """
        if self.finished or self.aborted:
            return

        self.aborted = True

        # Stop the active worker before deleting its physical file.
        if self.current_drive is not None:
            target_drive = self.current_drive

            try:
                if self.worker and self.worker.is_alive():
                    if not self.worker_finished.is_set():
                        try:
                            self.queue.put(None, timeout=1)
                        except queue.Full:
                            pass

                    self.worker.join()

            except Exception as err:
                logging.error("Error stopping upload worker.", exc_info=err)

            try:
                target_drive.delete(self.file_id)
            except Exception as err:
                logging.error("Error deleting incomplete upload.", exc_info=err)

        # Remove every successfully completed portion.
        for target_drive in self.completed_drives:
            try:
                target_drive.delete(self.file_id)
            except Exception as err:
                logging.error("Error deleting incomplete upload.", exc_info=err)

        self.current_drive = None
        self.completed_drives.clear()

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
                    if drive.free - DRIVE_RESERVE_BYTES >= chunk_size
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
                if target_drive.free - DRIVE_RESERVE_BYTES >= chunk_size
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

    def create_writer(self, file_id: str | None = None):
        """
        Creates a streaming writer for a new file.

        Data is written directly to the registered drives without creating
        a temporary file or requiring the final file size.
        """
        if not self.drives:
            raise OSError("No drives have been registered with Netdrive!")

        if file_id is None:
            file_id = str(uuid.uuid4())

        return array_writer(self, file_id)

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