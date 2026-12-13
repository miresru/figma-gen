"""Настройки конвейера: пути, порядок стадий.

Настройки живут в одном TOML-файле (`figma-gen.toml`) в корне проекта. Модуль
читает его и отдаёт плоский набор значений: остальные модули обращаются к ним
как к обычным именам (`config.SOURCE_FILE`, `config.GENERATED_TOKENS_DIR`) и не
знают, откуда они взялись.

Искать файл не нужно: он находится сам, вверх от текущего каталога, по имени
`figma-gen.toml` (запасное имя — `config.toml`). Путь можно задать явно —
переменной окружения `FIGMA_GEN_CONFIG` или ключом `--config`. Каталог, в
котором лежит найденный файл, считается корнем проекта: все относительные пути
в настройках отсчитываются именно оттуда.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

# Имя файла настроек и запасное имя — на случай, когда `config.toml` в проекте
# уже занят чем-то другим.
CONFIG_NAME = "figma-gen.toml"
FALLBACK_NAME = "config.toml"
ENV_VAR = "FIGMA_GEN_CONFIG"

# Порядок стадий. Каждая стадия — модуль с функцией `run()` и своим CLI.
# Стадия `styles` выгружает справочник текстовых стилей.
STAGES = ("extract", "tokens", "styles", "components", "frames")
AVAILABLE_STAGES = (*STAGES, "plan")

# Движки, под которые умеем писать разметку компонентов.
FRAMEWORKS = ("pelican", "django", "none")

# Подставляется в шапку каждого сгенерированного файла.
GENERATOR = "figma-gen"

# Имя сводного файла: он собирает воедино всё, что генератор написал в каталоге.
INDEX_FILE = "_index.scss"

# Подкаталоги, куда генератор пишет свои файлы. Отделены от написанного
# руками, потому что стадия очистки удаляет их целиком: если бы сгенерированное
# лежало вперемешку с ручным, стирать было бы нечего без риска задеть чужое.
GENERATED_SUBDIR = "figma"
EXPORT_SUBDIR = "exp"

# Имя подкаталога статики, куда складываются картинки из `.fig`. Отдельное от
# GENERATED_SUBDIR: картинки лежат не в подкаталоге `figma`, а рядом с
# положенной руками статикой, и своим подкаталогом отделены от неё.
ASSETS_SUBDIR = "export"

# Подкаталоги, по которым очистка узнаёт своё. Каталог удаляется целиком,
# только если один из них встречается в его пути: иначе раскладка изменена и
# под видом сгенерированного можно стереть написанное руками.
OWNED_SUBDIRS = (GENERATED_SUBDIR, EXPORT_SUBDIR, ASSETS_SUBDIR)


@dataclass(frozen=True)
class Settings:
    """Разобранные настройки: пути уже абсолютные, имена файлов — как записаны.

    Отдельный объект, а не набор глобальных переменных, нужен ради тестов: можно
    собрать настройки для временного каталога и не трогать файл проекта.
    """

    path: Path
    root: Path
    source_file: Path
    dump_path: Path
    tokens_dir: Path
    components_dir: Path
    framework: str
    template_dir: Path | None
    templatetags_dir: Path | None
    images_dir: Path
    images_url: str
    stages: tuple[str, ...]

    def describe(self) -> list[str]:
        """Строки для консоли: что и куда генератор собирается писать."""
        lines = [
            f"настройки: {display(self.path)}",
            f"источник: {display(self.source_file)}",
            f"токены: {display(self.generated_tokens_dir)}/",
            f"картинки: {display(self.images_dir)}/ -> {self.url_for_images()}/",
            f"компоненты: {display(self.components_dir)}/ (движок: {self.framework})",
        ]
        if self.template_dir is not None:
            lines.append(f"шаблоны: {display(self.template_dir)}/")
        if self.templatetags_dir is not None:
            lines.append(f"теги шаблонов: {display(self.templatetags_dir)}/")
        return lines

    def url_for_images(self) -> str:
        """Префикс URL каталога картинок, без хвостового слэша."""
        return self.images_url.rstrip("/")

    def image_url(self, name: str) -> str:
        """URL одной картинки: ``assets/export/bg.jpg``."""
        return f"{self.url_for_images()}/{name}" if self.url_for_images() else name

    @property
    def generated_tokens_dir(self) -> Path:
        """Каталог сгенерированных токенов: ``tokens/figma``.

        Это тот же ``tokens_dir``: настройки уже указывают его внутри
        подкаталога сгенерированного. Отдельное имя нужно, чтобы код, которому
        важен именно сгенерированный каталог (очистка, стадии), не зависел от
        того, как записан ``dir`` в настройках.
        """
        return self.tokens_dir


# Текущие настройки. None означает «ещё не читали» — файл ищется при первом
# обращении, чтобы импорт модуля ничего не читал с диска.
_settings: Settings | None = None

# Старые имена настроек -> поля `Settings`. Оставлены, чтобы уже написанный код
# мог писать `config.FIG_PATH` и не знать про `Settings`.
_ALIASES = {
    "CONFIG_PATH": "path",
    "FIG_PATH": "source_file",
}


def __getattr__(name: str) -> object:
    """Настройка по имени, написанному заглавными буквами.

    `config.SOURCE_FILE` — это поле `source_file` текущих настроек: имена
    настроек пишутся заглавными, а поля `Settings` строчными, поэтому одного
    `_ALIASES` мало. Сначала пробуем таблицу старых имён, потом само поле или
    свойство `Settings` (`GENERATED_TOKENS_DIR` — вычисляемый путь).
    """
    field = _ALIASES.get(name)
    if field is None:
        lowered = name.lower()
        if lowered in Settings.__dataclass_fields__ or hasattr(Settings, lowered):
            field = lowered
    if field is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(current(), field)


def load(path: object = None) -> Settings:
    """Прочитать настройки и запомнить их как текущие.

    Без аргумента файл ищется сам: сначала по переменной окружения, потом вверх
    от текущего каталога. Ошибки чтения прекращают работу с объяснением — без
    настроек конвейер всё равно ничего осмысленного не сделает.
    """
    global _settings
    if path is not None:
        target = Path(path).expanduser()
    elif os.environ.get(ENV_VAR):
        target = Path(os.environ[ENV_VAR]).expanduser()
    else:
        found = _search(Path.cwd())
        if found is None:
            raise SystemExit(
                f"нет файла настроек {CONFIG_NAME} ни в одном каталоге выше {Path.cwd()} — "
                f"создайте его в корне проекта или укажите путь ключом --config "
                f"(либо переменной окружения {ENV_VAR})"
            )
        target = found

    target = target.resolve()
    if not target.is_file():
        raise SystemExit(f"нет файла настроек {target}")

    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as error:
        raise SystemExit(f"{target}: файл настроек не читается: {error}")

    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as error:
        raise SystemExit(f"{target} не является корректным TOML: {error}")

    _settings = _build(target, data)
    return _settings


def use(path: object) -> Settings:
    """Явно задать файл настроек — то же, что ``load(path)``."""
    return load(path)


def current() -> Settings:
    """Текущие настройки; при первом обращении файл находится и читается сам."""
    if _settings is None:
        load()
    assert _settings is not None  # load() либо заполнил настройки, либо вышел с ошибкой
    return _settings


def display(path: object) -> str:
    """Путь относительно корня проекта, с прямыми слэшами — для сообщений в консоли.

    Настроек может ещё не быть (модуль зовут из чужого кода до `load()`) —
    тогда путь печатается как есть, и это не ошибка.
    """
    candidate = Path(path)
    if _settings is not None:
        try:
            return candidate.resolve().relative_to(_settings.root).as_posix()
        except ValueError:
            pass
    return str(candidate)


def _search(start: Path) -> Path | None:
    """Ближайший файл настроек вверх по дереву каталогов, или ``None``."""
    for directory in (start, *start.parents):
        for name in (CONFIG_NAME, FALLBACK_NAME):
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None


def _build(path: Path, data: dict) -> Settings:
    """Превратить разобранный TOML в `Settings`, подставив умолчания."""
    root = path.parent
    source = _section(data, "source")
    tokens = _section(data, "tokens")
    components = _section(data, "components")
    assets = _section(data, "assets")

    framework = str(components.get("framework") or "none").strip().lower()
    if framework not in FRAMEWORKS:
        raise SystemExit(
            f"{path}: неизвестный движок «{framework}», "
            f"ожидается один из: {', '.join(FRAMEWORKS)}"
        )

    # Настройки движка лежат во вложенной таблице с его же именем:
    # [components.pelican], [components.django].
    backend = _section(components, framework)

    tokens_dir = _path(root, tokens.get("dir")) or root / "tokens" / GENERATED_SUBDIR
    # Сгенерированные компоненты живут отдельно от написанных руками: стадия
    # очистки удаляет каталог целиком, а ручное должно остаться. Каталог из
    # настроек — это место для сгенерированного, подкаталог добавлять не нужно:
    # наоборот, он может быть уже указан явно.
    components_dir = (
        _path(root, components.get("dir"))
        or root / "src" / EXPORT_SUBDIR
    )

    # Каталог картинок — сгенерированное целиком, поэтому стадия очистки его
    # стирает. Умолчание держим рядом со статикой Pelican, чтобы настройка
    # работала и без секции [assets].
    images_dir = _path(root, assets.get("dir")) or (
        root / "dev" / "content" / "assets" / ASSETS_SUBDIR
    )

    return Settings(
        path=path,
        root=root,
        source_file=_path(root, source.get("file")) or root / "figma" / "figma.fig",
        dump_path=_path(root, source.get("dump")) or root / "figma" / "build" / "variables.json",
        tokens_dir=tokens_dir,
        components_dir=components_dir,
        framework=framework,
        template_dir=_generated_subdir(_path(root, backend.get("templates"))),
        templatetags_dir=_path(root, backend.get("templatetags")),
        images_dir=images_dir,
        images_url=str(assets.get("url") or "assets/export"),
        stages=_stages(path, data),
    )


def _generated_subdir(directory: Path | None) -> Path | None:
    """Добавить подкаталог сгенерированного к каталогу из настроек.

    Шаблоны компонентов стадия очистки удаляет целиком, поэтому они должны
    лежать своей папкой рядом с ручными шаблонами темы.
    """
    if directory is None:
        return None
    return directory / EXPORT_SUBDIR


def scss_path(from_dir: Path, to_dir: Path) -> str:
    """Путь от одного каталога до другого — для строк ``@use``.

    ``@use`` всегда указывает путь относительно файла, где он написан, поэтому
    считаем его, а не пишем жёстко: в чужом проекте каталоги могут лежать иначе.
    """
    try:
        relative = os.path.relpath(to_dir, from_dir)
    except ValueError:
        # Разные диски в Windows: относительного пути между ними не существует.
        return to_dir.as_posix()
    return Path(relative).as_posix() + "/"


def _stages(path: Path, data: dict) -> tuple[str, ...]:
    """Порядок стадий из настроек; незнакомое имя — ошибка, а не молчаливый пропуск."""
    listed = data.get("stages")
    if listed is None:
        return STAGES
    if not isinstance(listed, list) or not all(isinstance(item, str) for item in listed):
        raise SystemExit(
            f"{path}: `stages` должен быть списком строк, например [\"tokens\", \"components\"]"
        )
    unknown = [item for item in listed if item not in AVAILABLE_STAGES]
    if unknown:
        raise SystemExit(
            f"{path}: неизвестные стадии: {', '.join(unknown)}; "
            f"известны: {', '.join(AVAILABLE_STAGES)}"
        )
    return tuple(listed)


def _section(data: dict, name: str) -> dict:
    """Подтаблица TOML; отсутствие секции — это пустой словарь, а не ошибка."""
    found = data.get(name)
    return found if isinstance(found, dict) else {}


def _path(root: Path, value: object) -> Path | None:
    """Путь из настроек -> абсолютный путь от корня проекта."""
    if value is None or value == "":
        return None
    return (root / str(value)).resolve()
