from sqlalchemy.exc import OperationalError, IntegrityError
from library.database.manage import get_session
from library import helpers, drives, parity
from library.database import tables
import cachetools
import subprocess
import threading
import requests
import secrets
import logging
import hashlib
import shutil
import queue
import math
import uuid
import os

ROOT_DIR = helpers.get_root_dir()
config_dir = os.path.join(ROOT_DIR, "settings.json")
local_machine_id = helpers.get_local_machine_id()
IS_ROOT = os.geteuid() == 0

STREAM_BLOCK_SIZE = 256 * 1024  # 256kb. held in RAM at a time while streaming a download.
DRIVE_RESERVE_BYTES = 2_000_000_000  # Never fill a drive past this much free space.
DRIVE_BLOCK_SIZE = 256 * 1024 * 1024  # 256 mb. Controls how big blocks of a file are before moving to a new drive

existing_directories_cache = cachetools.TTLCache(60, 180)

def gen_file_id():
    """ Generates a standardised uuid4 for a file ID """
    return str(uuid.uuid4()).replace("-", "F")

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

class errors:
    class DriveTypeError(Exception):
        def __init__(self, msg:str):
            super().__init__(msg)
    class DriveNotFound(Exception):
        def __init__(self, *args):
            super().__init__(*args)
    class NoAvailableDrives(Exception):
        def __init__(self, *args):
            super().__init__(*args)
    class untrusted_drive(Exception):
        def __init__(self, *args):
            super().__init__(*args)
    class not_root(Exception):
        def __init__(self, *args):
            super().__init__(*args)

