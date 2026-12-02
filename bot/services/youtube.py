"""Метаданные ролика YouTube без API-ключа и распознавание блокировки сервера.

OEmbed — публичный эндпоинт, который отдаёт название и автора без авторизации и,
в отличие от плеера, не требует подтверждения «я не робот». Название нужно, когда
YouTube отказался отдавать аудио: по нему бот ищет тот же трек на SoundCloud.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import aiohttp

log = logging.getLogger(__name__)

OEMBED_ENDPOINT = "https://www.youtube.com/oembed"
TIMEOUT = aiohttp.ClientTimeout(total=15)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}

# Признаки того, что YouTube не пускает сервер, а не того, что видео битое
BLOCK_HINTS: tuple[str, ...] = (
    "sign in to confirm",
    "not a bot",
    "confirm your age",
    "cookies for the authentication",
    "failed to extract any player response",
    "http error 403",
    # Страница проверки вместо плеера: cookies не подошли или клиент не тот
    "page needs to be reloaded",
    "needs to be reloaded",
    "please reload",
    "consent",
    "unusual traffic",
    "requires authentication",
    # С авторизованным аккаунтом часть форматов закрыта PO-токеном
    "requested format is not available",
    "no video formats found",
)

# Ошибки, при которых замена источника бессмысленна: проблема в самом видео
TERMINAL_HINTS: tuple[str, ...] = (
    "private video",
    "members-only",
    "this video is unavailable",
    "video unavailable",
    "not available in your country",
    "unsupported url",
    "ffmpeg",
    "лимит бота",
    "плейлист пуст",
    "видео недоступно",
)

# Мусор из названий роликов, который мешает поиску на SoundCloud
NOISE_WORDS = (
    "official",
    "video",
    "audio",
    "lyric",
    "visualizer",
    "visualiser",
    "clip",
    "mv",
    "m/v",
    "hd",
    "hq",
    "4k",
    "8k",
    "remaster",
    "remastered",
    "премьера",
    "клип",
    "плейлист",
)
BRACKETS = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")
DASH_TAIL = re.compile(
    r"\s*[-–—]\s*(" + "|".join(re.escape(word) for word in NOISE_WORDS) + r")[\s\w]*$",
    re.I,
)
SPACES = re.compile(r"\s{2,}")
MAX_QUERY = 120


@dataclass(slots=True)
class VideoMeta:
    title: str
    author: str | None = None

    @property
    def search_query(self) -> str:
        """Запрос для поиска замены: «Автор - Название» без служебных приписок."""
        text = clean_title(self.title)
        if not text:
            return ""
        author = (self.author or "").strip()
        if author and author.lower() not in text.lower():
            text = f"{author} - {text}"
        return text[:MAX_QUERY]


def is_blocked(message: str) -> bool:
    """Отличает блокировку IP от «видео удалено» и прочих обычных ошибок."""
    lowered = (message or "").lower()
    return any(hint in lowered for hint in BLOCK_HINTS)


def is_terminal(message: str) -> bool:
    """True — замена на другой источник не поможет, проблема в самом видео."""
    lowered = (message or "").lower()
    return any(hint in lowered for hint in TERMINAL_HINTS)


def clean_title(raw: str) -> str:
    """Убирает «(Official Video)», «[HD]» и прочие хвосты, мешающие поиску."""
    text = BRACKETS.sub(
        lambda match: "" if _is_noise(match.group(1)) else match.group(0), raw or ""
    )
    text = DASH_TAIL.sub("", text)
    text = SPACES.sub(" ", text).strip(" -–—|")
    return text.strip()


def _is_noise(inner: str) -> bool:
    lowered = inner.lower()
    return any(word in lowered for word in NOISE_WORDS)


async def fetch_meta(session: aiohttp.ClientSession, url: str) -> VideoMeta | None:
    """Название и автор ролика через oEmbed. None — если YouTube не ответил."""
    params = {"url": url, "format": "json"}
    try:
        async with session.get(
            OEMBED_ENDPOINT, params=params, headers=HEADERS, timeout=TIMEOUT
        ) as response:
            if response.status != 200:
                log.debug("YouTube oEmbed HTTP %s", response.status)
                return None
            data = await response.json(content_type=None)
    except Exception as exc:  # noqa: BLE001 - замена источнику не обязательна
        log.debug("YouTube oEmbed failed: %s", exc)
        return None

    title = (data or {}).get("title")
    if not title:
        return None
    return VideoMeta(title=str(title), author=(data or {}).get("author_name"))
