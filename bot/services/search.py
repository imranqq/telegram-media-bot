"""Выбор лучшего результата поиска.

Поиск yt-dlp отдаёт первым что попало: на «50 Cent - Candy Shop ft. Olivia» первым
приходит «[Slowed + Reverb]». Поэтому бот берёт несколько результатов и сравнивает
названия с запросом, штрафуя замедленные версии, каверы и ремиксы, которых в запросе
не было, и подтягивая совпадение по длительности, если она известна.
"""

from __future__ import annotations

import re
from typing import Any

SEARCH_LIMIT = 5
MIN_SCORE = 0.55

STOPWORDS = {
    "official",
    "video",
    "audio",
    "lyrics",
    "lyric",
    "hd",
    "hq",
    "4k",
    "mv",
    "music",
    "премьера",
    "клип",
    "prod",
}

# Версии, которые не то, что просили. Чем сильнее искажение, тем выше штраф.
HEAVY_MARKERS: tuple[str, ...] = (
    "slowed",
    "reverb",
    "nightcore",
    "8d audio",
    "bass boost",
    "instrumental",
    "karaoke",
    "chipmunk",
    "cover by",
    # Перекрашенные по частоте перезаливки: 432Hz и компании звучат иначе
    "432hz",
    "432 hz",
    "528hz",
    "963hz",
)
LIGHT_MARKERS: tuple[str, ...] = (
    "remix",
    "mashup",
    "sped up",
    "speed up",
    "edit",
    "tiktok",
    "tribute",
    "live",
    "screwed",
    "chopped",
    "juiced",
    "vaporwave",
)
HEAVY_PENALTY = 0.55
LIGHT_PENALTY = 0.3

TOKEN = re.compile(r"[0-9a-zа-яё]+", re.IGNORECASE)


def _tokens(text: str) -> set[str]:
    return {match.group(0).lower() for match in TOKEN.finditer(text or "")} - STOPWORDS


def score(
    title: str,
    query: str,
    *,
    duration: float | None = None,
    expected_duration: float | None = None,
) -> float:
    """0 — совсем не то, 1 — точное совпадение названия."""
    wanted = _tokens(query)
    found = _tokens(title)
    if not wanted or not found:
        return 0.0

    value = len(wanted & found) / len(wanted)
    lowered_title = (title or "").lower()
    lowered_query = (query or "").lower()
    for marker in HEAVY_MARKERS:
        if marker in lowered_title and marker not in lowered_query:
            value -= HEAVY_PENALTY
    for marker in LIGHT_MARKERS:
        if marker in lowered_title and marker not in lowered_query:
            value -= LIGHT_PENALTY

    if duration and expected_duration:
        drift = abs(float(duration) - float(expected_duration)) / float(expected_duration)
        if drift < 0.03:
            value += 0.15
        elif drift < 0.12:
            value += 0.05
        elif drift > 0.35:
            value -= 0.2
    return value


def pick(
    entries: Any,
    query: str,
    *,
    expected_duration: float | None = None,
) -> dict[str, Any] | None:
    """Лучший результат поиска или None, если ничего не похоже на запрос."""
    best: dict[str, Any] | None = None
    best_score = 0.0

    for entry in entries or []:
        if not isinstance(entry, dict) or not entry.get("webpage_url"):
            continue
        value = score(
            str(entry.get("title") or ""),
            query,
            duration=entry.get("duration"),
            expected_duration=expected_duration,
        )
        if value > best_score:
            best, best_score = entry, value

    return best if best_score >= MIN_SCORE else None
