import logging
import os
from urllib.parse import urlparse

import requests
import yt_dlp
from pyrogram import Client, enums, filters
from pyrogram.handlers import MessageHandler
from pyrogram.types import Message

from modules.fallback_providers import resolve_with_fallback_providers
from modules.download_runtime import (
    DownloadProgressTracker,
    StatusAnimator,
    classify_error,
    format_bytes,
    job_scope,
    retry_with_backoff,
    run_blocking,
    strip_ansi,
)

logger = logging.getLogger("bot.video_download")
DOWNLOAD_TIMEOUT_SECONDS = 260
UPLOAD_LIMIT_BYTES = 2 * 1024 * 1024 * 1024
VIDEO_HOST_ALLOWLIST = {
    "youtube.com",
    "www.youtube.com",
    "youtu.be",
    "vimeo.com",
    "www.vimeo.com",
    "dailymotion.com",
    "www.dailymotion.com",
    "tiktok.com",
    "www.tiktok.com",
    "instagram.com",
    "www.instagram.com",
    "x.com",
    "twitter.com",
    "www.twitter.com",
    "facebook.com",
    "www.facebook.com",
    "reddit.com",
    "www.reddit.com",
    "twitch.tv",
    "www.twitch.tv",
}

async def check_link(client: Client, message: Message):
    verification_message = await message.reply(
        "🔍 - Vérification du lien... / Checking link...",
        parse_mode=enums.ParseMode.HTML
    )

    # Extraction du lien YouTube du message
    message_text = message.text
    link = message_text.split()[1] if len(message_text.split()) > 1 else None

    if not link:
        await edit_or_send_message(client, verification_message, "❌ - Aucun lien trouvé. / No link found.")
        return

    await edit_or_send_message(client, verification_message, "📥 - Téléchargement de la vidéo... / Downloading video...")
    await download_video(client, message, link, verification_message)

async def automatic_download(client: Client, message: Message):
    if message.chat.type != enums.ChatType.PRIVATE:
        return

    message_text = message.text
    if not message_text:
        return

    urls = extract_urls(message_text)
    if not urls:
        return

    for url in urls:
        if not is_allowed_video_url(url):
            logger.info("Skipped auto video download for non-media URL: %s", url)
            continue
        await check_link_with_url(client, message, url)

async def check_link_with_url(client: Client, message: Message, link: str):
    verification_message = await message.reply(
        "🔍 - Vérification du lien... / Checking link...",
        parse_mode=enums.ParseMode.HTML
    )

    await edit_or_send_message(client, verification_message, "📥 - Téléchargement de la vidéo... / Downloading video...")
    await download_video(client, message, link, verification_message)

