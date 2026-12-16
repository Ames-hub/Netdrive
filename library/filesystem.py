"""
Netdrive FTP Server
A basic FTP server that exposes the Netdrive virtual filesystem.

It pulls together what the file system would look like if it were a traditional filesystem,
and shows the FTP Peer those files and folders.
"""

from pyftpdlib.authorizers import DummyAuthorizer
from library.database.manage import get_session
from pyftpdlib.servers import ThreadedFTPServer
from pyftpdlib.filesystems import AbstractedFS
from pyftpdlib.handlers import FTPHandler
from library.files import file_record
from library.database import tables
from sqlalchemy import or_
import mimetypes
import posixpath
import errno
import stat
import time
import uuid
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
MAX_UPLOAD_BYTES = 512 * 1024 * 1024

class upload_buffer(io.BytesIO):
    """
    Buffers an uploaded file. Nothing is saved on close; the FTP handler
    commits it only after pyftpdlib reports a complete transfer.
    """

    def __init__(self, filesystem, path, initial=b""):
        super().__init__(initial)

        self.filesystem = filesystem
        self.path = path
        self.name = path
        self.data = b""

    def write(self, data):

        if self.tell() + len(data) > MAX_UPLOAD_BYTES:
            raise OSError(errno.EFBIG, "File too large")

        return super().write(data)

    def close(self):

        if not self.closed:
            self.data = self.getvalue()

        super().close()

class download_buffer(io.BytesIO):
    """
    Buffers a downloaded file and provides a filename for pyftpdlib.
    """

    def __init__(self, path, initial=b""):
        super().__init__(initial)
        self.name = path

# =============================================================
# Virtual filesystem
# =============================================================

class NetdriveFilesystem(AbstractedFS):

    # Empty directories are stored here until persistence is added.
    directories = {"/"}

    def __init__(self, root, cmd_channel):
        super().__init__(root, cmd_channel)
        self.uploads = {}

    # ---------------------------------------------------------
    # Path handling
    # ---------------------------------------------------------

    def normalize(self, path):

        if not path:
            return "/"

        if not path.startswith("/"):
            path = posixpath.join(self.cwd, path)

        path = posixpath.normpath(path)

        # normpath keeps a leading "//", so collapse it.
        return "/" + path.lstrip("/")

    def ftp2fs(self, ftppath):
        return self.normalize(ftppath)

    def fs2ftp(self, fspath):

        if fspath == self.root:
            return "/"

        return self.normalize(fspath)

    def parent(self, path):
        return posixpath.dirname(self.normalize(path)) or "/"

    def filename(self, path):
        return posixpath.basename(self.normalize(path))

    def chdir(self, path):

        path = self.normalize(path)

        if not self.isdir(path):
            raise OSError(errno.ENOENT, "Directory not found", path)

        self._cwd = path

    # ---------------------------------------------------------
    # Inherited methods that would touch the host filesystem
    # ---------------------------------------------------------

    def mkstemp(self, *args, **kwargs):
        raise OSError(errno.EPERM, "Not supported")

    def mkdtemp(self, *args, **kwargs):
        raise OSError(errno.EPERM, "Not supported")

    def realpath(self, path):
        return self.normalize(path)

    def islink(self, path):
        return False

    # ---------------------------------------------------------
    # Database helpers
    # ---------------------------------------------------------

    def get_record(self, path):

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

            if record is None:
                return None

            return {
                "identifier": record.identifier,
                "filename": record.filename,
                "directory": record.directory,
                "mime_type": record.mime_type
            }

    def get_files(self, directory):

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

        return self.get_record(path) is not None

    def lexists(self, path):

        return self.isdir(path) or self.isfile(path)

    def validpath(self, path):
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

        path = self.normalize(path)
        parent = self.parent(path)

        if self.lexists(path):
            raise OSError(errno.EEXIST, "Already exists", path)

        if not self.isdir(parent):
            raise OSError(errno.ENOENT, "Parent directory missing", parent)

        self.directories.add(path)

    def rmdir(self, path):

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

        record = self.get_record(path)

        if record is None:
            raise OSError(errno.ENOENT, "File not found", path)

        file = file_record(record["identifier"])

        contents = file.read()

        if contents is False or contents is None:
            raise OSError(errno.EIO, "Could not read file", path)

        return contents

    def open(self, filename, mode):

        filename = self.normalize(filename)

        writing = any(flag in mode for flag in ("w", "a", "+"))

        if writing:

            if self.isdir(filename):
                raise OSError(errno.EISDIR, "Is a directory", filename)

            if not self.isdir(self.parent(filename)):
                raise OSError(errno.ENOENT, "Parent directory missing", filename)

        # Resumed upload (REST + STOR) arrives as "r+b".
        if "r" in mode and "+" in mode:

            contents = (
                self.read_file(filename)
                if self.isfile(filename)
                else b""
            )

            buffer = upload_buffer(self, filename, contents)
            buffer.seek(0, io.SEEK_END)
            self.uploads[filename] = buffer

            return buffer

        if "r" in mode:

            contents = self.read_file(filename)

            return download_buffer(filename, contents)

        if "w" in mode:

            buffer = upload_buffer(self, filename)
            self.uploads[filename] = buffer

            return buffer

        if "a" in mode:

            contents = (
                self.read_file(filename)
                if self.isfile(filename)
                else b""
            )

            buffer = upload_buffer(self, filename, contents)
            buffer.seek(0, io.SEEK_END)
            self.uploads[filename] = buffer

            return buffer

        raise OSError(errno.EINVAL, "Unsupported file mode", filename)

    # ---------------------------------------------------------
    # File writing
    # ---------------------------------------------------------

    def save_file(self, path, contents):

        path = self.normalize(path)

        directory = self.parent(path)
        filename = self.filename(path)

        if len(filename) > 255:
            raise OSError(errno.ENAMETOOLONG, "Filename too long", filename)

        if self.isdir(path):
            raise OSError(errno.EISDIR, "Is a directory", path)

        if not self.isdir(directory):
            raise OSError(errno.ENOENT, "Directory not found", directory)

        existing = self.get_record(path)

        # Reuse an existing identifier when overwriting.
        if existing is not None:

            file_id = existing["identifier"]

            file = file_record(file_id)

            # Remove the previous stored chunks.
            if file.exists:

                if not file.delete():
                    raise OSError(errno.EIO, "Could not replace existing file", path)

        else:

            file_id = str(uuid.uuid4())

            mime_type = (
                mimetypes.guess_type(filename)[0]
                or "application/octet-stream"
            )

            # Create the database record first.
            with get_session() as session:

                record = tables.file_record(
                    identifier=file_id,
                    filename=filename,
                    mime_type=mime_type,
                    directory=directory
                )

                session.add(record)
                session.commit()

        # Store the actual contents using Netdrive's storage backend.
        file = file_record(file_id)

        if not file.write(file=contents):

            # Either way the record no longer points at usable data
            # (new file: never written; overwrite: old chunks already
            # deleted), so drop it rather than leave a broken entry.
            with get_session() as session:
                record = (
                    session.query(tables.file_record)
                    .filter(
                        tables.file_record.identifier == file_id
                    )
                    .one_or_none()
                )

                if record is not None:
                    session.delete(record)
                    session.commit()

            raise OSError(errno.EIO, "Could not write file", path)

    # ---------------------------------------------------------
    # File deletion
    # ---------------------------------------------------------

    def remove(self, path):

        path = self.normalize(path)

        record = self.get_record(path)

        if record is None:
            raise OSError(errno.ENOENT, "File not found", path)

        # Delete the DB row first so a failure leaves invisible
        # orphaned chunks instead of a visible, unreadable file.
        with get_session() as session:

            db_record = (
                session.query(tables.file_record)
                .filter(
                    tables.file_record.identifier == record["identifier"]
                )
                .one_or_none()
            )

            if db_record is not None:
                session.delete(db_record)
                session.commit()

        file = file_record(record["identifier"])

        if not file.delete():
            print(f"Warning: orphaned chunks for {record['identifier']}")

    # ---------------------------------------------------------
    # Renaming and moving
    # ---------------------------------------------------------

    def rename(self, src, dst):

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
                        tables.file_record.identifier == record["identifier"]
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

        path = self.normalize(path)
        now = time.time()

        if self.isdir(path):

            return os.stat_result((
                stat.S_IFDIR | 0o755,
                2,
                0,
                2,
                0,
                0,
                0,
                now,
                now,
                now
            ))

        if self.isfile(path):

            # Still reads the whole file just to get its size (#12);
            # fixing that needs a stored size column.
            contents = self.read_file(path)

            return os.stat_result((
                stat.S_IFREG | 0o644,
                1,
                0,
                1,
                0,
                0,
                len(contents),
                now,
                now,
                now
            ))

        raise OSError(errno.ENOENT, "Path not found", path)

    def lstat(self, path):
        return self.stat(path)

    def getsize(self, path):
        return self.stat(path).st_size

    def getmtime(self, path):
        return self.stat(path).st_mtime

    def utime(self, path, times):
        return

    def chmod(self, path, mode):
        return

