"""Отправка скачанного аудио в Telegram.

Один трек уходит как аудио. Коллекция режется на пачки по несколько треков
(по умолчанию 3–4) с учётом лимита Bot API. Пачка уходит альбомом — треки играются
прямо в чате; если Telegram альбом не принял, эта же пачка уходит ZIP-архивом.
"""

from __future__ import annotations

import asyncio
import logging
import zipfile
from pathlib import Path
from typing import Sequence

from aiogram import Bot
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InputMediaAudio

from bot.config import Settings
from bot.services.downloader import MEDIA_LIMIT_HINT, MediaDownloadError, MediaItem, OversizeError
from bot.utils.format import human_bytes, pluralize_tracks

log = logging.getLogger(__name__)

FORBIDDEN_CHARS = set('<>:"/\\|?*\n\r\t')
# Пауза между сообщениями: несколько архивов подряд не должны ловить flood wait
BATCH_DELAY = 0.8


def safe_filename(name: str, fallback: str = "download") -> str:
    cleaned = "".join("_" if char in FORBIDDEN_CHARS else char for char in name)
    cleaned = cleaned.strip().strip(".")
    return (cleaned or fallback)[:80]


async def deliver(
    bot: Bot,
    chat_id: int,
    items: Sequence[MediaItem],
    *,
    settings: Settings,
    archive_name: str | None = None,
) -> None:
    """Один трек — как аудио, коллекция — пачками в пределах лимита."""
    if not items:
        raise MediaDownloadError("Нечего отправлять")

    if len(items) == 1:
        await _send_audio(bot, chat_id, items[0], settings)
        return

    fits, oversized = _split_by_limit(items, settings.max_upload_bytes)
    if not fits:
        raise OversizeError(oversized[0].size, settings.max_upload_bytes)

    batches = build_batches(fits, settings.max_upload_bytes, settings.playlist_batch_size)
    total = len(fits)
    base = safe_filename(archive_name or "collection")
    sent = 0

    log.info(
        "отправка: треков %s, пачек %s по %s",
        total,
        len(batches),
        settings.playlist_batch_size,
    )

    for number, batch in enumerate(batches, start=1):
        first, last = sent + 1, sent + len(batch)

        # Одиночный трек в пачке отдаём как аудио: так он играет, а не лежит архивом
        if len(batch) == 1:
            await _send_audio(
                bot, chat_id, batch[0], settings, caption=_audio_caption(first, total, batch[0])
            )
        else:
            sent_album = False
            if settings.playlist_delivery == "album":
                sent_album = await _send_album(
                    bot,
                    chat_id,
                    batch,
                    _batch_caption(number, len(batches), first, last, total, batch, "часть"),
                    settings,
                )
            if not sent_album:
                await _send_archive(
                    bot,
                    chat_id,
                    batch,
                    f"{base} {first}-{last}",
                    _batch_caption(number, len(batches), first, last, total, batch, "архив"),
                    settings,
                )

        sent = last
        if number < len(batches):
            await asyncio.sleep(BATCH_DELAY)

    if oversized:
        await bot.send_message(chat_id, _skipped_text(oversized, settings.max_upload_bytes))


def build_batches(
    items: Sequence[MediaItem],
    max_bytes: int,
    batch_size: int,
) -> list[list[MediaItem]]:
    """Режет треки на пачки: не больше batch_size штук и не больше лимита по весу."""
    limit = max(1, batch_size)
    batches: list[list[MediaItem]] = []
    current: list[MediaItem] = []
    weight = 0

    for item in items:
        over_weight = bool(current) and weight + item.size > max_bytes
        over_count = len(current) >= limit
        if current and (over_weight or over_count):
            batches.append(current)
            current, weight = [], 0
        current.append(item)
        weight += item.size

    if current:
        batches.append(current)
    return batches


def _split_by_limit(
    items: Sequence[MediaItem], max_bytes: int
) -> tuple[list[MediaItem], list[MediaItem]]:
    fits: list[MediaItem] = []
    oversized: list[MediaItem] = []
    for item in items:
        (fits if item.size <= max_bytes else oversized).append(item)
    return fits, oversized


