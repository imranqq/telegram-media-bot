"""Команды /start, /help, /format."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import Message

from bot.config import Settings
from bot.keyboards.inline import format_keyboard
from bot.services.formats import AUDIO_LABELS
from bot.services.preferences import Preferences
from bot.utils.telegram import NO_PREVIEW

router = Router(name="commands")

START_TEXT = (
    "<b>Присылаю музыку по ссылке</b>\n\n"
    "SoundCloud — трек или целый сет, MP3 или оригинал\n"
    "YouTube — вытащу звук и отдам MP3\n"
    "Spotify — найду этот трек на YouTube и пришлю MP3\n\n"
    "Кидайте ссылку одним сообщением. Формат звука — кнопкой ниже."
)


def build_help(settings: Settings) -> str:
    lines = [
        "<b>Как пользоваться</b>",
        "1. Скопируйте ссылку на трек, сет или видео.",
        "2. Отправьте её боту.",
        "3. Дождитесь файла — прогресс виден в сообщении.",
        "",
        "<b>Команды</b>",
        "/format mp3 — перекодировать звук в MP3 320 kbps",
        "/format orig — отдать исходный файл без перекодирования",
        "/cookies — cookies для YouTube: статус и как прислать",
        "/id — ваш Telegram id",
        "/help — эта справка",
        "",
        "<b>Spotify</b>",
        "Сам Spotify не отдаёт аудиофайлы, поэтому бот берёт название и исполнителя",
        "и ищет трек на SoundCloud, затем на YouTube. Понимаю только ссылки вида /track/… —",
        "альбомы и плейлисты пока не разворачиваю.",
        "",
        "<b>YouTube и блокировка сервера</b>",
        "Если YouTube просит подтвердить, что запрос не автоматический, бот ищет тот же",
        "трек на SoundCloud. Чтобы качать с YouTube напрямую, пришлите файл cookies.txt —",
        "подробности в /cookies.",
        "",
        "<b>Ограничения</b>",
        f"Размер файла: {settings.max_upload_mb} МБ",
        f"Плейлист: до {settings.max_playlist_items} треков, пачками по "
        f"{settings.playlist_batch_size} в одном сообщении",
        f"Длительность: до {settings.max_audio_duration // 60} мин",
        f"Одновременных загрузок: {settings.max_concurrent_downloads}",
    ]
    return "\n".join(lines)


@router.message(CommandStart())
async def cmd_start(message: Message, prefs: Preferences) -> None:
    await message.answer(
        START_TEXT,
        reply_markup=format_keyboard(prefs.audio_format(message.from_user.id)),
        link_preview_options=NO_PREVIEW,
    )


@router.message(Command("help"))
async def cmd_help(message: Message, settings: Settings) -> None:
    await message.answer(build_help(settings), link_preview_options=NO_PREVIEW)


@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    user = message.from_user
    if user is None:
        return
    await message.answer(
        f"Ваш Telegram id: <code>{user.id}</code>\n\n"
        "Он нужен для OWNER_ID — тогда cookies сможет присылать только владелец."
    )


@router.message(Command("format"))
async def cmd_format(
    message: Message,
    command: CommandObject,
    prefs: Preferences,
) -> None:
    user_id = message.from_user.id
    argument = (command.args or "").strip().lower()

    if argument not in AUDIO_LABELS:
        current = prefs.audio_format(user_id)
        await message.answer(
            f"Формат звука: <b>{AUDIO_LABELS[current]}</b>\n\n"
            "/format mp3 — MP3 320 kbps\n"
            "/format orig — оригинальный файл",
            reply_markup=format_keyboard(current),
            link_preview_options=NO_PREVIEW,
        )
        return

    prefs.set_audio_format(user_id, argument)
    await message.answer(
        f"Готово. Буду присылать звук как <b>{AUDIO_LABELS[argument]}</b>.",
        reply_markup=format_keyboard(argument),
        link_preview_options=NO_PREVIEW,
    )
