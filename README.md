# figma-gen

Генератор дизайн-системы из **локального** файла Figma. Сеть не нужна: `.fig`
разбирается прямо из файла — распаковывается ZIP-контейнер, читается бинарная
Kiwi-схема, и дальше по декодированному дереву строятся артефакты.

## Статус v1

| Модуль | Результат | Статус |
| --- | --- | --- |
| `clean` | Очистка каталогов сгенерированных файлов | Завершён |
| `extract` | Чтение локального `.fig` и выгрузка переменных в JSON | Завершён |
| `tokens` | SCSS-переменные и сводный индекс в `tokens/figma/` | Завершён |
| `styles` | Выгрузка текстовых стилей в `tokens/_figma/_fonts.txt` | Завершён |
| `components` | SCSS и шаблоны компонентов | Завершён |
| `frames` | SCSS и HTML-заготовки фреймов | Завершён |

Конвейер v1 проверен на экспорте и сборке страницы Accounts в Pelican.

## Установка

```bash
pip install -e figma-gen
```

Ставится консольная команда `figma-gen`. Без установки работает запуск
модулем: `python -m figma_gen`.

Современные `.fig` сжаты Zstandard: на Python младше 3.14 пакет тянет
`zstandard` сам. Если ставить с `--no-deps`, его придётся поставить вручную —
иначе генератор скажет об этом прямо при чтении файла.

## Настройка

Всё, что генератору нужно знать, лежит в `figma-gen.toml` в корне проекта.
Файл ищется вверх от текущего каталога; путь можно задать переменной окружения
`FIGMA_GEN_CONFIG` или ключом `--config`.

```toml
stages = ["extract", "tokens", "components"]

[source]
file = "figma/figma.fig"
dump = "figma/build/variables.json"

[tokens]
dir = "tokens"

[components]
dir = "src/components"
framework = "pelican"            # pelican | django | none

[components.pelican]
templates = "dev/themes/atlen-docs/templates/components"

[components.django]
templates = "app/templates/components"
templatetags = "app/templatetags"

[collections]
TEST = "_test.scss"
"[THEME]" = "_theme.scss"
```

## Запуск

```bash
figma-gen                       # весь конвейер по порядку из настроек
figma-gen tokens                # только токены
figma-gen components --keep-dump
```

Опции: `--config PATH`, `--fig PATH`, `--dump PATH`, `--out-dir PATH`,
`--keep-dump`. Без установки пакет запускается модулем — из каталога проекта:

```powershell
$env:PYTHONPATH = "figma-gen\src"
python -m figma_gen components
```

## Компоненты и разметка

Стадия `components` печатает **один CSS на все движки** и **отдельную разметку
на каждый движок** — так вёрстка не тащит за собой чужой синтаксис.

CSS: один файл на компонент плюс сводка.

```
src/components/_button.scss     # блоки компонента
src/components/_index.scss      # @use всех компонентов
```

Разметку печатает движок из настройки `framework`:

| Движок | Что печатается |
| --- | --- |
| `pelican` | макрос Jinja2 в каталог `templates` |
| `django` | шаблон-включение в каталог `templates` и тег в `templatetags/figma_gen.py` |
| `none` | только CSS |

```jinja
{# Pelican: подключаем макрос и вызываем #}
{% from "components/button.html" import button %}
{{ button("Отправить") }}
```

```django
{# Django: тег подключается как обычная библиотека тегов #}
{% load figma_gen %}
{% button "Отправить" class_="button--large" %}
```

Что становится аргументом шаблона, а что печатается жёстко:

* **текст** — аргумент `label`, значение по умолчанию берётся из Figma
  (`textData.characters`): страница переопределяет текст, когда нужно;
* **иконка** — аргумент `icon`; значения по умолчанию нет, и если его не
  передали, обёртка не печатается вовсе;
* **лишние классы корня** — аргумент `class` (`class_` в Django: `class` —
  ключевое слово Python);
* всё остальное — классы и структура тегов — жёсткое: оно обязано совпадать с
  CSS, который собрала та же стадия.

Повторяющиеся тексты и иконки нумеруются: `label`, `label2`, `icon`, `icon2`.

Инстансы компонентов генератор не разбирает: это этап вёрстки. Переопределения
инстанса (другой цвет, другая иконка) — работа страницы, а не компонента, и
делается модификаторами через аргумент `class`.

## Что генератор не трогает

`main.scss` правится руками. Генератор только печатает сводные файлы
`_index.scss` — по одному на каждый свой каталог; в `main.scss` их достаточно
подключить один раз:

```scss
@use '../tokens';        // tokens/_index.scss
@use 'components';       // src/components/_index.scss
```

Порядок важен: `reset` идёт первым, генераторные файлы — ниже, чтобы
переопределения работали.
