"""Движки вёрстки.

Разметка у Pelican и Django одна, а обёртка вокруг неё разная, поэтому под
каждый движок свой класс. Имя движка берётся из конфига, в
``[components] framework``.

``none`` — разметку не печатаем вообще: бывает, что нужны только токены и
стили.
"""

from __future__ import annotations

from pathlib import Path

from .base import Backend, File, Prepared, html_header, join, prepare
from .django import DjangoBackend
from .pelican import PelicanBackend

#: Класс движка по имени из конфига. ``None`` — шаблоны не нужны.
BACKENDS: dict[str, type[Backend] | None] = {
    "pelican": PelicanBackend,
    "django": DjangoBackend,
    "none": None,
}


def backend_for(framework: str, directory: Path | None = None,
                templatetags: Path | None = None) -> Backend | None:
    """Собрать движок по имени.

    Неизвестное имя — ошибка: лучше остановиться, чем молча ничего не
    напечатать. Проверка имени есть и в конфиге, но здесь она дешевле.
    """
    if framework not in BACKENDS:
        known = ", ".join(sorted(BACKENDS))
        raise SystemExit(f"Неизвестный движок вёрстки: {framework} (есть: {known})")
    factory = BACKENDS[framework]
    if factory is None:
        return None
    return factory(directory, templatetags)


__all__ = [
    "BACKENDS",
    "Backend",
    "DjangoBackend",
    "File",
    "PelicanBackend",
    "Prepared",
    "backend_for",
    "html_header",
    "join",
    "prepare",
]
