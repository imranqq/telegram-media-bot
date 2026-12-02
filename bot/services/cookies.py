"""Cookies YouTube: проверка формата, сохранение и срок действия.

Cookies нужны, когда YouTube не доверяет IP сервера и просит подтвердить, что запрос
не автоматический. Файл принимается прямо в чате, поэтому дашборд Render не нужен.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

FILE_NAME = "cookies.txt"
NETSCAPE_HEADER = "# Netscape HTTP Cookie File"
MAX_BYTES = 512 * 1024
MIN_ENTRIES = 3

EXPIRY_COLUMN = 4
COLUMNS_REQUIRED = 6


class CookieError(Exception):
    """Файл не похож на cookies.txt в формате Netscape."""


@dataclass(slots=True)
class CookieInfo:
    path: Path
    entries: int
    expires: datetime | None

    @property
    def expires_text(self) -> str:
        if self.expires is None:
            return "срок не указан"
        return self.expires.strftime("%d.%m.%Y")


def path(download_dir: Path) -> Path:
    """Файл, который yt-dlp читает как cookiefile."""
    return download_dir / FILE_NAME


def inspect(file: Path) -> CookieInfo | None:
    """Разбирает уже сохранённый файл. None — файла нет или он битый."""
    if not file.exists():
        return None
    try:
        rows = _rows(file.read_bytes())
    except CookieError:
        return None
    return CookieInfo(path=file, entries=len(rows), expires=_latest_expiry(rows))


def save(raw: bytes, download_dir: Path) -> CookieInfo:
    """Проверяет присланный файл и кладёт его рядом с загрузками."""
    if not raw.strip():
        raise CookieError("файл пустой")
    if len(raw) > MAX_BYTES:
        raise CookieError(f"файл больше {MAX_BYTES // 1024} КБ")

    rows = _rows(raw)
    download_dir.mkdir(parents=True, exist_ok=True)
    target = path(download_dir)
    target.write_bytes(raw)
    log.info("cookies сохранены: %s записей, %s", len(rows), target)
    return CookieInfo(path=target, entries=len(rows), expires=_latest_expiry(rows))


def has_cookies(download_dir: Path) -> bool:
    return inspect(path(download_dir)) is not None


def _rows(raw: bytes) -> list[list[str]]:
    """Строки cookie-записей в формате Netscape: 7 полей через табуляцию."""
    text = raw.decode("utf-8", "ignore")
    if NETSCAPE_HEADER.lower() not in text[:300].lower():
        raise CookieError(
            "это не cookies.txt в формате Netscape — в расширении выбирайте экспорт cookies.txt, а не JSON"
        )

    rows = [
        line.split("\t")
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    rows = [row for row in rows if len(row) > COLUMNS_REQUIRED]
    if len(rows) < MIN_ENTRIES:
        raise CookieError("в файле почти нет cookies — похоже, экспорт не удался")
    return rows


def _latest_expiry(rows: list[list[str]]) -> datetime | None:
    stamps: list[int] = []
    for row in rows:
        try:
            value = int(row[EXPIRY_COLUMN])
        except (ValueError, IndexError):
            continue
        # 0 — сессионная cookie, она живёт до закрытия браузера
        if value > 0:
            stamps.append(value)
    if not stamps:
        return None
    try:
        return datetime.fromtimestamp(max(stamps))
    except (OverflowError, OSError, ValueError):
        return None