async def download_video(client: Client, message: Message, link: str, status_message):
    logger.info("Attempting to download video from link: %s", link)
    user_id = message.from_user.id if message.from_user else 0
    try:
        async with job_scope("video", user_id=user_id, logger=logger) as job:
            progress_tracker = DownloadProgressTracker()
            animator = StatusAnimator(
                update_func=lambda text: edit_or_send_message(client, status_message, text),
                base_text="Téléchargement vidéo en cours... / Video download in progress...",
                detail_supplier=progress_tracker.status_line,
            )
            ydl_opts_av1 = {
                "format": "bestvideo[vcodec=av01]+bestaudio/best[vcodec=av01]/best",
                "outtmpl": os.path.join(job.job_dir, "%(id)s.%(ext)s"),
                "restrictfilenames": True,
                "noplaylist": True,
                "quiet": True,
                "merge_output_format": "mp4",
                "socket_timeout": 30,
            }
            ydl_opts_default = {
                "format": "bestvideo[vcodec^=avc]+bestaudio[ext=m4a]/best[ext=mp4]/best",
                "outtmpl": os.path.join(job.job_dir, "%(id)s.%(ext)s"),
                "restrictfilenames": True,
                "noplaylist": True,
                "quiet": True,
                "merge_output_format": "mp4",
                "addmetadata": True,
                "embedchapters": True,
                "embedsubs": True,
                "netrc": True,
                "max_filesize": UPLOAD_LIMIT_BYTES,
                "recodevideo": "mp4",
                "socket_timeout": 30,
                "retries": 2,
                "fragment_retries": 2,
            }
            _apply_cookiefile_option(ydl_opts_av1)
            _apply_cookiefile_option(ydl_opts_default)

            async def av1_attempt():
                return await run_blocking(
                    _download_with_options,
                    link,
                    ydl_opts_av1,
                    job.job_dir,
                    progress_tracker.hook,
                    timeout=DOWNLOAD_TIMEOUT_SECONDS,
                )

            async def default_attempt():
                return await run_blocking(
                    _download_with_options,
                    link,
                    ydl_opts_default,
                    job.job_dir,
                    progress_tracker.hook,
                    timeout=DOWNLOAD_TIMEOUT_SECONDS,
                )

            await animator.start()
            try:
                try:
                    video_file_path = await retry_with_backoff("video_download_av1", av1_attempt, logger)
                except Exception as av1_error:
                    if classify_error(av1_error) in {"access_restricted", "unsupported_url"}:
                        raise
                    logger.warning("AV1 strategy failed for job %s: %s", job.job_id, av1_error)
                    video_file_path = await retry_with_backoff("video_download_default", default_attempt, logger)
            except Exception as download_error:
                if classify_error(download_error) == "access_restricted":
                    await animator.stop(final_text="🔐 - Source protégée, tentative via services externes... / Restricted source, trying fallback providers...")
                    video_file_path = await try_fallback_sources(
                        link=link,
                        job_dir=job.job_dir,
                        status_updater=lambda text: edit_or_send_message(client, status_message, text),
                        ydl_opts=ydl_opts_default,
                    )
                    if not video_file_path:
                        raise
                else:
                    raise
            finally:
                await animator.stop(final_text="🔄 - Finalisation de la vidéo... / Finalizing video...")

            if not video_file_path or not os.path.exists(video_file_path):
                raise FileNotFoundError("Video file was not found after download.")
            if os.path.getsize(video_file_path) > UPLOAD_LIMIT_BYTES:
                raise ValueError("file too big")

            await edit_or_send_message(client, status_message, "📤 - Téléversement de la vidéo... / Uploading video...")
            await client.send_video(
                chat_id=message.chat.id,
                video=video_file_path,
                reply_to_message_id=message.id,
            )
            await client.delete_messages(chat_id=message.chat.id, message_ids=status_message.id)
            logger.info(
                "Video job %s uploaded for user=%s username=%s",
                job.job_id,
                message.from_user.id if message.from_user else None,
                message.from_user.username if message.from_user else None,
            )
    except ValueError as error:
        if "file too big" in str(error).lower():
            await edit_or_send_message(client, status_message, "❌ - Fichier trop grand. / File too big.")
            return
        await cleanup_and_handle_error(client, status_message, error)
    except Exception as error:
        await cleanup_and_handle_error(client, status_message, error)

async def edit_or_send_message(client, status_message, new_text):
    try:
        await client.edit_message_text(
            chat_id=status_message.chat.id,
            message_id=status_message.id,
            text=new_text,
            parse_mode=enums.ParseMode.HTML
        )
    except Exception as e:
        logger.error(e)
        await client.delete_messages(
            chat_id=status_message.chat.id,
            message_ids=status_message.id
        )
        return await client.send_message(
            chat_id=status_message.chat.id,
            text=new_text,
            parse_mode=enums.ParseMode.HTML
        )

async def cleanup_and_handle_error(client, status_message, error: Exception):
    category = classify_error(error)
    if category in {"timeout", "transient_network"}:
        message = "❌ - Échec réseau temporaire, réessayez dans un instant. / Temporary network failure, please retry shortly."
    elif category == "unsupported_url":
        message = "❌ - Lien non supporté. / Unsupported link."
    elif category == "access_restricted":
        message = (
            "🔒 - Contenu protégé (connexion requise). / Protected content (login required).\n"
            "Instagram/TikTok peuvent nécessiter des cookies valides."
        )
    else:
        message = "❌ - Erreur lors du téléchargement. / Error during download."
    await edit_or_send_message(client, status_message, message)
    logger.error("Video download failed (%s): %s", category, strip_ansi(str(error)))

def extract_urls(text):
    import re
    url_pattern = re.compile(r'http[s]?://(?:[a-zA-Z]|[0-9]|[$-_@.&+]|[!*\\(\\),]|(?:%[0-9a-fA-F][0-9a-fA-F]))+')
    return url_pattern.findall(text)


def is_allowed_video_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    if host in VIDEO_HOST_ALLOWLIST:
        return True
    return host.endswith(".youtube.com")