async def _send_album(
    bot: Bot,
    chat_id: int,
    batch: Sequence[MediaItem],
    caption: str,
    settings: Settings,
) -> bool:
    """Альбом: несколько треков одним сообщением, каждый играется отдельно.

    False — Telegram не принял альбом, вызывающий код отправит архив.
    """
    media: list[InputMediaAudio] = []
    for index, item in enumerate(batch):
        if item.size > settings.max_upload_bytes:
            return False
        media.append(
            InputMediaAudio(
                media=FSInputFile(item.path, filename=_display_filename(item)),
                # Подпись в альбоме показывается только у первого трека
                caption=caption if index == 0 else None,
                title=item.title[:64],
                performer=(item.performer or "")[:64] or None,
                duration=item.duration,
                thumbnail=FSInputFile(item.thumbnail) if item.thumbnail else None,
            )
        )

    await bot.send_chat_action(chat_id, ChatAction.UPLOAD_VOICE)
    try:
        await bot.send_media_group(chat_id, media=media)
    except TelegramBadRequest as exc:
        log.warning("Альбом из %s треков не прошёл (%s) — отправляю архивом", len(batch), exc)
        return False
    return True


async def _send_archive(
    bot: Bot,
    chat_id: int,
    batch: Sequence[MediaItem],
    base_name: str,
    caption: str,
    settings: Settings,
) -> None:
    total = sum(item.size for item in batch)
    if total > settings.max_upload_bytes:
        # Страховка: Telegram откажет, лучше подстраховаться заранее
        raise OversizeError(total, settings.max_upload_bytes)

    archive = await asyncio.to_thread(_build_archive, batch, safe_filename(base_name))
    await bot.send_chat_action(chat_id, ChatAction.UPLOAD_DOCUMENT)
    try:
        await bot.send_document(
            chat_id,
            FSInputFile(archive, filename=archive.name),
            caption=caption,
        )
    except TelegramBadRequest as exc:
        raise MediaDownloadError(_delivery_error(exc)) from exc


async def _send_audio(
    bot: Bot,
    chat_id: int,
    item: MediaItem,
    settings: Settings,
    caption: str | None = None,
) -> None:
    if item.size > settings.max_upload_bytes:
        raise OversizeError(item.size, settings.max_upload_bytes)

    document = FSInputFile(item.path, filename=_display_filename(item))
    thumbnail = FSInputFile(item.thumbnail) if item.thumbnail else None

    try:
        await bot.send_chat_action(chat_id, ChatAction.UPLOAD_VOICE)
        await bot.send_audio(
            chat_id,
            document,
            caption=caption,
            title=item.title[:64],
            performer=(item.performer or "")[:64] or None,
            duration=item.duration,
            thumbnail=thumbnail,
        )
    except TelegramBadRequest as exc:
        raise MediaDownloadError(_delivery_error(exc)) from exc


def _audio_caption(index: int, total: int, item: MediaItem) -> str:
    return f"трек {index} из {total} · {human_bytes(item.size)}"


def _batch_caption(
    number: int,
    batches: int,
    first: int,
    last: int,
    total: int,
    batch: Sequence[MediaItem],
    label: str = "часть",
) -> str:
    span = f"трек {first}" if first == last else f"треки {first}–{last}"
    size = sum(item.size for item in batch)
    parts = [f"{span} из {total}", human_bytes(size)]
    if batches > 1:
        parts.append(f"{label} {number} из {batches}")
    return " · ".join(parts)


def _skipped_text(items: Sequence[MediaItem], max_bytes: int) -> str:
    names = ", ".join(f"«{item.title[:40]}»" for item in items[:3])
    if len(items) > 3:
        names += f" и ещё {len(items) - 3}"
    return (
        f"Пропустил {pluralize_tracks(len(items))}: {names} — файл больше лимита "
        f"{human_bytes(max_bytes)}.\n"
        f"{MEDIA_LIMIT_HINT}"
    )


def _display_filename(item: MediaItem) -> str:
    return safe_filename(f"{item.title}.{item.extension}", fallback=f"audio.{item.extension}")


def _delivery_error(exc: TelegramBadRequest) -> str:
    text = str(exc).lower()
    if "too big" in text or "file is too large" in text:
        return f"Telegram отказал: файл больше лимита. {MEDIA_LIMIT_HINT}"
    if "wrong file identifier" in text:
        return "Telegram не принял файл, попробуйте ссылку снова."
    return f"Telegram вернул ошибку: {exc}"


def _build_archive(items: Sequence[MediaItem], base_name: str) -> Path:
    """ZIP без сжатия: mp3 всё равно не сжимается, зато быстро."""
    archive = items[0].path.parent / f"{base_name}.zip"
    used: set[str] = set()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as bundle:
        for index, item in enumerate(items, start=1):
            name = _display_filename(item)
            if name in used:
                name = f"{index:02d} - {name}"
            used.add(name)
            bundle.write(item.path, arcname=name)
    return archive
