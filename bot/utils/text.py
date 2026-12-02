"""Тексты сообщений и перевод ошибок yt-dlp на человеческий язык."""

from __future__ import annotations

import html

ERROR_HINTS: tuple[tuple[str, str], ...] = (
    (
        "sign in to confirm you're not a bot",
        "YouTube не пускает сервер бота: просит подтвердить, что запрос не автоматический.\n"
        "Замена на SoundCloud не нашлась. Что помогает: cookies из браузера одной "
        "переменной COOKIES_B64 — строку для неё печатает tools/cookies_b64.py. "
        "Подробнее — в README.",
    ),
    (
        "page needs to be reloaded",
        "YouTube подсунул страницу проверки вместо плеера. Обычно это значит, что cookies "
        "неполные (нет LOGIN_INFO — экспорт без входа в аккаунт) или устарел yt-dlp. "
        "Пришлите свежий cookies.txt после входа в аккаунт.",
    ),
    (
        "failed to extract any player response",
        "YouTube не отдал данные о видео — обычно это блокировка датацентра. "
        "Помогают cookies.txt или смена YT_PLAYER_CLIENT.",
    ),
    (
        "confirm your age",
        "Видео с возрастным ограничением: без cookies.txt его не скачать.",
    ),
    (
        "private video",
        "Это приватное видео, доступ есть только по приглашению автора.",
    ),
    (
        "members-only",
        "Видео доступно только участникам канала.",
    ),
    (
        "this video is unavailable",
        "Видео недоступно: удалено или скрыто автором.",
    ),
    (
        "video unavailable",
        "Видео недоступно: удалено, скрыто или заблокировано в регионе сервера.",
    ),
    (
        "not available in your country",
        "Видео заблокировано в регионе, где работает сервер.",
    ),
    (
        "unsupported url",
        "Ссылка не поддерживается. Нужна ссылка на трек или сет SoundCloud, "
        "видео YouTube или трек Spotify.",
    ),
    (
        "requested format is not available",
        "Источник не отдал аудиодорожку: у YouTube часть форматов закрыта PO-токеном, "
        "а у видео может не быть звука. Бот пробует другие варианты сам — "
        "если не вышло, пришлите ссылку на трек SoundCloud.",
    ),
    (
        "no video formats found",
        "У ссылки нет доступного звука — возможно, это не трек и не видео.",
    ),
    (
        "http error 403",
        "Источник отклонил запрос (403). Обычно помогает обновление yt-dlp или свежие cookies.",
    ),
    (
        "http error 429",
        "Источник ограничил частоту запросов. Подождите пару минут.",
    ),
    (
        "ffmpeg",
        "Ошибка ffmpeg. Проверьте, что ffmpeg установлен и доступен (переменная FFMPEG_LOCATION).",
    ),
    (
        "unable to download webpage",
        "Не удалось открыть страницу. Проверьте ссылку или повторите позже.",
    ),
)


def humanize_error(exc: Exception) -> str:
    raw = str(exc).strip()
    # Тексты, написанные для пользователя, не переводим и не прячем в <code>
    if getattr(exc, "verbatim", False):
        return html.escape(raw)
    lowered = raw.lower()
    for needle, hint in ERROR_HINTS:
        if needle in lowered:
            return hint
    snippet = html.escape(raw)[:280]
    if not snippet:
        return "Не удалось скачать файл. Попробуйте другую ссылку."
    return f"Не удалось скачать.\n<code>{snippet}</code>"


def escape(value: str) -> str:
    return html.escape(value, quote=False)
