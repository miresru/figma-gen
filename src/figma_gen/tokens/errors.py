"""Ошибки генерации токенов.

Своя иерархия нужна, чтобы стадия могла собрать все недопустимые имена и упасть
один раз: править Figma по одной переменной за прогон — слишком долго.
"""

from __future__ import annotations


class TokenNameError(Exception):
    """Имя из Figma не превращается в имя SCSS-переменной."""


class InvalidTokenName(TokenNameError):
    """Сегмент имени содержит символы, недопустимые в CSS-идентификаторе."""

    def __init__(
        self,
        collection_name: str,
        group: str,
        leaf: str,
        mode_name: str | None,
        segment: str,
    ) -> None:
        self.collection_name = collection_name
        self.group = group
        self.leaf = leaf
        self.mode_name = mode_name
        self.segment = segment
        super().__init__(f'недопустимый сегмент имени: "{segment}"')

    @property
    def figma_name(self) -> str:
        """Полное имя переменной, как оно записано в Figma."""
        return f"{self.group}/{self.leaf}" if self.group else self.leaf

    def __str__(self) -> str:
        parts = [f'коллекция "{self.collection_name}"']
        if self.mode_name:
            parts.append(f'режим "{self.mode_name}"')
        parts.append(f'переменная "{self.figma_name}"')
        return ", ".join(parts) + f' — сегмент "{self.segment}"'


class InvalidTokenNames(TokenNameError):
    """Одна или несколько переменных дали недопустимое имя. Стадия прерывается."""

    def __init__(self, problems: list[InvalidTokenName]) -> None:
        self.problems = problems
        head = f"недопустимые имена переменных Figma ({len(problems)}):"
        lines = [head]
        lines.extend(f"  - {problem}" for problem in problems)
        lines.append("Разрешены только a-z, 0-9, - и _; кириллицу и спецсимволы исправьте в Figma.")
        super().__init__("\n".join(lines))