def _download_with_options(link: str, ydl_opts: dict, job_dir: str, progress_hook=None) -> str:
    effective_opts = dict(ydl_opts)
    if progress_hook:
        effective_opts["progress_hooks"] = [progress_hook]
    with yt_dlp.YoutubeDL(effective_opts) as ydl:
        info = ydl.extract_info(link, download=True)
        prepared = ydl.prepare_filename(info)
    return _resolve_output_file(prepared, job_dir)


def _apply_cookiefile_option(ydl_opts: dict):
    cookiefile = os.getenv("YTDLP_COOKIEFILE")
    if not cookiefile:
        return
    if os.path.exists(cookiefile):
        ydl_opts["cookiefile"] = cookiefile


async def try_fallback_sources(link: str, job_dir: str, status_updater, ydl_opts: dict) -> str | None:
    resolutions = await run_blocking(resolve_with_fallback_providers, link, timeout=20, with_semaphore=False)
    if not resolutions:
        await status_updater("❌ - Aucun service fallback disponible. / No fallback provider available.")
        return None

    for index, resolution in enumerate(resolutions, start=1):
        await status_updater(
            f"🌐 - Fallback {index}/{len(resolutions)}: {resolution.provider_name}\n"
            f"Tentative de récupération média... / Trying media retrieval..."
        )
        try:
            if resolution.kind == "source_url":
                file_path = await run_blocking(
                    _download_with_options,
                    resolution.url,
                    ydl_opts,
                    job_dir,
                    None,
                    timeout=DOWNLOAD_TIMEOUT_SECONDS,
                )
            else:
                try:
                    file_path = await run_blocking(_download_direct_media, resolution.url, job_dir, timeout=DOWNLOAD_TIMEOUT_SECONDS)
                except ValueError:
                    # Some providers return an intermediate page URL.
                    file_path = await run_blocking(
                        _download_with_options,
                        resolution.url,
                        ydl_opts,
                        job_dir,
                        None,
                        timeout=DOWNLOAD_TIMEOUT_SECONDS,
                    )
            if file_path and os.path.exists(file_path):
                await status_updater(
                    f"✅ - Fallback réussi via {resolution.provider_name}. / Fallback succeeded via {resolution.provider_name}."
                )
                return file_path
        except Exception as error:
            logger.warning("Fallback provider %s failed: %s", resolution.provider_name, strip_ansi(str(error)))
            continue
    await status_updater("❌ - Tous les fallback ont échoué. / All fallback providers failed.")
    return None


def _download_direct_media(media_url: str, job_dir: str) -> str:
    response = requests.get(media_url, stream=True, timeout=(5, 60))
    response.raise_for_status()
    content_type = response.headers.get("content-type", "").lower()
    if "video" not in content_type and "octet-stream" not in content_type:
        raise ValueError("Fallback did not return a direct media stream.")
    extension = ".mp4"
    if "webm" in content_type:
        extension = ".webm"
    output_path = os.path.join(job_dir, f"fallback_media{extension}")
    downloaded = 0
    with open(output_path, "wb") as file_obj:
        for chunk in response.iter_content(chunk_size=1024 * 512):
            if not chunk:
                continue
            file_obj.write(chunk)
            downloaded += len(chunk)
            if downloaded > UPLOAD_LIMIT_BYTES:
                raise ValueError(f"file too big: {format_bytes(downloaded)}")
    return output_path


def _resolve_output_file(prepared_filename: str, job_dir: str) -> str:
    base, _ = os.path.splitext(prepared_filename)
    candidates = [
        f"{base}.mp4",
        f"{base}.mkv",
        f"{base}.webm",
        prepared_filename,
    ]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    files = [
        os.path.join(job_dir, name)
        for name in os.listdir(job_dir)
        if os.path.isfile(os.path.join(job_dir, name))
    ]
    if not files:
        raise FileNotFoundError("No downloaded video file found in the job directory.")
    files.sort(key=os.path.getmtime, reverse=True)
    return files[0]

def register(app, track_command):
    start_handler = MessageHandler(track_command("v")(check_link), filters.command("v"))
    auto_download_handler = MessageHandler(automatic_download, filters.text & ~filters.create(lambda _, __, msg: msg.text and msg.text.startswith("/")))

    app.add_handler(start_handler)
    app.add_handler(auto_download_handler)
