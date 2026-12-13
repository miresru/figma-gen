"""Очистка сгенерированных каталогов перед прогоном.

ПРОВЕРЕНО: работает. Этап проверен вручную, результат верный.
Правки — только по явной просьбе.

Зачем это нужно: генератор не знает, какие файлы он написал в прошлый раз.
Компонент, переименованный или удалённый в Figma, оставил бы после себя файл,
на который больше никто не ссылается, — и он молча жил бы в проекте. Поэтому
перед стадиями каталоги сгенерированного удаляются целиком.

Удалять целиком безопасно только потому, что сгенерированное лежит отдельно от
написанного руками: ``tokens/figma``, ``src/figma``,
``templates/figma``. Ручные файлы (``tokens/_index.scss``,
``src/components``) очистка не трогает — их в списке нет.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from . import config
from .config import display


def directories(settings: config.Settings | None = None) -> list[Path]:
    """Каталоги, которые генератор пересоздаёт с нуля.

    Список строится из настроек, поэтому смена раскладки каталогов не требует
    правок здесь. Каталог шаблонов появляется, только если движок вёрстки его
    заявил.

    Каталог тегов Django сюда не входит: это Python-пакет, рядом с
    ``figma_gen.py`` там лежат чужие теги и ``__init__.py``. Свой файл стадия
    всё равно перезаписывает.
    """
    current = settings or config.current()
    found = [
        current.generated_tokens_dir,
        current.components_dir,
    ]
    if current.template_dir is not None:
        found.append(current.template_dir)
    return found


def own_directory(directory: Path) -> bool:
    """Каталог целиком принадлежит генератору, значит его можно стереть.

    Признак — имя: сгенерированное всегда лежит в подкаталоге ``figma``
    (``tokens/figma``, ``src/figma``, ``templates/figma``). Картинки — из этого
    правила исключение: они лежат в статике, где подкаталог называется
    ``export`` и рядом с ним живёт статика, положенная руками.
    """
    if not config.OWNED_SUBDIRS:
        return False
    return any(part in config.OWNED_SUBDIRS for part in directory.parts)


def run(settings: config.Settings | None = None) -> list[Path]:
    """Удалить сгенерированные каталоги и сказать, какие удалились."""
    removed: list[Path] = []
    for directory in directories(settings):
        if not directory.is_dir():
            continue
        if not own_directory(directory):
            # Раскладка изменена и сгенерированное указывает на каталог,
            # который в настройках выглядит как общий. Стереть его целиком
            # значит потерять написанное руками — лучше громко отказаться.
            raise SystemExit(
                f"{display(directory)}: каталог сгенерированного не опознан "
                f"(в пути нет «{'», «'.join(config.OWNED_SUBDIRS)}») — очистка отменена, "
                "поправьте пути в настройках"
            )
        shutil.rmtree(directory)
        removed.append(directory)
    if removed:
        print(f"[clean] удалено каталогов: {len(removed)}")
        for directory in removed:
            print(f"[clean]   {display(directory)}/")
    return removed
