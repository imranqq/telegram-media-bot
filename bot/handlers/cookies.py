"""Приём cookies.txt прямо в чате: лечит YouTube без настроек на Render."""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.config import Settings
from bot.services import cookies
from bot.utils.telegram import NO_PREVIEW

log = logging.getLogger(__name__)

router = Router(name="cookies")

MAX_KB = cookies.MAX_BYTES // 1024

HOW_TO_TEXT = (
    "<b>Cookies для YouTube</b>\n\n"
    "YouTube не пускает сервер бота и просит подтвердить, что запрос не автоматический. "
    "Лечится cookies из браузера.\n\n"
    "1. Поставьте в Chrome расширение <i>Get cookies.txt LOCALLY</i>.\n"
    "2. Откройте youtube.com — желательно залогиненным — и нажмите Export, "
    "получится <code>cookies.txt</code>.\n"
    "3. Пришлите этот файл сюда как документ.\n\n"
    f"Файл до {MAX_KB} КБ, формат Netscape. Применяется сразу: ни перезапуска, "
    "ни переменных на Render не нужно.\n\n"
    "<i>Помогает не всегда:</i> у бесплатного Render адрес датацентра, и YouTube режет "
    "такие запросы даже с cookies. Тогда бот присылает тот же трек с SoundCloud."
)

NO_ACCESS_TEXT = "Смена cookies доступна только владельцу бота."


def _allowed(settings: Settings, user_id: int) -> bool:
    return settings.owner_id is None or settings.owner_id == user_id


@router.message(Command("cookies"))
async def cmd_cookies(message: Message, settings: Settings) -> None:
    info = cookies.inspect(cookies.path(settings.download_dir))
    if info is None:
        await message.answer(HOW_TO_TEXT, link_preview_options=NO_PREVIEW)
        return

    lines = [f"Cookies на месте: {info.entries} записей, действуют до {info.expires_text}."]
    if info.logged_in:
        lines.append("Экспорт из аккаунта Google — YouTube-ссылки качаются напрямую.")
    else:
        lines.append(f"Но {info.weak_reason}.")
        lines.append("Войдите в аккаунт на youtube.com и пришлите свежий cookies.txt.")
    lines.append("Пока YouTube не пускает, бот подменяет источник на SoundCloud.")
    await message.answer("\n\n".join(lines), link_preview_options=NO_PREVIEW)


@router.message(F.document)
async def on_document(message: Message, bot: Bot, settings: Settings) -> None:
    document = message.document
    user = message.from_user
    if document is None or user is None:
        return

    name = (document.file_name or "").lower()
    if not name.endswith(".txt"):
        # Остальные файлы бот не принимает — молча пропускаем
        if name.endswith((".json", ".cookies")):
            await message.answer(HOW_TO_TEXT, link_preview_options=NO_PREVIEW)
        return

    if not _allowed(settings, user.id):
        await message.answer(NO_ACCESS_TEXT)
        return

    if document.file_size and document.file_size > cookies.MAX_BYTES:
        await message.answer(
            f"Файл больше {MAX_KB} КБ — для cookies это слишком много. "
            "Экспортируйте только youtube.com."
        )
        return

    payload = await bot.download(document)
    raw = payload.read() if payload is not None else b""
    try:
        info = cookies.save(raw, settings.download_dir)
    except cookies.CookieError as exc:
        log.warning("cookies отклонены от user=%s: %s", user.id, exc)
        await message.answer(
            f"Не принял файл: {exc}.\n\n{HOW_TO_TEXT}", link_preview_options=NO_PREVIEW
        )
        return

    log.info(
        "cookies приняты от user=%s: %s записей, вход: %s, до %s",
        user.id,
        info.entries,
        "да" if info.logged_in else "нет",
        info.expires_text,
    )

    lines = [f"Cookies приняты: {info.entries} записей, действуют до {info.expires_text}."]
    if info.weak_reason:
        lines.append(f"Но {info.weak_reason}.")
        lines.append(
            "Войдите в аккаунт на youtube.com, обновите страницу и экспортируйте файл заново — "
            "тогда в нём появится LOGIN_INFO."
        )
    else:
        lines.append("Присылайте ссылку YouTube — качаю напрямую, без замены на SoundCloud.")
    await message.answer("\n\n".join(lines))
