"""Картинки из заливок Figma: какие нужны и как их достать из `.fig`.

Краска типа ``IMAGE`` ссылается на картинку хэшем, а сама картинка лежит
отдельной записью ZIP-архива — в каталоге ``images/`` под именем этого хэша.
Чтобы в CSS попал работающий URL, картинку надо вынуть из архива, положить в
статику проекта и назвать так, как на неё ссылается сгенерированный SCSS.

Каталог статики генератор считает своим целиком (см. `clean.own_directory`),
поэтому картинки просто перезаписываются: удалять их по одной не нужно.

Модуль общий для стадий `styles` и `components`: обе собирают CSS из одних и
тех же заливок, и обеим нужен один и тот же файл в статике.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .config import display
from .source.container import image_extension
from .source.figfile import FigFile
from .source.model import PAINT_KEYS


@dataclass
class Manifest:
    """Что получилось при выгрузке картинок.

    ``names`` — соответствие «хэш картинки в Figma -> имя файла в статике»:
    по нему краска превращается в URL. ``missing`` — хэши, на которые заливки
    ссылаются, а записей в архиве нет: такое бывает у документов, собранных из
    чужих копий, и об этом нужно сказать вслух.
    """

    directory: Path | None = None
    names: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    written: int = 0

    def url(self, image_hash: str | None, url_prefix: str) -> str | None:
        """URL картинки по её хэшу; ``None``, если картинка не выгружена."""
        if not image_hash:
            return None
        name = self.names.get(image_hash)
        if name is None:
            return None
        prefix = url_prefix.rstrip("/")
        if not prefix and url_prefix.startswith("/"):
            return f"/{name}"
        return f"{prefix}/{name}" if prefix else name


def paint_hashes(paints, found: list[str], seen: set[str]) -> None:
    """Дописать в ``found`` хэши картинок из списка красок."""
    for paint in paints or []:
        if not isinstance(paint, dict) or paint.get("type") != "IMAGE":
            continue
        image_hash = FigFile.image_hash(paint)
        if image_hash and image_hash not in seen:
            seen.add(image_hash)
            found.append(image_hash)


def image_hashes(source) -> list[str]:
    """Хэши картинок, которые нужны CSS, в порядке встречи.

    Идём не по всему документу, а только по тем узлам, из которых собирается
    CSS: ``source`` — список изменений, отобранных вызывающей стадией. Так
    картинка из библиотечного компонента, к которому ничего не применено, в
    статику не попадёт.
    """
    found: list[str] = []
    seen: set[str] = set()
    for change in source:
        for key in PAINT_KEYS:
            paint_hashes(change.get(key), found, seen)
    return found


def scan(directory: Path | None = None, url_prefix: str | None = None) -> Manifest:
    """Ведомость по уже выгруженным картинкам — без чтения архива.

    Нужна компонентам: их стадия может идти после `styles`, и тогда картинки
    уже лежат в статике под именами-хэшами. Достаточно прочитать имена файлов,
    чтобы собрать те же URL, что и при выгрузке.
    """
    target = Path(directory) if directory is not None else config.IMAGES_DIR
    prefix = url_prefix if url_prefix is not None else config.IMAGES_URL
    manifest = Manifest(directory=target)

    for item in sorted(target.glob("*")):
        if not item.is_file():
            continue
        stem, dot, extension = item.name.partition(".")
        if not dot or not extension:
            continue
        manifest.names[stem] = item.name

    print(f"[assets] картинок в статике: {len(manifest.names)} в {display(target)}/")
    return manifest


def export(
    fig: FigFile,
    changes,
    directory: Path | None = None,
    url_prefix: str | None = None,
) -> Manifest:
    """Выгрузить картинки, на которые ссылаются заливки, в каталог статики.

    ``changes`` — те узлы, из которых собирается CSS: стили или компоненты.
    Разбираются только перечисленные ими краски, поэтому в статику попадают
    исключительно нужные файлы. Имя файла — тот же хэш, что и в Figma, плюс
    расширение по содержимому: хэш уникален, поэтому имена не разъезжаются при
    повторных прогонах, а повторная выгрузка просто перезаписывает те же файлы.
    """
    target = Path(directory) if directory is not None else config.IMAGES_DIR
    prefix = url_prefix if url_prefix is not None else config.IMAGES_URL
    manifest = Manifest(directory=target)

    wanted = image_hashes(changes)
    if not wanted:
        return manifest

    available = {Path(name).name: name for name in fig.image_names()}
    target.mkdir(parents=True, exist_ok=True)

    for image_hash in wanted:
        name = available.get(image_hash)
        data = fig.image_data(name) if name else None
        if data is None:
            manifest.missing.append(image_hash)
            continue

        extension = image_extension(data)
        if not extension:
            manifest.missing.append(image_hash)
            continue

        file_name = f"{image_hash}.{extension}"
        (target / file_name).write_bytes(data)
        manifest.names[image_hash] = file_name
        manifest.written += 1

    print(f"[assets] картинок выгружено: {manifest.written} в {display(target)}/")
    for image_hash in manifest.missing:
        print(f"[assets] внимание: картинки {image_hash} нет в архиве .fig", flush=True)
    return manifest


def clean(directory: Path | None = None) -> None:
    """Стереть каталог картинок целиком — он принадлежит генератору."""
    target = Path(directory) if directory is not None else config.IMAGES_DIR
    if target.is_dir():
        shutil.rmtree(target)
