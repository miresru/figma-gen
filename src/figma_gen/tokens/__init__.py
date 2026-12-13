"""Токены: переменные Figma -> файлы Sass-переменных.

Стадия `extract` выгружает переменные из ``.fig`` в дамп, стадия `tokens`
превращает дамп в по файлу на коллекцию. Правила именования — в
:mod:`figma_gen.tokens.naming`, значения — в :mod:`figma_gen.tokens.values`,
общая сводка токенов для остальных стадий — в :mod:`figma_gen.tokens.index`.
"""

from __future__ import annotations

__all__: list[str] = []
