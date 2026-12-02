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
NAME_COLUMN = 5
COLUMNS_REQUIRED = 6

# Без этих cookies YouTube считает запрос анонимным и снова просит подтверждение
SESSION_COOKIES = {"SID", "SAPISID", "__Secure-1PSID", "__Secure-3PSID", "SSID", "HSID"}
# Появляется только после входа в аккаунт Google
LOGIN_COOKIE = "LOGIN_INFO"


class CookieError(Exception):
    """Файл не похож на cookies.txt в формате Netscape."""


@dataclass(slots=True)
class CookieInfo:
    path: Path
    entries: int
    expires: datetime | None
    logged_in: bool = False
    has_session: bool = False

    @property
    def expires_text(self) -> str:
        if self.expires is None:
            return "срок не указан"
        return self.expires.strftime("%d.%m.%Y")

    @property
    def weak_reason(self) -> str | None:
        """Почему таких cookies может не хватить — для ответа в чат."""
        if self.logged_in:
            return None
        if self.has_session:
            return (
                "в файле нет LOGIN_INFO: экспорт сделан до входа в аккаунт Google. "
                "YouTube с такими cookies всё ещё может просить подтверждение"
            )
        return (
            "в файле нет ни сессионных cookies, ни LOGIN_INFO — похоже, экспорт "
            "сделан из приватного окна или без входа в аккаунт"
        )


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
    return _info(file, rows)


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
    info = _info(target, rows)
    log.info(
        "cookies сохранены: %s записей, вход в аккаунт: %s, %s",
        info.entries,
        "да" if info.logged_in else "нет",
        target,
    )
    return info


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


def _info(file: Path, rows: list[list[str]]) -> CookieInfo:
    names = {row[NAME_COLUMN] for row in rows if len(row) > NAME_COLUMN}
    return CookieInfo(
        path=file,
        entries=len(rows),
        expires=_latest_expiry(rows),
        logged_in=LOGIN_COOKIE in names,
        has_session=bool(names & SESSION_COOKIES),
    )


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
