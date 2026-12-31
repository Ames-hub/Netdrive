from sqlalchemy import ForeignKey, UniqueConstraint, CheckConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy import (
    Text,
    Integer,
    BigInteger,
    Boolean,
    DateTime
)
from datetime import datetime

class Base(DeclarativeBase):
    pass

class file_record(Base):
    __tablename__ = "file_records"
    __table_args__ = (UniqueConstraint("filename", "directory"),)  # Cannot have two files named the same thing at the same location

    identifier: Mapped[str] = mapped_column(Text, primary_key=True)
    filename: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(Text, nullable=False)
    # When simulating a file system, this is where it appears. It does not include the file name.
    directory: Mapped[str] = mapped_column(Text, default="/", nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    # TODO: Add these to FTP Meta-data for files.
    creation_time: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.now)
    last_modified: Mapped[datetime] = mapped_column(DateTime, nullable=True, default=None)
    # TODO: Make this get tracked
    last_accessed: Mapped[datetime] = mapped_column(DateTime, nullable=True, default=None)

class part_record(Base):
    __tablename__ = "part_records"
    __table_args__ = (UniqueConstraint("file_id", "sequence_number"),)

    part_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    file_id: Mapped[str] = mapped_column(Text, nullable=False)  # Set by a UUID4
    # What sequence it is, and thefore in what sequence it should be reconstructed. Lowest = First part of file
    sequence_number: Mapped[int] = mapped_column(Integer)
    location: Mapped[str] = mapped_column(Text, ForeignKey("drive_records.identifier"), nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)

class parity_record(Base):
    __tablename__ = "parity_records"

    # Parity ID is used as the file name in the system.
    parity_id: Mapped[str] = mapped_column(Text, primary_key=True)
    file_id: Mapped[str] = mapped_column(Text, ForeignKey("file_records.identifier"), nullable=False)  # Set by a UUID4
    location: Mapped[str] = mapped_column(Text, ForeignKey("drive_records.identifier"), nullable=False)  # A drive's ID
    # The part that this is a parity for 
    sequence_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    # How many files were generated for the record
    parity_count: Mapped[int] = mapped_column(Integer)

class drive_record(Base):
    __tablename__ = "drive_records"
    __table_args__ = (
        UniqueConstraint("machine_id", "directory"),
        CheckConstraint(
            "NOT (replication AND parity)",
            name="check_replication_or_parity"
        ),
    )

    identifier: Mapped[str] = mapped_column(Text, primary_key=True)
    machine_id: Mapped[str] = mapped_column(Text)
    directory: Mapped[str] = mapped_column(Text)
    # Whether or not the drive is meant for data replication.
    replication: Mapped[bool] = mapped_column(Boolean, default=False)
    # Whether or not the drive is used for data parity
    parity: Mapped[bool] = mapped_column(Boolean, default=False)
    max_usage: Mapped[int] = mapped_column(Integer, default=100, nullable=False)  # Measured in percentage
    label: Mapped[str] = mapped_column(Text, nullable=True, default=None, unique=True)
    # A flag that, when set false, gets the drive treated differently.
    trustworthy: Mapped[bool] = mapped_column(Boolean, default=True)

class machine_record(Base):
    __tablename__ = "machine_records"

    identifier: Mapped[str] = mapped_column(Text, primary_key=True)
    host: Mapped[str] = mapped_column(Text)
    label: Mapped[str] = mapped_column(Text, unique=True)  # A unique human-identifiable label for each machine
    # Marks if a machine only hosts a website, and does not have a backend to send calls to.
    # TODO: have routes respect this flag.
    no_backend: Mapped[bool] = mapped_column(Boolean, default=False)

class account(Base):
    __tablename__ = "accounts"

    username: Mapped[str] = mapped_column(Text, primary_key=True)
    password: Mapped[str] = mapped_column(Text)
    permissions: Mapped[int] = mapped_column(Integer)