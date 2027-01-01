"""
Netdrive FTP Server
A basic FTP server that exposes the Netdrive virtual filesystem.

It pulls together what the file system would look like if it were a traditional filesystem,
and shows the FTP Peer those files and folders.
"""

from pyftpdlib.handlers import FTPHandler, DTPHandler, TLS_FTPHandler, TLS_DTPHandler
from pyftpdlib.authorizers import DummyAuthorizer
from library.database.manage import get_session
from pyftpdlib.servers import ThreadedFTPServer
from pyftpdlib.filesystems import AbstractedFS
from library.parity import parity_make_queue
from library.storage import gen_file_id
from library.files import file_record
from library.database import tables
from pyftpdlib.log import logger
from datetime import datetime
from library import helpers
from sqlalchemy import or_
import mimetypes
import posixpath
import hashlib
import logging
import errno
import stat
import time
import io
import os

# TODO: Make this configurable by CLI.
FTP_HOST = "0.0.0.0"
FTP_PORT = 2121

# TODO: Change this so that you can make your own logins.
FTP_USERNAME = "netdrive"
FTP_PASSWORD = "netdrive"

# TODO: Make this modifiable via cli
FTP_PASSIVE_PORTS = range(30000, 30100)
# Where in-progress uploads are kept on disk. None means the system temp folder.
# Every upload needs as much free space here as the size of the file.
UPLOAD_TEMP_DIR = None
settings = helpers.ensure_json_values()
# The running FTP server, so that other threads can stop it.
server = None

class upload_buffer(io.RawIOBase):
    """
    Streams an uploaded file directly into Netdrive's distributed storage.
    Nothing is registered as a completed file until the FTP transfer succeeds.
    """

    def __init__(self, filesystem, path):
        super().__init__()

        self.filesystem = filesystem
        self.path = path
        self.name = path
        self.writer = None
        self.committed = False
        self.failed = False

        # Give this upload its own identifier. Existing files remain untouched
        # until the new upload has completed successfully.
        self.file_id = gen_file_id()
        self.file = file_record(self.file_id)

        try:
            self.file_id = gen_file_id()
            self.file = file_record(self.file_id)
            self.writer = self.file.array.create_writer(self.file_id)
        except Exception:
            logging.exception("Could not start upload for %s", path)
            raise

        # Position is a byte location in a file, so positon 0 = byte 1.
        self.position = 0
        self.sha256 = hashlib.sha256()

    def readable(self):
        return False

    def writable(self):
        return True

    def seekable(self):
        return False

    def tell(self):
        return self.position

    def write(self, data):
        if self.closed:
            raise ValueError("Cannot write to a closed upload.")

        if self.committed or self.failed:
            raise ValueError("Cannot write to a completed or failed upload.")

        try:
            written = self.writer.write(data)

            self.sha256.update(data[:written])
            self.position += written

            return written

        except Exception:
            self.failed = True
            raise

    def flush(self):
        # Don't allow ended states
        if self.closed or self.failed or self.committed:
            return

        self.writer.flush()

    def finish(self):
        """
        Completes the distributed storage write.
        Database metadata is committed separately by save_file().
        """
        if self.failed:
            raise OSError("Cannot finish a failed upload.")

        if not self.writer.finish():
            raise OSError("Could not finish distributed upload.")

    def abort(self):
        """
        Discards an incomplete upload and its distributed chunks.
        """
        if self.committed:
            return

        self.failed = True
        if self.writer is not None:
            self.writer.abort()

    def close(self):
        """
        Aborts the upload unless save_file() successfully committed it.
        """
        if self.closed:
            return

        if not self.committed:
            self.abort()

        super().close()