# =============================================================
# FTP server
# =============================================================

class NetdriveFTPHandler(FTPHandler):

    abstracted_fs = NetdriveFilesystem

    authorizer = None

    banner = "Welcome to Netdrive FTP Server."

    max_cons = 256
    max_cons_per_ip = 5
    timeout = 300

    def on_file_received(self, file):
        buffer = self.fs.uploads.pop(file, None)

        if buffer is not None:
            try:
                buffer.filesystem.save_file(buffer.path, buffer.data)
            except OSError as error:
                print(f"Failed to save {buffer.path}: {error}")

    def on_incomplete_file_received(self, file):
        self.fs.uploads.pop(file, None)

# =============================================================
# Server startup
# =============================================================

def start_server():

    authorizer = DummyAuthorizer()

    # One shared account with full access.
    authorizer.add_user(
        FTP_USERNAME,
        FTP_PASSWORD,
        "/",
        perm="elradfmwMT"
    )

    NetdriveFTPHandler.authorizer = authorizer

    # Configure passive FTP ports.
    NetdriveFTPHandler.passive_ports = FTP_PASSIVE_PORTS

    server = ThreadedFTPServer(
        (FTP_HOST, FTP_PORT),
        NetdriveFTPHandler
    )

    print("Netdrive FTP Server")
    print("-------------------")
    print(f"Address:   {FTP_HOST}")
    print(f"Port:      {FTP_PORT}")
    print(f"Username:  {FTP_USERNAME}")
    print(f"Password:  {FTP_PASSWORD}")
    print("-------------------")
    print("Waiting for connections...")

    try:
        server.serve_forever()

    except KeyboardInterrupt:
        print("\nShutting down Netdrive FTP Server...")

    finally:
        server.close_all()