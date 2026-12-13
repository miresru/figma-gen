"""High level entry point: a `.fig` path in, a decoded Kiwi `Message` out."""

from __future__ import annotations

from pathlib import Path

from .container import FigContainer, image_members, read_image
from .kiwi import Decoder, Schema, decode_binary_schema

MESSAGE_ROOT = "Message"


class FigFile:
    def __init__(self, path: str | Path, container: FigContainer) -> None:
        self.path = Path(path)
        self.container = container
        self.schema: Schema = decode_binary_schema(container.schema_bytes)

        decoder = Decoder(self.schema)
        self.message: dict = decoder.decode(container.message_bytes, MESSAGE_ROOT)
        self.unconsumed = decoder.unconsumed
        self.extra_blocks = max(0, len(container.blocks) - 2)

    @classmethod
    def load(cls, path: str | Path) -> "FigFile":
        return cls(path, FigContainer.load(path))

    @property
    def node_changes(self) -> list[dict]:
        return self.message.get("nodeChanges", [])

    @property
    def blobs(self) -> list[bytes]:
        return self.message.get("blobs", [])

    def image_names(self) -> list[str]:
        """Полные имена записей с картинками (``images/<хэш>``) — без чтения данных."""
        return image_members(self.path)

    def image_data(self, name: str) -> bytes | None:
        """Содержимое картинки по её полному имени в архиве."""
        return read_image(self.path, name)

    @staticmethod
    def image_hash(paint: dict) -> str | None:
        """Хэш картинки из краски IMAGE в виде шестнадцатеричной строки.

        В файле хэш — 20 сырых байт; имя записи в ZIP — те же байты, записанные
        шестнадцатеричными парами.
        """
        raw = (paint.get("image") or {}).get("hash") if isinstance(paint.get("image"), dict) else None
        if isinstance(raw, bytes):
            return raw.hex()
        if isinstance(raw, str):
            return raw
        return None

    @staticmethod
    def node_type(change: dict) -> str:
        return change.get("type") or "UNKNOWN"

    def by_type(self) -> dict[str, list[dict]]:
        grouped: dict[str, list[dict]] = {}
        for change in self.node_changes:
            grouped.setdefault(self.node_type(change), []).append(change)
        return dict(sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0])))

    def type_counts(self) -> dict[str, int]:
        return {name: len(items) for name, items in self.by_type().items()}

    def enum_values(self, name: str) -> dict[str, int]:
        return self.schema.definition(name).values_by_name

    def describe(self) -> str:
        lines = [self.container.describe()]
        counts = self.schema.counts()
        lines.append(f"schema    : {len(self.schema)} definitions")
        lines.append(
            "            " + ", ".join(f"{kind}={count}" for kind, count in counts.items())
        )
        top = ", ".join(
            f"{name}[{len(value)}]" if isinstance(value, (list, bytes)) else f"{name}={value}"
            for name, value in self.message.items()
            if not isinstance(value, str) or len(value) < 40
        )
        lines.append(f"message   : {top}")
        lines.append(f"consumed  : {len(self.container.message_bytes) - self.unconsumed} of {len(self.container.message_bytes)} bytes")
        if self.extra_blocks:
            lines.append(f"note      : {self.extra_blocks} additional chunk(s) ignored")
        return "\n".join(lines)
