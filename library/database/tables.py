from sqlalchemy import ForeignKey, UniqueConstraint, CheckConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy import (
    Text,
    Integer,
    BigInteger,
    Boolean
)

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

class part_record(Base):
    __tablename__ = "part_records"
    __table_args__ = (UniqueConstraint("file_id", "part_sequence"),)

    part_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    file_id: Mapped[str] = mapped_column(Text, nullable=False)  # Set by a UUID4
    # What sequence it is, and thefore in what sequence it should be reconstructed. Lowest = First part of file
    part_sequence: Mapped[int] = mapped_column(Integer)
    location: Mapped[str] = mapped_column(Text, ForeignKey("drive_records.identifier"), nullable=False)

class parity_record(Base):
    __tablename__ = "parity_records"
    __table_args__ = (UniqueConstraint("parity_id", "part_sequence"),)

    # Parity ID is used as the file name in the system.
    parity_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[str] = mapped_column(Text, ForeignKey("file_records.identifier"), nullable=False)  # Set by a UUID4
    # What sequence it is, and thefore in what sequence it should be reconstructed. Lowest = First part of file
    location: Mapped[str] = mapped_column(Text, ForeignKey("drive_records.identifier"), nullable=False)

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
    # TODO: Make the code obey this variable.
    max_usage: Mapped[int] = mapped_column(Integer, default=100, nullable=False)  # Measured in percentage

class machine_record(Base):
    __tablename__ = "machine_records"

    identifier: Mapped[str] = mapped_column(Text, primary_key=True)
    host: Mapped[str] = mapped_column(Text)