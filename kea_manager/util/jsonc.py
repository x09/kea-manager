"""Парсер JSON с поддержкой комментариев в стиле Kea.

Kea допускает в конфигурационных файлах комментарии трёх видов:
    // однострочный
    #  однострочный
    /* многострочный */

Стандартный модуль ``json`` такие комментарии не понимает, поэтому здесь
реализована предварительная очистка текста от комментариев с аккуратным
пропуском строковых литералов (чтобы не «съесть» // или # внутри строки).

Функция также умеет отбрасывать висящие запятые (trailing commas), которые
иногда встречаются в конфигурациях, отредактированных вручную.

Загрузка выполняется с ``object_pairs_hook`` в обычный ``dict`` — начиная с
Python 3.7 порядок ключей сохраняется, что важно для round-trip записи.
"""

from __future__ import annotations

import json
from typing import Any


def strip_comments(text: str) -> str:
    """Удалить комментарии //, # и /* */ из JSON-текста.

    Строковые литералы сохраняются как есть, включая экранированные кавычки.
    """
    out = []
    i = 0
    n = len(text)
    in_string = False
    escaped = False

    while i < n:
        ch = text[i]

        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        # вне строки
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        # /* ... */
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                # незакрытый комментарий — обрываем остаток
                i = n
            else:
                i = end + 2
            out.append(" ")
            continue

        # // ... до конца строки
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            end = text.find("\n", i + 2)
            if end == -1:
                i = n
            else:
                i = end  # сам '\n' сохранится на следующей итерации
            continue

        # # ... до конца строки
        if ch == "#":
            end = text.find("\n", i + 1)
            if end == -1:
                i = n
            else:
                i = end
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _strip_trailing_commas(text: str) -> str:
    """Убрать висящие запятые перед } или ] (учитывая строки)."""
    out = []
    i = 0
    n = len(text)
    in_string = False
    escaped = False

    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        if ch == ",":
            # заглянуть вперёд, пропуская пробелы
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                # висящая запятая — пропускаем
                i += 1
                continue

        out.append(ch)
        i += 1

    return "".join(out)


def loads(text: str) -> Any:
    """Разобрать JSON-текст с комментариями и висящими запятыми."""
    cleaned = strip_comments(text)
    cleaned = _strip_trailing_commas(cleaned)
    return json.loads(cleaned)


def load(path: str, encoding: str = "utf-8") -> Any:
    """Прочитать и разобрать файл конфигурации."""
    with open(path, "r", encoding=encoding) as fh:
        return loads(fh.read())


def dumps(obj: Any, indent: int = 4) -> str:
    """Сериализовать объект в JSON-текст (без комментариев)."""
    return json.dumps(obj, indent=indent, ensure_ascii=False)


def dump(obj: Any, path: str, indent: int = 4, encoding: str = "utf-8") -> None:
    """Записать объект в файл конфигурации в формате JSON."""
    dump_many([(obj, path)], indent=indent, encoding=encoding)


def dump_many(items, indent=4, encoding="utf-8"):
    """Stage all files, then replace; roll back completed replacements on error.

    This is not a crash-atomic transaction across files. Backups survive a
    failed rollback so recovery remains possible.
    """
    import os
    import stat
    import tempfile
    staged, backups, committed = {}, {}, []
    keep = set()
    def stage(path, data, metadata):
        fd, tmp = tempfile.mkstemp(prefix=".kea-manager-", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "wb") as stream:
                if metadata:
                    current = os.fstat(stream.fileno())
                    if (current.st_uid, current.st_gid) != (metadata.st_uid, metadata.st_gid):
                        os.fchown(stream.fileno(), metadata.st_uid, metadata.st_gid)
                    os.fchmod(stream.fileno(), stat.S_IMODE(metadata.st_mode))
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            return tmp
        except BaseException:
            os.unlink(tmp)
            raise
    try:
        for obj, filename in items:
            path = os.path.realpath(filename)
            if path in staged:
                raise ValueError("Duplicate configuration destination: " + path)
            data = (dumps(obj, indent=indent) + "\n").encode(encoding)
            metadata = None
            if os.path.exists(path):
                metadata = os.stat(path)
                if not stat.S_ISREG(metadata.st_mode):
                    raise OSError("Not a regular configuration file: " + path)
                with open(path, "rb") as stream:
                    backups[path] = stage(path, stream.read(), metadata)
            else:
                backups[path] = None
            staged[path] = stage(path, data, metadata)
        for path, tmp in staged.items():
            os.replace(tmp, path)
            committed.append(path)
    except BaseException as original:
        failures = []
        for path in reversed(committed):
            backup = backups[path]
            try:
                if backup is None:
                    os.unlink(path)
                else:
                    os.replace(backup, path)
            except OSError:
                if backup:
                    keep.add(backup)
                failures.append(path + ("; backup: " + backup if backup else ""))
        if failures:
            raise OSError("Save failed; rollback incomplete: " + "; ".join(failures)) from original
        raise
    finally:
        for tmp in list(staged.values()) + list(backups.values()):
            if tmp and tmp not in keep and os.path.exists(tmp):
                os.unlink(tmp)
