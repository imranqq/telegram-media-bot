"""Конфигурация бота из переменных окружения."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_UPLOAD_MB = 50
CLOUD_API_BASE = "https://api.telegram.org"
WEBHOOK_PATH = "/webhook"


def _get(name: str) -> str | None:
    raw = os.getenv(name)
    if raw is None:
        return None
    raw = raw.strip()
    return raw or None


def _int(name: str, default: int) -> int:
    raw = _get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _path(name: str) -> Path | None:
    raw = _get(name)
    return Path(raw).expanduser() if raw else None


def _flag(name: str, default: bool) -> bool:
    raw = _get(name)
    if raw is None:
        return default
    return raw.lower() not in {"0", "false", "no", "off"}


def _webhook_secret(token: str) -> str:
    """Стабильный секрет для заголовка X-Telegram-Bot-Api-Secret-Token.

    Telegram присылает его с каждым апдейтом, бот сверяет — так на /webhook не может
    постучаться кто угодно. Из токена, чтобы не заводить ещё одну переменную.
    """
    return hashlib.sha256(token.encode()).hexdigest()[:32]


def load_dotenv_file() -> None:
    """Подхватываем .env при локальном запуске. На Render переменные приходят из окружения."""
    try:
        from dotenv import load_dotenv
    except ImportError:  # библиотека опциональна
        return
    load_dotenv()


@dataclass(frozen=True, slots=True)
class Settings:
    """Все настройки приложения в одном неизменяемом объекте."""

    bot_token: str
    api_base: str
    max_upload_bytes: int
    download_dir: Path
    ffmpeg_location: str | None
    cookies_file: Path | None
    cookies_b64: str | None
    owner_id: int | None
    max_concurrent_downloads: int
    max_playlist_items: int
    playlist_batch_size: int
    playlist_delivery: str
    max_audio_duration: int
    job_timeout: int
    default_audio_format: str
    yt_player_client: str | None
    spotify_sources: tuple[str, ...]
    youtube_fallback: bool
    port: int
    log_level: str
    webhook_base: str | None
    webhook_secret: str
    keepalive_interval: int

    @property
    def uses_local_api(self) -> bool:
        return self.api_base.rstrip("/") != CLOUD_API_BASE

    @property
    def uses_webhook(self) -> bool:
        return bool(self.webhook_base)

    @property
    def webhook_url(self) -> str | None:
        return f"{self.webhook_base}{WEBHOOK_PATH}" if self.webhook_base else None

    @property
    def max_upload_mb(self) -> int:
        return self.max_upload_bytes // (1024 * 1024)

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv_file()
        token = _get("BOT_TOKEN")
        if not token:
            raise RuntimeError(
                "Не задан BOT_TOKEN. Скопируйте .env.example в .env и вставьте токен из @BotFather."
            )

        audio_format = (_get("DEFAULT_AUDIO_FORMAT") or "mp3").lower()
        if audio_format not in {"mp3", "orig"}:
            audio_format = "mp3"

        # Как отдавать коллекции: альбомом играющихся треков или ZIP-архивом
        delivery = (_get("PLAYLIST_DELIVERY") or "album").lower()
        if delivery not in {"album", "zip"}:
            delivery = "album"

        # Где искать трек Spotify. SoundCloud блокирует реже, поэтому он первый.
        raw_sources = (_get("SPOTIFY_SOURCES") or "soundcloud,youtube").lower()
        spotify_sources = tuple(
            item.strip() for item in raw_sources.split(",") if item.strip() in {"soundcloud", "youtube"}
        ) or ("youtube",)

        return cls(
            bot_token=token,
            api_base=(_get("TELEGRAM_API_BASE") or CLOUD_API_BASE).rstrip("/"),
            max_upload_bytes=max(1, _int("MAX_UPLOAD_MB", DEFAULT_MAX_UPLOAD_MB)) * 1024 * 1024,
            download_dir=_path("DOWNLOAD_DIR") or Path("/tmp/telegram_media_bot"),
            ffmpeg_location=_get("FFMPEG_LOCATION"),
            cookies_file=_path("COOKIES_FILE"),
            cookies_b64=_get("COOKIES_B64"),
            # 0 или пусто — cookies в чат может прислать любой пользователь бота
            owner_id=_int("OWNER_ID", 0) or None,
            max_concurrent_downloads=max(1, _int("MAX_CONCURRENT_DOWNLOADS", 2)),
            max_playlist_items=max(1, _int("MAX_PLAYLIST_ITEMS", 25)),
            # Сколько треков идёт в одном сообщении: 1 — по одному, 4 — по 3-4 трека
            playlist_batch_size=max(1, min(10, _int("PLAYLIST_BATCH_SIZE", 4))),
            playlist_delivery=delivery,
            max_audio_duration=max(60, _int("MAX_AUDIO_DURATION_MIN", 60) * 60),
            job_timeout=max(120, _int("JOB_TIMEOUT_MIN", 30) * 60),
            default_audio_format=audio_format,
            yt_player_client=_get("YT_PLAYER_CLIENT"),
            spotify_sources=spotify_sources,
            # YouTube с датацентровых IP просит подтвердить, что запрос не автоматический:
            # тогда ищем тот же трек на SoundCloud по названию ролика
            youtube_fallback=_flag("YT_FALLBACK_SOUNDCLOUD", True),
            port=_int("PORT", 8080),
            log_level=(_get("LOG_LEVEL") or "INFO").upper(),
            # Render сам подставляет RENDER_EXTERNAL_URL — webhook включается без настройки
            webhook_base=(_get("WEBHOOK_URL") or _get("RENDER_EXTERNAL_URL") or "").rstrip("/")
            or None,
            webhook_secret=_webhook_secret(token),
            # 0 отключает самопинг
            keepalive_interval=max(0, _int("KEEPALIVE_MIN", 10)) * 60,
        )