class download_stream(io.RawIOBase):
    """
    A read-only file object that pulls a file from Netdrive one block at a time as pyftpdlib
    asks for it, so a download never holds more than a couple of blocks in RAM.
    """

    def __init__(self, path, opener):
        """
        opener is a function that returns a fresh generator of byte blocks. It is called once
        now, and again if the client resumes a download (REST), since a generator can't rewind.
        """
        super().__init__()

        self.name = path
        self._opener = opener
        self._blocks = None
        self._pending = b""
        self._position = 0

        self._blocks = opener()

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._position

    def read(self, size=-1):
        if self.closed:
            raise ValueError("I/O operation on closed file")

        if size is None or size < 0:
            data = self._pending + b"".join(self._blocks)
            self._pending = b""

        else:
            while len(self._pending) < size:
                try:
                    self._pending += next(self._blocks)
                except StopIteration:
                    break

            data = self._pending[:size]
            self._pending = self._pending[size:]

        self._position += len(data)
        return data

    def seek(self, offset, whence=io.SEEK_SET):
        """
        Only absolute seeks are supported, which is all FTP resume needs. Restarts the stream
        and discards bytes up to the offset without keeping them.
        """
        if whence != io.SEEK_SET or offset < 0:
            raise OSError(errno.EINVAL, "Unsupported seek")

        if offset == self._position:
            return offset

        if self._blocks is not None:
            self._blocks.close()

        self._blocks = self._opener()
        self._pending = b""
        self._position = 0

        remaining = offset

        while remaining > 0:
            skipped = self.read(min(remaining, 65536))

            if not skipped:
                break

            remaining -= len(skipped)

        return self._position

    def close(self):
        if not self.closed:
            blocks = getattr(self, "_blocks", None)

            if blocks is not None:
                blocks.close()
                self._blocks = None

            self._pending = b""

        super().close()

# =============================================================
# Virtual filesystem
# =============================================================

