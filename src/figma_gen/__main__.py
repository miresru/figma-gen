"""Командная строка ``figma-gen``: прогон стадий конвейера по порядку.

Опции стадий намеренно не перечислены здесь по одной: у каждой стадии свой
набор параметров, и он меняется вместе с самой стадией. Поэтому имя модуля
берётся из таблицы `STAGE_MODULES`, а лишние для этой стадии опции просто не
передаются (см. :func:`run_stage`). Так ``figma-gen --fig other.fig styles``
работает, хотя у стадии `tokens` нет опции ``--dump``.
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import sys
from typing import Any

from . import config
from . import clean

# Имя модуля на каждую стадию. Стадия `components` — пакет, поэтому у неё своя
# функция `run()` в `__init__.py`.
STAGE_MODULES = {
    "plan": "figma_gen.plan",
    "extract": "figma_gen.tokens.extract",
    "tokens": "figma_gen.tokens.render",
    "styles": "figma_gen.styles.fonts",
    "components": "figma_gen.components",
    "frames": "figma_gen.frames",
}

# Что понимает каждая стадия. Ключ — имя опции командной строки без дефисов.
STAGE_OPTIONS = ("fig", "dump", "out_dir", "keep_dump")


def run_stage(stage: str, options: dict[str, Any]) -> None:
    """Запустить одну стадию, передав ей только те опции, которые она принимает."""
    module = importlib.import_module(STAGE_MODULES[stage])
    run = module.run
    accepted = set(inspect.signature(run).parameters)
    run(**{key: value for key, value in options.items() if key in accepted})


def build_parser() -> argparse.ArgumentParser:
    """Разбор аргументов командной строки."""
    parser = argparse.ArgumentParser(
        prog="figma-gen",
        description="Сборка дизайн-системы из локального файла Figma (`.fig`).",
        epilog=(
            "Стадии по умолчанию берутся из настроек (ключ `stages`). "
            "Настройки: файл figma-gen.toml, путь можно задать переменной "
            f"окружения {config.ENV_VAR} или опцией --config."
        ),
    )
    parser.add_argument(
        "stages",
        nargs="*",
        choices=sorted(config.AVAILABLE_STAGES),
        metavar="STAGE",
        help="что выполнить: " + ", ".join(config.AVAILABLE_STAGES) + " (по умолчанию — из настроек)",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help="файл настроек; без него поиск идёт вверх от текущего каталога",
    )
    parser.add_argument("--fig", metavar="PATH", help="файл .fig (по умолчанию — из настроек)")
    parser.add_argument("--dump", metavar="PATH", help="дамп переменных (по умолчанию — из настроек)")
    parser.add_argument(
        "--out-dir",
        metavar="PATH",
        help="куда писать результат (по умолчанию — из настроек, у каждой стадии свой каталог)",
    )
    parser.add_argument(
        "--keep-dump",
        action="store_true",
        default=None,
        help="не удалять промежуточный дамп переменных",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Точка входа ``figma-gen``."""
    parser = build_parser()
    args = parser.parse_args(argv)

    settings = config.use(args.config) if args.config else config.current()

    for line in settings.describe():
        print(f"[gen] {line}")

    stages = args.stages or list(settings.stages)
    if not stages:
        parser.error("не указано ни одной стадии и ключ `stages` в настройках пуст")

    options: dict[str, Any] = {
        "fig": args.fig,
        "dump": args.dump,
        "out_dir": args.out_dir,
        "keep_dump": args.keep_dump,
    }

    if all(stage in {"plan", "styles", "frames"} for stage in stages):
        pass
    elif args.out_dir:
        # Каталог задан вручную: он общий для всех стадий, поэтому угадать,
        # что в нём сгенерировано, нельзя. Чистим только раскладку по умолчанию.
        print("[clean] пропущена: указан --out-dir")
    else:
        print("[gen] очистка сгенерированного")
        clean.run(settings)

    for index, stage in enumerate(stages):
        if index:
            print()
        print(f"[gen] стадия: {stage}")
        run_stage(stage, options)

    print()
    print(f"[gen] конвейер завершён: {len(stages)} стадий")
    return 0


if __name__ == "__main__":
    sys.exit(main())