class drive:
    def __init__(self, drive_uuid: str):
        self.uuid = drive_uuid
        self.data = helpers.get_drive_data(drive_uuid)
        self.issues = []

        if not self.data:
            raise errors.DriveNotFound()

        if not self.data.trustworthy:
            self.issues.append(
                "This drive is not trusted by Netdrive due to drive health issues, and should be replaced. "
                "If this is in error, mark the drive as 'ignore smartctl' in netdrive config."
            )

        if self.data.label:
            self.label = self.data.label
        else:
            self.label = secrets.token_hex(3)  # Gens 6 key long label.
            success = self.set_label(self.label)
            if not success:
                logging.warning(f"Failed to auto-create a drive label for drive {drive_uuid}.")
        
        self.path = self.data.directory
        self.machine = machine(self.data.machine_id)

        # Run a smartctl health check if the program is running as root
        if IS_ROOT:
            health_test = self.smart_self_test()
            for warning_flag in ['electrical', 'servo', 'failure', 'read']:
                if warning_flag in health_test.status:
                    self.issues.append(f"Drive self-test for {health_test.device} has failed, replace that drive very soon!")
                    # Mark the drive as untrustworthy if its currently trusted.
                    if self.data.trustworthy is True:
                        with get_session() as session:
                            record = (
                                session.query(tables.drive_record)
                                .filter(tables.drive_record.identifier == self.uuid)
                                .one_or_none()
                            )
                            if not record:
                                raise errors.DriveNotFound()

                            record.trustworthy = False
                            session.commit()
                    break  # Don't mark the drive untrustworthy twice if two things failed

        # Ensure that the drive path exists.
        self.path_exists = self.check_directory_exists()

        self.online = False
        self.unwritten_bytes = 0
        self.determine_open_space()
        
        if self.available_bytes <= DRIVE_RESERVE_BYTES:
            self.issues.append("Drive below minimum reserved space")

    def destroy(self):
        """
        Delete the record of the drive so the drive does not exist anymore, be sure to evacuate drive before running this func.
        """
        success = drives.delete_drive(self.uuid)
        return success

    def smart_self_test(self) -> drive._test_result:
        if IS_ROOT:
            # Find the drive that holds this folder
            block_device_name = subprocess.check_output([
                "findmnt", "-no", "SOURCE", "--target", self.path
            ], text=True).strip()
            parent_device = subprocess.check_output([
                "lsblk", "-no", "PKNAME", block_device_name
            ], text=True).strip()
            del block_device_name

            self_tests = subprocess.run(
                ["smartctl", "-l", "selftest", f"/dev/{parent_device}"],
                capture_output=True, text=True
            )
            all_lines = self_tests.stdout.splitlines()[::-1]  # Get the list, and reverse it in order.
            # Find what the latest test is
            test_result = None
            for line in all_lines:
                # All lines detailing tests start with # in smartctl.
                if not line.startswith("#"):
                    continue
                # We're scanning in reverse order of lines, so the latest tests should come up first.
                # Take the first line that is for a test starting with a hash
                test_no_start_i = 2  # The index for where the number of the test starts.
                test_no_end_i = line.find("  ", test_no_start_i)
                test_number = int(line[test_no_start_i:test_no_end_i].strip())

                test_desc_start_i = test_no_end_i + 2
                test_desc_end_i = line.find("    ", test_desc_start_i)
                test_desc = line[test_desc_start_i:test_desc_end_i]

                test_status_start_i = test_desc_end_i + 4
                test_status_end_i = line.find("       ", test_status_start_i)
                test_status = line[test_status_start_i:test_status_end_i]
                break  # Exit after checking the latest entry
            else:
                #  There are no tests to check
                result = drive._test_result(
                    number=-1,
                    desc="No tests done",
                    status="no error",
                    device=parent_device
                )
                # Schedule that one be done
                test = subprocess.run(
                    ["smartctl", "-t", "long", f"/dev/{parent_device}"],
                    capture_output=True,
                    text=True
                )
                if test.returncode != 0:
                    self.issues.append(f"Failed to schedule SMART self-test for /dev/{parent_device}: {test.stderr}")
                return result

            test_result = drive._test_result(
                number=test_number,
                desc=test_desc,
                status=test_status.lower(),
                device=parent_device,
            )
            return test_result
        else:
            raise errors.not_root()

    class _test_result():
        def __init__(self, number, desc, status, device):
            self.number = number
            self.description = desc
            self.status = status
            self.device = device  # Device is the OS name for the drive, eg, /dev/sda

    async def evacuate(self):
        """
        Take all the files in this drive and move them elsewhere.
        Its a big task, always run in another thread.
        """
        if local_machine_id == self.machine.identifier:
            with get_session() as session:
                file_records = (
                    session.query(tables.part_record)
                    .filter(tables.part_record.location == self.uuid)
                    .all()
                )

            all_drives = drives.get_drives(exclude=[self.uuid], allow_untrusted=True)
            if not all_drives:
                raise errors.NoAvailableDrives()

            target_drive = None
            index = 0

            for file in file_records:
                # Pick each available drive in sequence
                if index > len(all_drives):
                    index = 0
                target_drive = all_drives[index]
                index += 1
                while target_drive.low_storage:
                    if index > len(all_drives):
                        index = 0
                    target_drive = all_drives[index]
                    index += 1
                
                file_part = self.read(file_id=file.file_id, sequence_id=file.sequence_number)
                # Delete it once its read into memory
                self.delete(file_id=file.file_id, sequence_id=file.sequence_number)
                # Writes it to another drive
                target_drive.write(file_part, file.file_id, sequence_id=file.sequence_number)

            return True
        else:
            response = requests.get(
                f"{self.machine.host}/evacuate-drive/{self.uuid}",
                timeout=3    
            )
            if response.status_code == 200:
                return True
            else:
                return False

    def check_directory_exists(self, bypass_cache:bool=False):
        cache = existing_directories_cache.get(self.data.directory, None)
        if cache:
            return cache

        if self.machine.identifier == local_machine_id:
            directory_exists = os.path.exists(self.data.directory)
            self.path_exists = directory_exists
            if not directory_exists:
                logging.warning(f"Drive path for drive {self.uuid} does not exist! Creating it now.")
                try:
                    os.makedirs(self.path)
                    directory_exists = True
                except (PermissionError, OSError):
                    logging.warning(f"Failed to create directory at {self.path} for drive {self.uuid}")
                    directory_exists = False
            existing_directories_cache[self.data.directory] = directory_exists
            return directory_exists
        else:
            try:
                response = requests.post(
                    f"{self.machine.host}/directory-exists",
                    timeout=2,
                    json={"path": self.data.directory}
                )
                if response.content != "exists" and response.status_code != 200:
                    existing_directories_cache[self.data.directory] = False
                    # TODO: Make this have the directory auto-create (if the user configured it to do so and the drive directory should exist)
                    logging.warning(f"Machine {self.machine.identifier} reports that drive path does not exist.")
                    self.issues.append("Drive's directory does not exist.")
                    self.path_exists = False
                    return False
            except requests.RequestException:
                self.issues.append("Cannot determine if the directory path exists")
                logging.warning(f"Error determining if drive directory exists")
                self.path_exists = False
                return False
            existing_directories_cache[self.data.directory] = True
            return True

    def set_label(self, label:str) -> bool:
        with get_session() as session:
            record = (
                session.query(tables.drive_record)
                .filter(tables.drive_record.label == label)
                .one_or_none()
            )
            if not record:
                record = (
                    session.query(tables.drive_record)
                    .filter(tables.drive_record.identifier == self.uuid)
                    .one_or_none()
                )
                # If not record, no other drive has that label.
                try:
                    record.label = label
                    session.commit()
                except IntegrityError:
                    logging.warning(f"Just tried to set label for drive {self.uuid} to '{label}', but it was already taken.")
                    return False
            else:
                return False

        return True

    def determine_open_space(self):
        """
        Everything here describes this drive only, not the disk it sits on
        """
        self.online = False
        self.total_bytes = 0  # This drive's share of the disk
        self.total_used_bytes = 0  # Size of the files in this drive's folder
        self.available_bytes = 0  # Share not yet used
        self.unwritten_bytes = 0  # What can actually be written right now

        if not self.path_exists:
            logging.warning(f"Path '{self.path}' for drive {self.uuid} does not exist, setting all byte availability data to 0.")
            # Can't let the function run beyond here if the path doesn't exist, or the function crashes.
            self.total_allowed_bytes = 0
            self.low_storage = True
            return 

        if self.machine.identifier == local_machine_id:
            try:
                usage = shutil.disk_usage(self.path)
                used = 0
                with os.scandir(self.path) as entries:
                    for entry in entries:
                        try:
                            if entry.is_file(follow_symlinks=False):
                                used += entry.stat(follow_symlinks=False).st_size
                        except FileNotFoundError:
                            pass  # Deleted while it was counting

                self.total_bytes = int(usage.total * (self.data.max_usage / 100))
                self.total_used_bytes = used
                self.available_bytes = max(0, self.total_bytes - used)
                # Other things on the disk can leave less room than the share allows
                self.unwritten_bytes = min(self.available_bytes, usage.free)
                self.online = True
            except OSError:
                logging.warning(f"Error determining open space for drive {self.uuid}, disabling drive", exc_info=True)

        elif self.machine.host:
            # The other machine has already worked out this drive's figures, so use them as they are
            try:
                response = requests.get(f"{self.machine.host}/chunk-usage/{self.uuid}", timeout=5)
                if response.status_code != 200:
                    if response.status_code == 404:
                        logging.warning(f"Cannot find the folder location of drive {self.uuid} on remote machine")
                    raise requests.RequestException()

                json_response = response.json()
                total = json_response["total"]
                used = json_response["used"]
                free = json_response["free"]
                available = json_response["available"]

                self.total_bytes = total
                self.total_used_bytes = used
                self.available_bytes = available
                self.unwritten_bytes = free
                self.online = True
            except (requests.RequestException, ValueError, KeyError):
                self.issues.append("Unable to determine open space in the drive.")
                logging.warning(f"Error determining open space for drive {self.uuid}, disabling drive")

        self.total_allowed_bytes = self.total_bytes
        self.low_storage = self.unwritten_bytes < 5_000_000_000  # Low storage = true if less than 5GB free.

    def get_record(self) -> tables.drive_record:
        with get_session() as session:
            record = (
                session.query(tables.drive_record)
                .filter(tables.drive_record.directory == self.path)
                .one_or_none()
            )
        return record

    def delete(self, file_id: str, sequence_id:int=None, autoclean:bool=True):
        if self.machine.identifier == local_machine_id:
            try:
                # Deletes all different parts for the file
                if sequence_id is None:
                    file_parts = os.listdir(self.path)
                    for file in file_parts:
                        if file.startswith(file_id):
                            file_path = os.path.join(self.path, file)
                            os.remove(file_path)
                else:
                    file_path = os.path.join(self.path, f"{file_id}-{sequence_id}")
                    os.remove(file_path)
                self.determine_open_space()

                if autoclean:
                    # Just incase somewhere else didn't clean up the database, we do it here.
                    with get_session() as session:
                        pf = parity.parityfile(file_id)
                        pf.delete()

                        record = session.query(tables.file_record)
                        record = record.filter(tables.file_record.identifier == file_id)
                        record.delete()

                        record = session.query(tables.part_record)
                        record = record.filter(tables.part_record.file_id == file_id)
                        record.delete()

                return True
            except FileNotFoundError:
                return True
            except OSError as err:
                logging.error("OS Error attempting to delete file", exc_info=err)
                return False
        else:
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

    def read(self, file_id: str, sequence_id: int) -> bytes | bool:
        """
        Reads a specific part of a file and returns its contents.
        """
        if self.machine.identifier == local_machine_id:
            file_path = os.path.join(self.path, f"{file_id}-{sequence_id}")

            try:
                if not os.path.exists(file_path):
                    logging.warning(f"Could not find sequence {sequence_id} for file {file_id}")
                    return False
                with open(file_path, "rb") as f:
                    return f.read()
            except OSError as err:
                logging.error("Error attempting to read file", exc_info=err)
                return False

        try:
            response = requests.get(
                f"{self.machine.host}/chunk/{self.uuid}/{file_id}/{sequence_id}",
                timeout=30
            )

            if response.status_code != 200:
                logging.error(f"Remote machine returned {response.status_code} when reading a file")
                return False

            return response.content

        except requests.RequestException as err:
            logging.error("Error attempting to read remote file", exc_info=err)
            return False

    def iter_read(self, file_id: str, sequence_id: int, block_size: int = STREAM_BLOCK_SIZE):
        """
        Yield a specific part of a file one block at a time.
        """
        if self.machine.identifier == local_machine_id:
            file_path = os.path.join(self.path, f"{file_id}-{sequence_id}")

            with open(file_path, "rb") as f:
                while True:
                    block = f.read(block_size)

                    if not block:
                        break

                    yield block
        else:
            response = requests.get(
                f"{self.machine.host}/chunk/{self.uuid}/{file_id}/{sequence_id}",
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

    def write(self, blocks, file_id: str, sequence_id: int, write_record:bool=True) -> bool:
        """
        Write this drive's piece of a file from a generator of byte blocks, without holding
        the whole piece in memory.
        """
        if isinstance(blocks, bytes):
            blocks = iter([blocks])

        if self.machine.identifier == local_machine_id:
            file_path = os.path.join(self.path, f"{file_id}-{sequence_id}")
            try:
                digest = hashlib.sha256()
                with open(file_path, "wb") as f:
                    for block in blocks:
                        f.write(block)
                        digest.update(block)
                self.determine_open_space()
            except OSError as err:
                logging.error("There was an error attempting to write a file to the file system", exc_info=err)

                try:
                    os.remove(file_path)
                except OSError:
                    pass

                return False

            if write_record:
                with get_session() as session:
                    try:
                        record = tables.part_record(
                            file_id=file_id,
                            sequence_number=sequence_id,
                            location=self.uuid,
                            sha256=digest.hexdigest()
                        )
                        session.add(record)
                        session.commit()
                    except (OperationalError, IntegrityError) as err:
                        logging.error("Error attempting to save part location for file", exc_info=err)
                        session.rollback()
                        return False

            return True
        
        try:
            response = requests.post(
                f"{self.machine.host}/chunk/{self.uuid}/{file_id}/{sequence_id}",
                data=blocks,
                timeout=30
            )

            if response.status_code != 200:
                logging.error(
                    "Remote drive write failed: drive=%s, machine=%s, "
                    "status=%s, response=%s",
                    self.uuid,
                    self.machine.identifier,
                    response.status_code,
                    response.text
                )
                return False
            return True
        except (requests.RequestException, OSError) as err:
            logging.error(
                "Error attempting to make remote machine write file",
                exc_info=err
            )
            return False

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
        self.sequence_id = 0

        self.drives = [
            (target_drive, target_drive.available_bytes)
            for target_drive in storage_array.drives
            if target_drive.online
            and target_drive.low_storage is False
        ]
        logging.info(
            f"Upload {self.file_id}: {len(self.drives)} drives available, %.2f GB total usable capacity",
            sum(capacity for _, capacity in self.drives) / (1024 ** 3)
        )

        self.drive_index = 0  # Next drive to try
        self.current_index = None  # Which entry of self.drives is being written right now
        self.current_drive = None
        self.remaining_capacity = 0  # Bytes left in the CURRENT part
        self.part_limit = 0  # Size limit given to the current part
        # Usable bytes left on each drive. Shrinks as parts are placed on it.
        self.capacities = [capacity for _, capacity in self.drives]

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
        # Round-robin: starting at drive_index, take the first drive that still has room.
        for offset in range(len(self.drives)):
            index = (self.drive_index + offset) % len(self.drives)
            if self.capacities[index] > 0:
                break
        else:
            raise OSError("There is not enough available storage for this upload.")

        target_drive = self.drives[index][0]
        capacity = self.capacities[index]
        logging.info(
            f"Upload {self.file_id}: part {self.sequence_id} -> drive {target_drive.uuid} "
            f"with %.2f GB available", capacity / (1024 ** 3)
        )

        self.current_index = index
        self.current_drive = target_drive
        self.part_limit = min(DRIVE_BLOCK_SIZE, capacity)
        self.remaining_capacity = self.part_limit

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
        Generator consumed by drive.write().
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
            self.worker_result = self.current_drive.write(
                blocks,
                file_id=self.file_id,
                sequence_id=self.sequence_id
            )
            self.sequence_id += 1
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
                    logging.error(
                        "Drive write returned False: drive=%s, machine=%s, file=%s",
                        self.current_drive.uuid,
                        self.current_drive.machine.identifier,
                        self.file_id
                    )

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

        # Take what this part used out of the drive's budget, then move to the next drive.
        self.capacities[self.current_index] -= self.part_limit - self.remaining_capacity
        self.drive_index = (self.current_index + 1) % len(self.drives)

        self.current_drive = None
        self.current_index = None
        self.remaining_capacity = 0
        self.part_limit = 0
        self.queue = None
        self.worker = None
        self.worker_finished = None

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
        for target_drive in {d.uuid: d for d in self.completed_drives}.values():
            try:
                target_drive.delete(self.file_id)
            except Exception as err:
                logging.error("Error deleting incomplete upload.", exc_info=err)

        self.current_drive = None
        self.completed_drives.clear()

class array:
    def __init__(self, drives: list[drive]):
        self.capacity = 0
        self.capacity_used = 0

        self.total_free_bytes = 0
        self.total_bytes = 0
        self.total_used_bytes = 0

        self.total_parity_used = 0
        self.total_parity_bytes = 0
        self.total_parity_free = 0

        self.total_replication_used = 0
        self.total_replication_bytes = 0
        self.total_replication_free = 0

        self.parity_drive_count = 0
        self.replication_drive_count = 0
        self.storage_drive_count = 0

        for drive in drives:
            # Add how much free space the drive has to how much this array has free
            if drive.data.parity:
                self.total_parity_used += drive.total_used_bytes
                self.total_parity_bytes += drive.total_bytes
                self.total_parity_free += drive.available_bytes
                self.parity_drive_count += 1
            elif drive.data.replication:
                self.total_replication_used += drive.total_used_bytes
                self.total_replication_bytes += drive.total_bytes
                self.total_replication_free += drive.available_bytes
                self.replication_drive_count += 1
            else:
                self.total_used_bytes += drive.total_used_bytes
                self.total_bytes += drive.total_bytes
                self.total_free_bytes += drive.available_bytes
                self.storage_drive_count += 1

            # Capacity measures the entire array's total capacity
            self.capacity_used += drive.total_used_bytes
            self.capacity += drive.available_bytes

        # Check if the array has less than 25gb free.
        self.low_storage = self.total_free_bytes <= DRIVE_RESERVE_BYTES
        
        self.drives = drives
        self.accepting_drives = None

    def write_file(self, file: bytes, file_id: str | None = None) -> bool:
        # TODO: Make this write async, so all file parts write at the same moment.
        if not self.drives:
            logging.warning("No drives have been registered with Netdrive for a write to be done!")
            return False

        if self.accepting_drives is None:
            accepting_drives = self.drives.copy()

            while accepting_drives:
                chunk_size = math.ceil(len(file) / len(accepting_drives))
                available = [
                    drive for drive in accepting_drives
                    if drive.available_bytes >= chunk_size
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
            file_id = gen_file_id()

        write_okays: list[drive] = []

        sequence_id = 0
        for i, drive in enumerate(accepting_drives):
            start = i * chunk_size
            end = start + chunk_size

            chunk = file[start:end]
            write_result = drive.write(chunk, file_id=file_id, sequence_id=sequence_id)

            if not write_result:
                logging.warning("A Drive write failed when trying to write a file, undoing the write.")
                for successful_drive in write_okays:
                    successful_drive.delete(file_id)
                return False

            write_okays.append(drive)
            sequence_id += 1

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
                if target_drive.available_bytes >= chunk_size
            ]

            if len(available) == len(accepting_drives):
                break

            accepting_drives = available

        if not accepting_drives:
            logging.warning("There are no accepting drives for a file write!")
            return False

        chunk_size = math.ceil(size / len(accepting_drives))

        if file_id is None:
            file_id = gen_file_id()

        write_okays = []

        sequence_id = 0
        for i, target_drive in enumerate(accepting_drives):
            start = i * chunk_size
            length = max(0, min(chunk_size, size - start))

            blocks = read_range(source, start, length, block_size)
            write_result = target_drive.write(blocks, file_id=file_id, sequence_id=sequence_id)

            if not write_result:
                logging.warning("A Drive write failed when trying to write a file, undoing the write.")
                for successful_drive in write_okays:
                    successful_drive.delete(file_id)
                return False

            write_okays.append(target_drive)
            sequence_id += 1

        return True

    def read_file(self, file_id: str) -> bytes | None:
        # TODO: Make this read async, so all file parts are fetched at the same moment.
        with get_session() as session:
            records = (
                session.query(tables.part_record)
                .filter_by(file_id=file_id)
                .order_by(tables.part_record.sequence_number.asc())
                .all()
            )

            if not records:
                return None

            parts = [
                (record.sequence_number, record.location)
                for record in records
            ]

        drive_lookup = {
            target_drive.uuid: target_drive
            for target_drive in self.drives
        }

        chunks = []

        for sequence, location in parts:
            target_drive = drive_lookup.get(location)

            if target_drive is None:
                return None

            chunk = target_drive.read(file_id, sequence)

            if chunk is False or chunk is None:
                return None

            chunks.append(chunk)

        return b"".join(chunks)

    def iter_file(self, file_id: str, block_size: int = STREAM_BLOCK_SIZE):
        """
        Yield a file's contents one part at a time in sequence order.
        Checks that all required drives are available before starting.
        """
        with get_session() as session:
            records = (
                session.query(tables.part_record)
                .filter_by(file_id=file_id)
                .order_by(tables.part_record.sequence_number.asc())
                .all()
            )

            if not records:
                return None

            parts = [
                (record.sequence_number, record.location)
                for record in records
            ]

        drive_lookup = {
            target_drive.uuid: target_drive
            for target_drive in self.drives
        }

        targets = []

        for sequence, location in parts:
            target_drive = drive_lookup.get(location)

            if target_drive is None or not target_drive.online:
                return None

            targets.append((target_drive, sequence))

        def blocks():
            for target_drive, sequence in targets:
                yield from target_drive.iter_read(file_id, sequence, block_size)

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

            locations = list(dict.fromkeys(record.location for record in records))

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
                del_result = target_drive.delete(file_id)
                if not del_result:
                    success = False
            except Exception as err:
                logging.error("Error attempting to delete a file", exc_info=err)
                success = False

        # Only remove database records if every chunk was deleted.
        if success:
            # After the file's been deleted (or not), delete the database record regardless.
            # This way the file will at least appear to disappear.
            # TODO: Make a clean-up task that checks for orphaned files once per week
            with get_session() as session:
                db_file_record = (
                    session.query(tables.file_record)
                    .filter(
                        tables.file_record.identifier == file_id
                    )
                    .one_or_none()
                )

                part_records = (
                    session.query(tables.part_record)
                    .filter(
                        tables.part_record.file_id == file_id
                    )
                    .all()
                )

                parity_records = (
                    session.query(tables.parity_record)
                    .filter(
                        tables.parity_record.file_id == file_id
                    )
                    .all()
                )

                for item in part_records:
                    session.delete(item)

                if db_file_record is not None:
                    session.delete(db_file_record)

                if parity_records:
                    # Delete all of the parity copies
                    for parity_item in parity_records:
                        parity_drive = drive(parity_item.location)
                        parity_drive.delete(parity_item.parity_id)
                        session.delete(parity_item)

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
            file_id = gen_file_id()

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