class NetdriveFilesystem(AbstractedFS):

    # Empty directories are stored here until persistence is added.
    directories = {"/"}

    def __init__(self, root, cmd_channel):
        """
        Responsible for initializing the virtual filesystem for one FTP
        connection, including the dictionary that tracks in-progress uploads.
        """
        super().__init__(root, cmd_channel)
        self.uploads = {}

    # ---------------------------------------------------------
    # Path handling
    # ---------------------------------------------------------

    def normalize(self, path):
        """
        Responsible for converting any path the client sends (relative,
        absolute, or containing "." and "..") into a clean absolute virtual
        path that always starts with a single "/". Relative paths are resolved
        against the current working directory.
        """

        if not path:
            return "/"

        if not path.startswith("/"):
            path = posixpath.join(self.cwd, path)

        path = posixpath.normpath(path)

        # normpath keeps a leading "//", so collapse it.
        return "/" + path.lstrip("/")

    def ftp2fs(self, ftppath):
        """
        Responsible for translating a path from the FTP client into a
        filesystem path. Netdrive's filesystem is virtual, so this just
        normalizes the path.
        """
        return self.normalize(ftppath)

    def fs2ftp(self, fspath):
        """
        Responsible for translating a filesystem path back into the path shown
        to the FTP client. Returns "/" for the root, otherwise the normalized
        path.
        """

        if fspath == self.root:
            return "/"

        return self.normalize(fspath)

    def parent(self, path):
        """
        Responsible for returning the parent directory of a virtual path,
        falling back to "/" when there is none.
        """
        return posixpath.dirname(self.normalize(path)) or "/"

    def filename(self, path):
        """
        Responsible for returning just the final name component (file or
        directory name) of a virtual path.
        """
        return posixpath.basename(self.normalize(path))

    def chdir(self, path):
        """
        Responsible for changing the session's current working directory.
        Raises ENOENT if the target is not an existing directory.
        """

        path = self.normalize(path)

        if not self.isdir(path):
            raise OSError(errno.ENOENT, "Directory not found", path)

        self._cwd = path

    # Inherited methods that would touch the host filesystem below
    def mkstemp(self, *args, **kwargs):
        """
        Responsible for blocking temporary file creation. The inherited version
        would write to the host's real filesystem, so it always raises EPERM.
        """
        raise OSError(errno.EPERM, "Not supported")

    def mkdtemp(self, *args, **kwargs):
        """
        Responsible for blocking temporary directory creation. The inherited
        version would write to the host's real filesystem, so it always raises
        EPERM.
        """
        raise OSError(errno.EPERM, "Not supported")

    def realpath(self, path):
        """
        Responsible for resolving a path to its canonical form. There are no
        symlinks in the virtual filesystem, so this just normalizes the path.
        """
        return self.normalize(path)

    def islink(self, path):
        """
        Responsible for reporting whether a path is a symbolic link. The
        virtual filesystem has no symlinks, so this is always False.
        """
        return False

    # ---------------------------------------------------------
    # Database helpers
    # ---------------------------------------------------------

    def get_record(self, path) -> tables.file_record:
        """
        Responsible for looking up the database record of the file at a virtual
        path. Returns a dictionary with the file's identifier, filename,
        directory and mime type, or None if the path is the root or no file
        exists there.
        """

        path = self.normalize(path)

        if path == "/":
            return None

        directory = self.parent(path)
        filename = self.filename(path)

        with get_session() as session:
            record = (
                session.query(tables.file_record)
                .filter(
                    tables.file_record.directory == directory,
                    tables.file_record.filename == filename
                )
                .one_or_none()
            )

            return record

    def get_files(self, directory):
        """
        Responsible for fetching the database records of every file stored
        directly inside a virtual directory (not its subdirectories). Returns a
        list of dictionaries with each file's identifier, filename, directory
        and mime type.
        """

        directory = self.normalize(directory)

        with get_session() as session:
            records = (
                session.query(tables.file_record)
                .filter(
                    tables.file_record.directory == directory
                )
                .all()
            )

            return [
                {
                    "identifier": record.identifier,
                    "filename": record.filename,
                    "directory": record.directory,
                    "mime_type": record.mime_type
                }
                for record in records
            ]

    # ---------------------------------------------------------
    # Directory handling
    # ---------------------------------------------------------

    def isdir(self, path):
        """
        Responsible for deciding whether a virtual path is a directory. The
        root and directories created this session count, as does any path that
        is the directory of (or a parent of the directory of) a stored file.
        """

        path = self.normalize(path)

        if path == "/":
            return True

        if path in self.directories:
            return True

        prefix = path.rstrip("/") + "/"

        with get_session() as session:
            exists = (
                session.query(tables.file_record.identifier)
                .filter(
                    or_(
                        tables.file_record.directory == path,
                        tables.file_record.directory.startswith(
                            prefix, autoescape=True
                        )
                    )
                )
                .first()
            )

        return exists is not None

    def isfile(self, path):
        """
        Responsible for deciding whether a virtual path is a file, by checking
        whether the database has a record for it.
        """

        return self.get_record(path) is not None

    def lexists(self, path):
        """
        Responsible for deciding whether anything (a file or a directory)
        exists at a virtual path.
        """

        return self.isdir(path) or self.isfile(path)

    def validpath(self, path):
        """
        Responsible for deciding whether a path is allowed to be used. The root
        and any existing file or directory are valid, and a new file is valid
        as long as its parent directory exists.
        """
        path = self.normalize(path)

        # The virtual root is always valid.
        if path == "/":
            return True

        # Existing files and directories are valid.
        if self.isdir(path) or self.isfile(path):
            return True

        # New files are valid if their parent directory exists.
        return self.isdir(self.parent(path))

    def listdir(self, path):
        """
        Responsible for listing the names inside a virtual directory. Combines
        files stored directly in it, subdirectories inferred from the
        directories of stored files, and empty directories created this
        session. Returns a sorted list of names, and raises ENOTDIR if the path
        is not a directory.
        """

        path = self.normalize(path)

        if not self.isdir(path):
            raise OSError(errno.ENOTDIR, "Not a directory", path)

        contents = set()

        # Find files.
        for record in self.get_files(path):
            contents.add(record["filename"])

        # Find directories inferred from database records.
        prefix = path.rstrip("/") + "/"

        with get_session() as session:
            records = (
                session.query(tables.file_record.directory)
                .filter(
                    tables.file_record.directory.startswith(
                        prefix, autoescape=True
                    )
                )
                .distinct()
                .all()
            )

        for record in records:
            remainder = record[0][len(prefix):]

            if remainder:
                contents.add(remainder.split("/", 1)[0])

        # Include empty directories created during this mount.
        for directory in list(self.directories):

            if directory.startswith(prefix):
                remainder = directory[len(prefix):]

                if remainder:
                    contents.add(remainder.split("/", 1)[0])

        return sorted(contents)

    def mkdir(self, path):
        """
        Responsible for creating a new directory. Directories are only tracked
        in memory until persistence is added. Raises EEXIST if something is
        already at the path, or ENOENT if the parent directory is missing.
        """

        path = self.normalize(path)
        parent = self.parent(path)

        if self.lexists(path):
            raise OSError(errno.EEXIST, "Already exists", path)

        if not self.isdir(parent):
            raise OSError(errno.ENOENT, "Parent directory missing", parent)

        self.directories.add(path)

    def rmdir(self, path):
        """
        Responsible for removing an empty directory. Refuses to remove the
        root, a nonexistent directory, or a directory that still has contents.
        """

        path = self.normalize(path)

        if path == "/":
            raise OSError(errno.EPERM, "Cannot remove root", path)

        if not self.isdir(path):
            raise OSError(errno.ENOENT, "Directory not found", path)

        if self.listdir(path):
            raise OSError(errno.ENOTEMPTY, "Directory is not empty", path)

        self.directories.discard(path)

    # ---------------------------------------------------------
    # File reading
    # ---------------------------------------------------------

    def read_file(self, path):
        """
        Responsible for reading the full contents of a stored file. Looks up
        the file's record, then reads it through Netdrive's storage backend.
        Raises ENOENT if the file does not exist, or EIO if it cannot be read.
        """

        record = self.get_record(path)

        if record is None:
            raise OSError(errno.ENOENT, "File not found", path)

        file = file_record(record.identifier)

        contents = file.read()

        if contents is False or contents is None:
            raise OSError(errno.EIO, "Could not read file", path)

        return contents

    def stream_file(self, path):
        """
        Responsible for opening a stored file as a generator of byte blocks, so the whole file
        is never held in memory. Raises ENOENT if the file does not exist, or EIO if it cannot
        be reached.
        """

        record = self.get_record(path)

        if record is None:
            raise OSError(errno.ENOENT, "File not found", path)

        blocks = file_record(record.identifier).stream()

        if blocks is None:
            raise OSError(errno.EIO, "Could not read file", path)

        return blocks

    def open(self, filename, mode):
        """
        Responsible for opening a file for pyftpdlib, returning an in-memory
        buffer instead of a real file. Read mode returns a download_buffer
        filled with the file's contents. Write, append, and resumed-upload
        modes return an upload_buffer (pre-filled where needed) that is
        registered in self.uploads so it can be saved once the transfer
        completes. Writing is rejected if the target is a directory or its
        parent directory does not exist.
        """
        filename = self.normalize(filename)

        writing = any(flag in mode for flag in ("w", "a", "+"))

        if writing:
            if self.isdir(filename):
                raise OSError(errno.EISDIR, "Is a directory", filename)

            if not self.isdir(self.parent(filename)):
                raise OSError(errno.ENOENT, "Parent directory missing", filename)

        # Resumed uploads and append are not supported by the streaming writer.
        if "a" in mode or "+" in mode:
            raise OSError(
                errno.EOPNOTSUPP,
                "Append and resumed uploads are not supported",
                filename
            )

        if "r" in mode:
            return download_stream(
                filename,
                lambda: self.stream_file(filename)
            )

        if "w" in mode:
            buffer = upload_buffer(self, filename)
            self.uploads[filename] = buffer
            return buffer

        raise OSError(errno.EINVAL, "Unsupported file mode", filename)

    # ---------------------------------------------------------
    # File writing
    # ---------------------------------------------------------

    def save_file(self, path, source):
        """
        Finalizes an upload that has already been streamed into distributed storage.
        """
        path = self.normalize(path)

        directory = self.parent(path)
        filename = self.filename(path)

        if len(filename) > 255:
            raise OSError(errno.ENAMETOOLONG, "Filename too long", filename)

        if self.isdir(path):
            raise OSError(errno.EISDIR, "Is a directory", path)

        if not self.isdir(directory):
            raise OSError(errno.ENOENT, "Directory not found", directory)

        size = source.tell()
        new_file_id = source.file_id

        # Complete all physical writes before touching the database.
        source.finish()
        file_sha256 = source.sha256.hexdigest()

        old_file_id = None

        try:
            with get_session() as session:

                # Look up the current file inside the transaction.
                record = (
                    session.query(tables.file_record)
                    .filter(
                        tables.file_record.filename == filename,
                        tables.file_record.directory == directory
                    )
                    .one_or_none()
                )

                mime_type = (
                    mimetypes.guess_type(filename)[0]
                    or "application/octet-stream"
                )

                if record is not None:
                    # Point the existing file entry at the new upload.
                    old_file_id = record.identifier
                    record.identifier = new_file_id
                    record.size_bytes = size
                    record.mime_type = mime_type
                    record.sha256 = file_sha256
                    record.last_modified = datetime.now()
                
                    session.flush()
                else:
                    timenow = datetime.now()
                    # Create the file metadata.
                    record = tables.file_record(
                        identifier=new_file_id,
                        filename=filename,
                        mime_type=mime_type,
                        directory=directory,
                        size_bytes=size,
                        sha256=file_sha256,
                        creation_time=timenow,
                        last_modified=None,  # Never modified, just created.
                        last_accessed=timenow
                    )

                    session.add(record)
                    session.flush()

                session.commit()
            # Schedule parity to be made for the new file
            parity_make_queue.put(new_file_id)

        except Exception:
            logging.exception("Error attempting to save file metadata")

            source.writer.abort()
            source.failed = True
            raise

        source.committed = True
        if old_file_id is not None:
            try:
                if not source.file.array.delete_file(old_file_id):
                    logging.warning("Could not fully delete old version %s of %s", old_file_id, path)
            except Exception:
                logging.exception("Could not delete old version %s of %s", old_file_id, path)

    # ---------------------------------------------------------
    # File deletion
    # ---------------------------------------------------------

    def remove(self, path):
        """
        Responsible for deleting a file. Removes the database record first, so
        a failure leaves invisible orphaned chunks rather than a visible but
        unreadable file, then deletes the stored chunks and prints a warning if
        that cleanup fails. Raises ENOENT if the file does not exist.
        """

        path = self.normalize(path)

        record = self.get_record(path)

        if record is None:
            raise OSError(errno.ENOENT, "File not found", path)

        file = file_record(record.identifier)

        if not file.delete():
            logging.warning(f"Orphaned chunks for {record.identifier}")

    # ---------------------------------------------------------
    # Renaming and moving
    # ---------------------------------------------------------

    def rename(self, src, dst):
        """
        Responsible for renaming or moving a file or a directory. For a file,
        updates its filename and directory in the database. For a directory,
        updates the directory path of every file inside it (including nested
        subdirectories) and the in-memory empty-directory set. Refuses to
        rename the root, overwrite an existing destination, move into a
        missing directory, or move a directory inside itself.
        """

        src = self.normalize(src)
        dst = self.normalize(dst)

        if src == "/":
            raise OSError(errno.EPERM, "Cannot rename root", src)

        if src == dst:
            return

        if self.lexists(dst):
            raise OSError(errno.EEXIST, "Destination already exists", dst)

        new_parent = self.parent(dst)

        if not self.isdir(new_parent):
            raise OSError(errno.ENOENT, "Destination directory missing", new_parent)

        # File rename or move.
        record = self.get_record(src)

        if record is not None:

            with get_session() as session:

                db_record = (
                    session.query(tables.file_record)
                    .filter(
                        tables.file_record.identifier == record.identifier
                    )
                    .one_or_none()
                )

                if db_record is None:
                    raise OSError(errno.ENOENT, "File not found", src)

                db_record.filename = self.filename(dst)
                db_record.directory = new_parent

                session.commit()

            return

        # Directory rename or move.
        if not self.isdir(src):
            raise OSError(errno.ENOENT, "Source not found", src)

        if dst.startswith(src.rstrip("/") + "/"):
            raise OSError(errno.EINVAL, "Cannot move directory inside itself", dst)

        old_prefix = src.rstrip("/") + "/"

        with get_session() as session:

            records = (
                session.query(tables.file_record)
                .filter(
                    or_(
                        tables.file_record.directory == src,
                        tables.file_record.directory.startswith(
                            old_prefix, autoescape=True
                        )
                    )
                )
                .all()
            )

            for record in records:

                if record.directory == src:
                    record.directory = dst
                else:
                    record.directory = (
                        dst.rstrip("/")
                        + record.directory[len(src):]
                    )

            session.commit()

        # Update in-memory directory paths.
        affected = {
            directory
            for directory in list(self.directories)
            if directory == src or directory.startswith(old_prefix)
        }

        for directory in affected:

            self.directories.discard(directory)

            if directory == src:
                self.directories.add(dst)
            else:
                self.directories.add(
                    dst.rstrip("/") + directory[len(src):]
                )

    # ---------------------------------------------------------
    # File information
    # ---------------------------------------------------------

    def stat(self, path):
        """
        Responsible for building a os.stat result for a virtual path so
        pyftpdlib can show listings. Directories report a directory mode and
        zero size; files report a regular-file mode and their real size, which
        is found by reading the whole file. Raises ENOENT if the path does not
        exist.
        """
        path = self.normalize(path)
        now = time.time()

        record = self.get_record(path)

        if record is not None:
            return os.stat_result((
                stat.S_IFREG | 0o644,
                1, 0, 1, 0, 0,
                record.size_bytes,
                record.last_accessed.timestamp() if record.last_accessed else now,
                record.last_modified.timestamp() if record.last_modified else now,
                record.creation_time.timestamp() if record.creation_time else now
            ))

        if self.isdir(path):
            return os.stat_result((
                stat.S_IFDIR | 0o755,
                2, 0, 2, 0, 0,
                0, now, now, now
            ))

        raise OSError(errno.ENOENT, "Path not found", path)

    def lstat(self, path):
        """
        Responsible for the symlink-aware version of stat. There are no
        symlinks in the virtual filesystem, so it behaves exactly like stat.
        """
        return self.stat(path)

    def getsize(self, path):
        """
        Responsible for returning a file's size in bytes, taken from stat.
        """
        return self.stat(path).st_size

    def getmtime(self, path):
        """
        Responsible for returning a path's modification time, taken from stat.
        Since stat reports the current time, this is always "now".
        """
        return self.stat(path).st_mtime

    def utime(self, path, times):
        """
        Responsible for handling requests to set a file's timestamps. Netdrive
        does not store timestamps, so this deliberately does nothing.
        """
        return

    def chmod(self, path, mode):
        """
        Responsible for handling requests to change a file's permissions.
        Netdrive does not store permissions, so this deliberately does nothing.
        """
        return

