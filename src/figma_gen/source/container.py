"""Container level of a Figma `.fig` file.

A `.fig` file is a ZIP archive; the real payload lives in its `canvas.fig` member:

    [8]  ASCII magic - `fig-kiwi` for design files, `fig-makee` for Figma Make
    [4]  uint32 LE format version
    ...  repeated chunks: uint32 LE compressed length, then that many payload bytes

Chunk 0 is the Kiwi schema (raw DEFLATE). Chunk 1 is the document message
(Zstandard on modern files, raw DEFLATE on older ones). Never assume there are
exactly two chunks - loop until the buffer ends.
"""

from __future__ import annotations

import io
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

MAGIC_LEN = 8
CANVAS_MEMBER = "canvas.fig"
IMAGE_PREFIX = "images/"
IMAGE_EXTENSIONS = {
    b"\xff\xd8\xff": "jpg",
    b"\x89PNG\r\n\x1a\n": "png",
    b"GIF8": "gif",
}
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
SCHEMA_CHUNK = 0
MESSAGE_CHUNK = 1


def is_zip(data: bytes) -> bool:
    return data[:2] == b"PK"


def looks_like_canvas(data: bytes) -> bool:
    return data[:4] == b"fig-"


def zip_entries(path: str | Path) -> list[tuple[str, int]]:
    with zipfile.ZipFile(path) as archive:
        return [(info.filename, info.file_size) for info in archive.infolist()]


def image_members(path: str | Path) -> list[str]:
    """Имена записей ZIP, в которых лежат картинки документа.

    Figma кладёт их в каталог `images/` под именем хэша, на который ссылается
    краска типа IMAGE. Расширения у записи нет — формат определяется по
    содержимому, а не по имени.
    """
    if not Path(path).is_file() or Path(path).read_bytes()[:2] != b"PK":
        return []
    with zipfile.ZipFile(path) as archive:
        return [
            info.filename
            for info in archive.infolist()
            if info.filename.startswith(IMAGE_PREFIX) and not info.is_dir()
        ]


def read_image(path: str | Path, name: str) -> bytes | None:
    """Содержимое записи с картинкой по её полному имени в архиве (``images/<хэш>``)."""
    try:
        with zipfile.ZipFile(path) as archive:
            return archive.read(name)
    except (KeyError, OSError, zipfile.BadZipFile):
        return None


def image_extension(data: bytes) -> str:
    """Расширение файла по его «магическим» байтам; пусто, если формат незнаком."""
    for magic, extension in IMAGE_EXTENSIONS.items():
        if data.startswith(magic):
            return extension
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return ""


def canvas_bytes(path: str | Path) -> bytes:
    """Return the `canvas.fig` payload, whether the file is a ZIP or already raw."""
    raw = Path(path).read_bytes()
    if not is_zip(raw):
        return raw

    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if CANVAS_MEMBER in archive.namelist():
            return archive.read(CANVAS_MEMBER)

        for name in archive.namelist():
            data = archive.read(name)
            if looks_like_canvas(data):
                return data

    raise ValueError(f"{path}: no canvas.fig member found")


def split_chunks(data: bytes) -> tuple[str, int, list[bytes]]:
    """Split a `canvas.fig` buffer into (magic, version, compressed chunks)."""
    if not looks_like_canvas(data):
        raise ValueError(f"unexpected magic {data[:MAGIC_LEN]!r}")

    magic = data[:MAGIC_LEN].decode("ascii", "replace")
    version = struct.unpack_from("<I", data, MAGIC_LEN)[0]

    offset = MAGIC_LEN + 4
    chunks: list[bytes] = []
    while offset < len(data):
        if offset + 4 > len(data):
            raise ValueError(f"truncated chunk header at offset {offset}")
        length = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        end = offset + length
        if end > len(data):
            raise ValueError(f"chunk at offset {offset} overruns the buffer")
        chunks.append(data[offset:end])
        offset = end

    return magic, version, chunks


def _zstd_decompress(payload: bytes) -> bytes:
    try:
        from compression import zstd  # Python 3.14+
    except ImportError:
        try:
            import zstandard
        except ImportError as error:
            raise RuntimeError(
                "чанк .fig сжат Zstandard, а модуль zstandard не установлен: "
                "pip install zstandard"
            ) from error

        return zstandard.ZstdDecompressor().decompressobj().decompress(payload)
    return zstd.decompress(payload)


def inflate_chunk(payload: bytes) -> bytes:
    """Zstandard when the frame magic is present, raw DEFLATE otherwise."""
    if payload[:4] == ZSTD_MAGIC:
        return _zstd_decompress(payload)
    return zlib.decompress(payload, -zlib.MAX_WBITS)


@dataclass
class FigContainer:
    path: Path | None
    magic: str
    version: int
    chunks: list[bytes] = field(default_factory=list)
    blocks: list[bytes] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path) -> "FigContainer":
        raw = canvas_bytes(path)
        magic, version, chunks = split_chunks(raw)
        blocks = [inflate_chunk(chunk) for chunk in chunks]
        return cls(Path(path), magic, version, chunks, blocks)

    @property
    def schema_bytes(self) -> bytes:
        return self.blocks[SCHEMA_CHUNK]

    @property
    def message_bytes(self) -> bytes:
        return self.blocks[MESSAGE_CHUNK]

    def describe(self) -> str:
        lines = [
            f"file      : {self.path}",
            f"magic     : {self.magic}",
            f"version   : {self.version}",
            f"chunks    : {len(self.chunks)}",
        ]
        for index, (chunk, block) in enumerate(zip(self.chunks, self.blocks)):
            lines.append(
                f"  chunk {index}: {len(chunk):>7} compressed -> {len(block):>7} bytes"
            )
        return "\n".join(lines)
