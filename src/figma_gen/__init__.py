"""figma-gen: генератор дизайн-системы из локального файла Figma.

Конвейер разбит на стадии. Каждая стадия — отдельный модуль с функцией
``run()`` и своим CLI, поэтому её можно запускать и в одиночку:

1. ``figma_gen.tokens.extract`` — ``.fig`` -> JSON-дамп переменных;
2. ``figma_gen.tokens.render``  — дамп -> файлы токенов (по файлу на коллекцию);
3. ``figma_gen.components``     — ``.fig`` -> SCSS компонентов и разметка движка.

Сеть не нужна: ``.fig`` разбирается прямо из файла. Весь конвейер целиком::

    figma-gen

или по шагам::

    figma-gen tokens
    figma-gen components

Настройки читаются из ``figma-gen.toml`` (см. :mod:`figma_gen.config`).

Стили Figma отдельной стадией не печатаются: в CSS попадают только те, что
применены к компоненту, и разбирает их стадия ``components``. Прежний код
стадии остался исходником в ``figma_gen/styles/``.
"""

from __future__ import annotations

from . import config

__version__ = "0.1.0"

__all__ = ["config", "__version__"]