# =============================================================
# FTP server
# =============================================================

class NetdriveDTPHandler(TLS_DTPHandler if settings['use-ssl'] else DTPHandler):
    """
    Handles the data connection for each transfer. For uploads, it saves the
    file to Netdrive before pyftpdlib tells the client the transfer worked,
    so a failed save is reported to the client instead of being hidden behind
    a "226 Transfer complete." reply.
    """

    def close(self):
        """
        Responsible for saving a finished upload before the client is told it
        succeeded. If the save fails, the reply is changed to a 451 error and
        the transfer is marked incomplete, so the client knows the file was not
        stored. Every other kind of close is passed straight to pyftpdlib.
        """

        buffer = self.file_obj

        if (
            not self._closed
            and self.receive
            and self.transfer_finished
            and isinstance(buffer, upload_buffer)
        ):

            # Saved here, so the on_file_received hook has nothing left to do.
            self.cmd_channel.fs.uploads.pop(buffer.name, None)

            try:
                buffer.flush()
                buffer.filesystem.save_file(buffer.path, buffer)
            except Exception:
                logging.exception(
                    "Failed to save upload: path=%s, file_id=%s, bytes_received=%s",
                    buffer.path,
                    buffer.file_id,
                    buffer.tell()
                )

                self.transfer_finished = False
                self._resp = (
                    "451 Could not save file; transfer failed.",
                    logger.warning
                )

        super().close()

