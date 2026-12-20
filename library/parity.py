from library.database.manage import get_session
from library.database import tables
from zfec import Encoder, Decoder
from library import storage

class parity:
    def __init__(self):
        self.parity_drives = self.get_parity_drives()
        self.parity_drive_count = len(self.parity_drives)

    def get_parity_drives(self):
        with get_session() as session:
            drives = (
                session.query(tables.drive_record)
                .filter(tables.drive_record.parity == True)
                .all()
            )
        return [
            storage.drive(d.directory, d.identifier, d.machine_id) for d in drives
        ]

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
    
    def save_parity(self, parity_blocks:list[bytes], file_id:str):
        """
        Saves the parity for a specific file
        """
        file_id = storage.gen_file_id()
        drive = self.get_free_parity_drive()
        if not drive:
            return False

        # TODO: Make this split the parity file into multiple bits if its a large parity file
        success = drive.write(parity_blocks, file_id=file_id, sequence_id=0)
        if success:
            with get_session() as session:
                record = tables.parity_record(
                    parity_id=file_id,
                    file_id=file_id,
                    location=drive.uuid,
                )
                session.add(record)
                session.commit()
            return True
        else:
            return False

    def create_parity(self, file_bytes:bytes, block_counts=4) -> list[bytes]:
        """
        Generates the maths for parity reconstruction.
        block counts are how many total pieces the file was split into.
        Returns the blocks of data specifically meant for parity.
        """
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