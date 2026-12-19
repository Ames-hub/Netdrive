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
        return drives

    def generate_parity(self, file_bytes:bytes, block_counts=4):
        """
        Generates the maths for parity reconstruction.
        block counts are how many total pieces the file was split into.
        """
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