class NetdriveFTPHandler(TLS_FTPHandler if settings['use-ssl'] else FTPHandler):

    abstracted_fs = NetdriveFilesystem
    dtp_handler = NetdriveDTPHandler

    authorizer = None

    banner = "Welcome to Netdrive FTP Server."

    max_cons = 256
    max_cons_per_ip = 5
    timeout = 300

    def on_incomplete_file_received(self, file):
        """
        Responsible for cleaning up after an interrupted or aborted upload by
        discarding its pending buffer, so partial data is never saved.
        """
        buffer = self.fs.uploads.pop(file, None)

        if buffer is not None:
            buffer.close()

# =============================================================
# Server startup
# =============================================================

def start_server():
    """
    Configures and runs the FTP server until stop_server() is called.
    """
    global server

    authorizer = DummyAuthorizer()
    authorizer.add_user(FTP_USERNAME, FTP_PASSWORD, "/", perm="elradfmwMT")

    handler = NetdriveFTPHandler
    handler.authorizer = authorizer
    handler.passive_ports = FTP_PASSIVE_PORTS

    if settings['use-ssl']:
        helpers.generate_self_signed_cert(
            cert_path="certs/ftp.crt",
            key_path="certs/ftp.key"
        )
        handler.certfile = "certs/ftp.crt"
        handler.keyfile = "certs/ftp.key"
        handler.tls_control_required = True
        handler.tls_data_required = True

    server = ThreadedFTPServer((FTP_HOST, FTP_PORT), handler)

    protocol = "FTPS" if settings['use-ssl'] else "FTP"
    print(f"Netdrive {protocol} Server")
    print("-------------------")
    print(f"Address:   {FTP_HOST}")
    print(f"Port:      {FTP_PORT}")
    print(f"Username:  {FTP_USERNAME}")
    print("-------------------")
    print("Waiting for connections...")

    # TODO: Find out why the hell the program exiting on sigint causes clients to complain about improper TLS Shutdown.
    server.serve_forever()

def stop_server():
    """
    Closes every FTP connection and stops the server.
    """
    if server is None:
        print("stop_server: there is no server to stop!", flush=True)
        return

    print("Closing FTP sessions...", flush=True)
    server.close_all()
    print("FTP sessions closed.", flush=True)