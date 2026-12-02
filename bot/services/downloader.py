"""Обёртка над yt-dlp: анализ ссылки и загрузка аудио.

Поддерживаются SoundCloud (трек или сет), YouTube (звук из видео) и Spotify
(метаданные трека подставляются в поиск по YouTube, потому что сам Spotify
не отдаёт аудиофайлы).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError as YtDlpError

from bot.config import Settings
from bot.services import cookies, search, spotify, youtube
from bot.services.formats import audio_format_selector, audio_postprocessor
from bot.utils.links import Platform

log = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {
    ".mp3",
    ".m4a",
    ".aac",
    ".opus",
    ".ogg",
    ".flac",
    ".wav",
}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".webp", ".png"}
MAX_THUMBNAIL_BYTES = 190_000
MEDIA_LIMIT_HINT = "Пришлите трек покороче или переключите формат звука на «Оригинал»."
YOUTUBE_FALLBACK_NOTICE = (
    "YouTube не отдал звук с сервера бота — не прошла проверка на автоматические запросы.\n"
    "Прислал тот же трек с SoundCloud."
)
YOUTUBE_UNAVAILABLE_TEXT = (
    "YouTube не отдал звук: сервер бота в датацентре, а YouTube требует подтверждения, "
    "что запрос не автоматический.\n\n"
    "На SoundCloud этот трек тоже не нашёлся. Пришлите ссылку SoundCloud или Spotify — "
    "или ролик с другим названием, тогда замена сработает."
)

# Базы поисковых запросов yt-dlp: к ним добавляется число результатов
SEARCH_BASE = {"soundcloud": "scsearch", "youtube": "ytsearch"}

# Запасные клиенты YouTube: у них разные проверки, один из них часто проходит
YT_RETRY_CLIENTS: tuple[str, ...] = ("tv", "web_safari", "ios")

# Сколько секунд помнить удачный вариант запроса к YouTube
STRATEGY_TTL = 600

YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")


def _is_youtube_target(target: str) -> bool:
    lowered = target.lower()
    return any(host in lowered for host in YOUTUBE_HOSTS)


class MediaDownloadError(Exception):
    """Ошибка, текст которой можно показать пользователю."""


class UserFacingError(MediaDownloadError):
    """Текст написан для человека и показывается как есть, без перевода ошибок yt-dlp."""

    verbatim = True


class OversizeError(MediaDownloadError):
    """Файл больше лимита Telegram."""

    def __init__(self, size: int, limit: int) -> None:
        super().__init__(f"файл {size} байт больше лимита {limit} байт")
        self.size = size
        self.limit = limit


@dataclass(slots=True)
class DownloadRequest:
    url: str
    platform: Platform
    audio_format: str = "mp3"
    spotify_id: str | None = None


@dataclass(slots=True)
class MediaItem:
    path: Path
    title: str
    size: int
    duration: int | None = None
    performer: str | None = None
    thumbnail: Path | None = None

    @property
    def extension(self) -> str:
        return self.path.suffix.lower().lstrip(".")


@dataclass(slots=True)
class DownloadResult:
    items: list[MediaItem]
    workdir: Path
    title: str
    notice: str | None = None

    def cleanup(self) -> None:
        shutil.rmtree(self.workdir, ignore_errors=True)


class MediaDownloader:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        # Последний удачный вариант запроса к YouTube: не перебирать заново каждый раз
        self._last_strategy: tuple[str | None, bool] | None = None
        self._last_strategy_at = 0.0

    # ------------------------------------------------------------------ probe

    async def probe(
        self,
        url: str,
        *,
        flat: bool = True,
        client: str | None = None,
        with_cookies: bool = True,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._probe_sync, url, flat, client, with_cookies)

    def _probe_sync(
        self,
        url: str,
        flat: bool,
        client: str | None = None,
        with_cookies: bool = True,
    ) -> dict[str, Any]:
        opts = self._base_opts(client, with_cookies)
        opts["skip_download"] = True
        if flat:
            opts["extract_flat"] = "in_playlist"
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except YtDlpError as exc:
            raise MediaDownloadError(str(exc)) from exc
        if not isinstance(info, dict):
            raise MediaDownloadError("Не удалось прочитать информацию по ссылке")
        return info

    # -------------------------------------------------------------------- run

    async def run(
        self,
        request: DownloadRequest,
        tracker: Any | None = None,
    ) -> DownloadResult:
        self._settings.download_dir.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="job_", dir=self._settings.download_dir))
        try:
            async with aiohttp.ClientSession() as session:
                targets, meta = await self._targets(session, request)
                result, last_error, tried = await self._first_target(
                    session, request, workdir, targets, meta, tracker
                )
                if result is not None:
                    return result

                # YouTube с датацентрового IP часто отвечает «подтвердите, что вы не робот»
                # или подсовывает страницу проверки. Тогда по названию ролика ищем тот же
                # трек на SoundCloud. Если видео просто удалено — замена не нужна.
                if (
                    request.platform is Platform.YOUTUBE
                    and last_error is not None
                    and not youtube.is_terminal(str(last_error))
                ):
                    fallback = await self._soundcloud_fallback(
                        session, request, workdir, tracker
                    )
                    if fallback is not None:
                        return fallback
                    if self._settings.youtube_fallback:
                        # Замены нет — объясняем причину человеческим языком,
                        # а не показываем сырой текст yt-dlp
                        raise UserFacingError(YOUTUBE_UNAVAILABLE_TEXT)

                if len(targets) == 1 and last_error is not None:
                    raise last_error
                raise MediaDownloadError(
                    "Не нашёл трек ни в одном источнике ("
                    + ", ".join(tried)
                    + "). Попробуйте прислать ссылку SoundCloud или YouTube напрямую."
                ) from last_error
        except BaseException:
            shutil.rmtree(workdir, ignore_errors=True)
            raise

    async def _first_target(
        self,
        session: aiohttp.ClientSession,
        request: DownloadRequest,
        workdir: Path,
        targets: list[str],
        meta: spotify.TrackMeta | None,
        tracker: Any | None,
    ) -> tuple[DownloadResult | None, MediaDownloadError | None, list[str]]:
        """Идёт по целям по порядку, пока одна не сработает."""
        last_error: MediaDownloadError | None = None
        tried: list[str] = []

        for index, target in enumerate(targets):
            source = target.split(":", 1)[0]
            result, error = await self._try_clients(
                session, request, workdir, target, meta, tracker
            )
            if result is not None:
                return result, None, tried

            last_error = error or last_error
            tried.append(source)
            if index < len(targets) - 1:
                log.warning("Источник %s не сработал (%s), пробую следующий", source, last_error)
                self._clear_workdir(workdir)

        return None, last_error, tried

    async def _try_clients(
        self,
        session: aiohttp.ClientSession,
        request: DownloadRequest,
        workdir: Path,
        target: str,
        meta: spotify.TrackMeta | None,
        tracker: Any | None,
    ) -> tuple[DownloadResult | None, MediaDownloadError | None]:
        """Перебирает варианты запроса к YouTube: у них разные проверки и форматы."""
        last_error: MediaDownloadError | None = None

        for client, with_cookies in self._strategies_for(target):
            try:
                result = await self._attempt(
                    session, request, workdir, target, meta, tracker, client, with_cookies
                )
            except MediaDownloadError as exc:
                last_error = exc
                # Перебор помогает только при блокировке: если видео удалено,
                # другие клиенты и cookies ничего не изменят
                if not youtube.is_blocked(str(exc)):
                    break
                log.warning(
                    "Не подошёл вариант «%s · cookies %s» (%s), пробую следующий",
                    client or "клиент по умолчанию",
                    "да" if with_cookies else "нет",
                    exc,
                )
                self._clear_workdir(workdir)
                continue

            if _is_youtube_target(target):
                self._last_strategy = (client, with_cookies)
                self._last_strategy_at = time.monotonic()
            return result, None

        return None, last_error

    def _strategies_for(self, target: str) -> list[tuple[str | None, bool]]:
        """Пары «клиент + cookies» для цели. Для SoundCloud вариант один.

        Cookies помогают не всегда: с авторизованным аккаунтом YouTube отдаёт
        форматы, которым нужен PO-токен, и yt-dlp падает на «requested format
        is not available». Поэтому анонимный запрос идёт первым, а с cookies —
        как запасной вариант.
        """
        if not _is_youtube_target(target):
            return [(None, True)]

        has_cookies = self._cookies_path() is not None
        configured = {
            part.strip()
            for part in (self._settings.yt_player_client or "").split(",")
            if part.strip()
        }

        strategies: list[tuple[str | None, bool]] = [(None, False)]
        if has_cookies:
            strategies.append((None, True))
        for client in YT_RETRY_CLIENTS:
            if client in configured:
                continue
            strategies.append((client, False))
        if has_cookies:
            strategies.append((YT_RETRY_CLIENTS[0], True))

        # Недавно сработавший вариант ставим первым: экономит попытки и время
        fresh = time.monotonic() - self._last_strategy_at < STRATEGY_TTL
        if fresh and self._last_strategy in strategies:
            strategies.remove(self._last_strategy)
            strategies.insert(0, self._last_strategy)
        return strategies

    async def _soundcloud_fallback(
        self,
        session: aiohttp.ClientSession,
        request: DownloadRequest,
        workdir: Path,
        tracker: Any | None,
    ) -> DownloadResult | None:
        """Замена заблокированному YouTube: тот же трек из SoundCloud по названию ролика."""
        if not self._settings.youtube_fallback:
            return None

        meta = await youtube.fetch_meta(session, request.url)
        if meta is None:
            log.info("youtube %s заблокирован, но название через oEmbed не получено", request.url)
            return None

        query = meta.search_query
        if not query:
            return None

        log.info("youtube %s заблокирован → ищу «%s» на SoundCloud", request.url, query)
        url = await self._resolve_search("soundcloud", query)
        if url is None:
            return None

        self._clear_workdir(workdir)
        try:
            result = await self._attempt(session, request, workdir, url, None, tracker)
        except MediaDownloadError as exc:
            log.warning("Замена на SoundCloud не нашлась (%s)", exc)
            return None

        result.notice = YOUTUBE_FALLBACK_NOTICE
        # Теги берём из ролика, а не из чужой перезаливки: на SoundCloud авторы
        # часто подписывают трек по-своему
        title = youtube.clean_title(meta.title)
        if result.items:
            item = result.items[0]
            if title:
                item.title = title[:180]
                result.title = title[:180]
            if meta.author:
                item.performer = meta.author[:120]
        return result

    async def _attempt(
        self,
        session: aiohttp.ClientSession,
        request: DownloadRequest,
        workdir: Path,
        target: str,
        meta: spotify.TrackMeta | None,
        tracker: Any | None,
        client: str | None = None,
        with_cookies: bool = True,
    ) -> DownloadResult:
        """Одна попытка: анализ цели, загрузка, метаданные Spotify."""
        info = await self.probe(target, flat=True, client=client, with_cookies=with_cookies)
        if info.get("_type") != "playlist" and not info.get("formats"):
            # flat-режим не отдал форматы — нужен полный анализ
            info = await self.probe(target, flat=False, client=client, with_cookies=with_cookies)

        is_playlist = info.get("_type") == "playlist"
        entries = info.get("entries") or []
        if is_playlist and not entries:
            raise MediaDownloadError("Плейлист пуст или скрыт автором")
        if not is_playlist:
            self._check_duration(info)

        notice: str | None = None
        take = min(len(entries), self._settings.max_playlist_items) if is_playlist else 1
        if is_playlist:
            log.info("playlist %s: %s элементов, берём %s", request.url, len(entries), take)
            if tracker is not None and hasattr(tracker, "set_playlist_total"):
                tracker.set_playlist_total(take)
            if len(entries) > self._settings.max_playlist_items:
                notice = (
                    f"В коллекции {len(entries)} треков, качаю первые "
                    f"{self._settings.max_playlist_items}."
                )

        # Поиск yt-dlp отдаёт результат как одноэлементный плейлист, поэтому
        # noplaylist для Spotify трогать нельзя, но нумерация треков не нужна
        playlist_download = is_playlist or request.platform is Platform.SPOTIFY
        items = await asyncio.to_thread(
            self._download_sync,
            request,
            workdir,
            is_playlist,
            playlist_download,
            target,
            tracker,
            client,
            with_cookies,
        )
        if not items:
            raise MediaDownloadError("Файлы не получены: ссылка недоступна или удалена")

        if meta is not None:
            await self._apply_spotify_meta(session, items[0], meta, workdir)

        if len(items) == 1 and items[0].size > self._settings.max_upload_bytes:
            raise OversizeError(items[0].size, self._settings.max_upload_bytes)

        title = meta.title if meta is not None else (info.get("title") or "download")
        return DownloadResult(
            items=items,
            workdir=workdir,
            title=title,
            notice=notice,
        )

    # ------------------------------------------------------------ spotify glue

    async def _targets(
        self,
        session: aiohttp.ClientSession,
        request: DownloadRequest,
    ) -> tuple[list[str], spotify.TrackMeta | None]:
        """Цели для yt-dlp по порядку и метаданные Spotify, если они есть.

        SoundCloud блокирует серверы заметно реже YouTube, поэтому трек из Spotify
        сначала ищем там, а на YouTube откатываемся только если не нашли.
        """
        if request.platform is not Platform.SPOTIFY:
            return [request.url], None

        if not request.spotify_id:
            raise MediaDownloadError(
                "Поддерживаются только ссылки на отдельный трек Spotify. "
                "Альбомы и плейлисты пока не разворачиваю."
            )

        try:
            meta = await spotify.resolve(
                session, track_url=request.url, track_id=request.spotify_id
            )
        except spotify.SpotifyError as exc:
            raise MediaDownloadError(str(exc)) from exc

        sources = [item for item in self._settings.spotify_sources if item in SEARCH_BASE]
        if not sources:
            sources = ["youtube"]

        log.info(
            "spotify %s → «%s» через %s",
            request.spotify_id,
            meta.search_query,
            ", ".join(sources),
        )

        resolved: list[str] = []
        for source in sources:
            url = await self._resolve_search(source, meta.search_query, meta.duration)
            if url is not None:
                resolved.append(url)
        if resolved:
            return resolved, meta

        # Поиск ничего не дал — оставляем прямой запрос, чтобы ошибку вернул сам источник
        return [f"{SEARCH_BASE[source]}1:{meta.search_query}" for source in sources], meta

    async def _resolve_search(
        self,
        source: str,
        query: str,
        expected_duration: int | None = None,
    ) -> str | None:
        """Берёт несколько результатов поиска и возвращает самый похожий трек."""
        base = SEARCH_BASE.get(source)
        if base is None:
            return None

        # Поиск на YouTube с cookies часто упирается в PO-токен — пробуем анонимно
        variants = (False, True) if source == "youtube" else (True,)
        choice: dict[str, Any] | None = None
        for with_cookies in variants:
            try:
                info = await self.probe(
                    f"{base}{search.SEARCH_LIMIT}:{query}",
                    flat=True,
                    with_cookies=with_cookies,
                )
            except MediaDownloadError as exc:
                log.warning("Поиск %s не сработал (%s)", source, exc)
                continue
            choice = search.pick(
                info.get("entries") or [], query, expected_duration=expected_duration
            )
            if choice is not None:
                break

        if choice is None:
            log.warning("Поиск %s: ничего похожего на «%s»", source, query)
            return None

        log.info(
            "Поиск %s: выбрал «%s» (%s с)",
            source,
            choice.get("title"),
            int(choice.get("duration") or 0),
        )
        return str(choice["webpage_url"])

    @staticmethod
    def _clear_workdir(workdir: Path) -> None:
        """Перед следующей попыткой убираем недокачанное от предыдущей."""
        for path in workdir.iterdir():
            if path.is_file():
                path.unlink(missing_ok=True)

    async def _apply_spotify_meta(
        self,
        session: aiohttp.ClientSession,
        item: MediaItem,
        meta: spotify.TrackMeta,
        workdir: Path,
    ) -> None:
        item.title = meta.title
        item.performer = meta.artist
        if meta.duration:
            # Длительность из Spotify точнее, чем из найденного видео
            item.duration = meta.duration
        cover = await spotify.download_cover(session, meta.thumbnail_url, workdir)
        if cover is not None:
            item.thumbnail = cover

    # --------------------------------------------------------------- quality

    def _check_duration(self, info: dict[str, Any]) -> None:
        duration = info.get("duration") or 0
        if duration and duration > self._settings.max_audio_duration:
            limit_min = self._settings.max_audio_duration // 60
            raise MediaDownloadError(
                f"Трек длится {int(duration) // 60} мин, лимит бота — {limit_min} мин."
            )

    # -------------------------------------------------------------- download

    def _cookies_path(self) -> Path | None:
        """Файл cookies по приоритету: COOKIES_FILE, COOKIES_B64, файл из чата.

        COOKIES_B64 удобнее на Render, а файл из чата — самый быстрый способ:
        его присылают боту документом, без дашборда и перезапуска.
        """
        file = self._settings.cookies_file
        if file is not None and file.exists():
            return file

        uploaded = cookies.path(self._settings.download_dir)
        payload = self._settings.cookies_b64
        if payload and self._write_cookies_b64(payload, uploaded):
            return uploaded
        return uploaded if uploaded.exists() else None

    def _write_cookies_b64(self, payload: str, target: Path) -> bool:
        try:
            data = base64.b64decode(payload, validate=False)
        except Exception:  # noqa: BLE001
            log.warning("COOKIES_B64 не декодируется в base64 — игнорирую")
            return False
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            log.warning("Не удалось записать cookies: %s", exc)
            return False
        return True

    def _base_opts(self, client: str | None = None, with_cookies: bool = True) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "socket_timeout": 30,
            "retries": 5,
            "fragment_retries": 5,
            "noplaylist": False,
            "consoletitle": False,
        }
        if with_cookies:
            cookie_file = self._cookies_path()
            if cookie_file is not None:
                opts["cookiefile"] = str(cookie_file)
        if self._settings.ffmpeg_location:
            opts["ffmpeg_location"] = self._settings.ffmpeg_location
        preferred = client or self._settings.yt_player_client
        if preferred:
            clients = [part.strip() for part in preferred.split(",") if part.strip()]
            if clients:
                opts["extractor_args"] = {"youtube": {"player_client": clients}}
        return opts

    def _download_opts(
        self,
        request: DownloadRequest,
        workdir: Path,
        is_playlist: bool,
        playlist_download: bool,
        client: str | None = None,
        with_cookies: bool = True,
    ) -> dict[str, Any]:
        opts = self._base_opts(client, with_cookies)
        template = (
            "%(playlist_index)02d - %(title).100B [%(id)s].%(ext)s"
            if is_playlist
            else "%(title).120B [%(id)s].%(ext)s"
        )
        opts.update(
            {
                "paths": {"home": str(workdir)},
                "outtmpl": {"default": template},
                "noplaylist": not playlist_download,
                # Для одиночной загрузки ошибку не глотаем: иначе блокировка YouTube
                # превращается в безликое «файлы не получены»
                "ignoreerrors": "only_download" if is_playlist else False,
                "concurrent_fragment_downloads": 4,
                "writethumbnail": True,
                "trim_file_name": 120,
                "overwrites": True,
                "format": audio_format_selector(),
                "postprocessors": [
                    audio_postprocessor(request.audio_format),
                    {"key": "FFmpegThumbnailsConvertor", "format": "jpg"},
                ],
            }
        )
        if is_playlist:
            opts["playlistend"] = self._settings.max_playlist_items
        return opts

    def _download_sync(
        self,
        request: DownloadRequest,
        workdir: Path,
        is_playlist: bool,
        playlist_download: bool,
        target: str,
        tracker: Any | None = None,
        client: str | None = None,
        with_cookies: bool = True,
    ) -> list[MediaItem]:
        opts = self._download_opts(
            request, workdir, is_playlist, playlist_download, client, with_cookies
        )
        if tracker is not None:
            opts["progress_hooks"] = [tracker.hook]
            opts["postprocessor_hooks"] = [tracker.postprocessor_hook]

        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=True)
        except YtDlpError as exc:
            raise MediaDownloadError(str(exc)) from exc

        entries = (info or {}).get("entries") if (info or {}).get("_type") == "playlist" else [info]
        items: list[MediaItem] = []
        used: set[Path] = set()
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            path = self._resolve_path(entry, workdir, used)
            if path is None:
                log.warning("Не найден файл для %s", entry.get("title"))
                continue
            used.add(path)
            items.append(self._build_item(path, entry, workdir))
        return items

    # ------------------------------------------------------------ file lookup

    def _resolve_path(
        self,
        entry: dict[str, Any],
        workdir: Path,
        used: set[Path],
    ) -> Path | None:
        for download in entry.get("requested_downloads") or ():
            if not isinstance(download, dict):
                continue
            for key in ("filepath", "_filename"):
                candidate = self._existing(download.get(key), used)
                if candidate:
                    return candidate

        for key in ("filepath", "_filename"):
            candidate = self._existing(entry.get(key), used)
            if candidate:
                return candidate

        video_id = entry.get("id")
        if video_id:
            for path in workdir.iterdir():
                if path in used or path.suffix.lower() not in AUDIO_EXTENSIONS:
                    continue
                if f"[{video_id}]" in path.name:
                    return path
        return None

    @staticmethod
    def _existing(raw: str | None, used: set[Path]) -> Path | None:
        if not raw:
            return None
        candidate = Path(raw)
        if candidate in used or not candidate.is_file():
            return None
        if candidate.suffix.lower() not in AUDIO_EXTENSIONS:
            return None
        return candidate

    def _build_item(
        self,
        path: Path,
        entry: dict[str, Any],
        workdir: Path,
    ) -> MediaItem:
        duration = entry.get("duration")
        return MediaItem(
            path=path,
            title=(entry.get("title") or path.stem)[:180],
            size=path.stat().st_size,
            duration=int(duration) if duration else None,
            performer=self._performer(entry),
            thumbnail=self._find_thumbnail(workdir, path, entry.get("id")),
        )

    @staticmethod
    def _performer(entry: dict[str, Any]) -> str | None:
        for key in ("artist", "creator", "uploader", "channel"):
            value = entry.get(key)
            if value:
                return str(value)[:120]
        return None

    @staticmethod
    def _find_thumbnail(workdir: Path, media_path: Path, video_id: str | None) -> Path | None:
        prefix = media_path.stem[:40]
        candidates = [
            path
            for path in workdir.iterdir()
            if path.suffix.lower() in IMAGE_EXTENSIONS
            and (path.stem.startswith(prefix) or (video_id and f"[{video_id}]" in path.name))
        ]
        if not candidates:
            return None
        best = max(candidates, key=lambda p: p.stat().st_size)
        if best.suffix.lower() not in {".jpg", ".jpeg"}:
            return None
        if best.stat().st_size > MAX_THUMBNAIL_BYTES:
            return None
        return best
