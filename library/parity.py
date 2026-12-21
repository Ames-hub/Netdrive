from library.database.manage import get_session
from library.database import tables
from zfec import Encoder, Decoder
from library import storage

class parityfile:
    def __init__(self, file_id:str):
        self.parity_drives = self.get_parity_drives()
        self.parity_drive_count = len(self.parity_drives)
        self.file_id = file_id

    def check_has_parity(self):
        with get_session() as session:
            record = (
                session.query(tables.parity_record)
                .filter(tables.parity_record.file_id == self.file_id)
                .one_or_none()
            )
        return record is not None

    def get_parity_drives(self):
        with get_session() as session:
            drives = (
                session.query(tables.drive_record)
                .filter(tables.drive_record.parity == True)
                .all()
            )
        return [
            storage.drive(d.identifier) for d in drives
        ]

    def get_parity_enabled(self) -> bool:
        return self.parity_drive_count > 0  # Parity enabled if drive count > 0

    def get_free_parity_drive(self) -> storage.drive | None:
        """
        Returns the parity drive with the most available storage
        """
        # TODO: Check this works as intended
        most_free_drive_list = sorted(self.parity_drives, key="free")
        if len(most_free_drive_list) != 0:
            return most_free_drive_list[0]
        else:
            return None
    
    def save_parity(self, parity_blocks:list[bytes]):
        """
        Saves the parity for a specific file
        """
        parity_id = storage.gen_file_id()
        drive = self.get_free_parity_drive()
        if not drive:
            return False

        # TODO: Make this split the parity file into multiple bits if its a large parity file
        success = drive.write(parity_blocks, file_id=parity_id, sequence_id=0, write_record=False)
        if success:
            with get_session() as session:
                record = tables.parity_record(
                    parity_id=parity_id,
                    file_id=self.file_id,
                    location=drive.uuid,
                )
                session.add(record)
                session.commit()
            return True
        else:
            return False

    def create_parity(self) -> list[bytes]:
        """
        Generates the maths for parity reconstruction.
        block counts are how many total pieces the file was split into.
        Returns the blocks of data specifically meant for parity.
        """
        with get_session() as session:
            file_record = (
                session.query(tables.file_record)
                .filter(tables.file_record.identifier == self.file_id)
                .one_or_none()
            )
            part_records = (
                session.query(tables.part_record)
                .filter(tables.part_record.file_id == self.file_id)
                .all()
            ) 
            if not file_record:
                return False
            if not part_records:
                return False

        block_counts = len(part_records)
        drive = storage.drive()
        file_bytes = []
        for part in part_records:
            data = drive.read(file_id=self.file_id, sequence_id=part.sequence_number)
            if not data:
                return False
            file_bytes.append(data)

        # TODO: Confirm the parity file can be used to reconstruct data
        encoder = Encoder(block_counts, block_counts + self.parity_drive_count)

        # Divide data into equal-sized pieces.
        size = (len(file_bytes) + block_counts - 1) // block_counts
        size = max(1, size)

        pieces = [
            file_bytes[i * size:(i + 1) * size].ljust(size, b"\x00")
            for i in range(block_counts)
        ]

        return encoder.encode(pieces, list(range(block_counts + self.parity_drive_count)))

    def write_parity(self, file_id:str) -> bool:
        """
        Creates and then saves parity and returns success.
        """
        parity = self.create_parity(file_id)
        success = self.save_parity(parity, file_id)
        if not parity or not success:
            return False
        else:
            return True

    def reconstruct_file(self, file_blocks: list[tuple[bytes, int]], original_size:int, block_counts=4):
        """
        Reconstructs a file using solomon-reed parity math.
        File blocks are expected to be list of tuples, tuple expected to contain (file bytes, start of block's index in the file)
        original size is how many bytes the file originally had, used to cut out the padding.
        block counts are how many total pieces the file was split into. File blocks contains what survived.
        """
        decoder = Decoder(block_counts, len([f[0] for f in file_blocks]))
        pieces = decoder.decode(len(file_blocks), [f[1] for f in file_blocks])
        reconstruction = b"".join(pieces)[:original_size]
        return reconstruction