import logging
import os
import subprocess
import yt_dlp
from PIL import Image
from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.handlers import MessageHandler
from pyrogram.types import Message

from modules.download_runtime import (
    DownloadProgressTracker,
    StatusAnimator,
    classify_error,
    job_scope,
    retry_with_backoff,
    run_blocking,
)

logger = logging.getLogger("bot.audio_download")
UPLOAD_LIMIT_BYTES = 2 * 1024 * 1024 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 240

async def check_link(client, message: Message):
    verification_message = await message.reply(
        "🔍 - Vérification du lien... / Checking link...",
        parse_mode=ParseMode.HTML
    )

    # Extraction du lien YouTube du message
    message_text = message.text
    link = message_text.split()[1] if len(message_text.split()) > 1 else None

    if not link:
        await edit_or_send_message(client, verification_message, "❌ - Aucun lien trouvé. / No link found.")
        return

    await edit_or_send_message(client, verification_message, "📥 - Téléchargement de l'audio... / Downloading audio...")
    await download_audio(client, message, link, verification_message)

async def download_audio(client, message, link: str, status_message):
    user_id = message.from_user.id if message.from_user else 0
    try:
        async with job_scope("audio", user_id=user_id, logger=logger) as job:
            progress_tracker = DownloadProgressTracker()
            animator = StatusAnimator(
                update_func=lambda text: edit_or_send_message(client, status_message, text),
                base_text="Téléchargement audio en cours... / Audio download in progress...",
                detail_supplier=progress_tracker.status_line,
            )
            ydl_opts = {
                "format": "bestaudio/best",
                "outtmpl": os.path.join(job.job_dir, "%(id)s.%(ext)s"),
                "restrictfilenames": True,
                "noplaylist": True,
                "quiet": True,
                "writethumbnail": True,
                "socket_timeout": 30,
                "retries": 2,
                "fragment_retries": 2,
                "postprocessors": [
                    {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"},
                    {"key": "EmbedThumbnail"},
                    {"key": "FFmpegMetadata"},
                ],
            }

            async def download_attempt():
                return await run_blocking(
                    _download_audio_with_ytdlp,
                    link,
                    ydl_opts,
                    job.job_dir,
                    progress_tracker.hook,
                    timeout=DOWNLOAD_TIMEOUT_SECONDS,
                )

            await animator.start()
            try:
                audio_file_path, base_no_ext = await retry_with_backoff("audio_download", download_attempt, logger)
            finally:
                await animator.stop(final_text="🔄 - Traitement de l'audio... / Processing audio...")

            if not os.path.exists(audio_file_path):
                raise FileNotFoundError("Audio file was not found after processing.")
            if os.path.getsize(audio_file_path) > UPLOAD_LIMIT_BYTES:
                raise ValueError("file too big")

            possible_thumb_paths = [base_no_ext + ext for ext in (".jpg", ".png", ".webp")]
            thumb_path = next((p for p in possible_thumb_paths if os.path.exists(p)), None)
            if not thumb_path:
                thumb_path = os.path.join(job.job_dir, "default_cover.jpg")
                await run_blocking(_create_default_cover, thumb_path, timeout=20, with_semaphore=False)
                await run_blocking(_embed_cover, audio_file_path, thumb_path, base_no_ext, timeout=60)

            await edit_or_send_message(client, status_message, "📤 - Téléversement de l'audio... / Uploading audio...")
            await client.send_audio(
                chat_id=message.chat.id,
                audio=audio_file_path,
                thumb=thumb_path if thumb_path and os.path.exists(thumb_path) else None,
                reply_to_message_id=message.id,
            )
            await client.delete_messages(chat_id=message.chat.id, message_ids=status_message.id)
            logger.info("Audio job uploaded for user=%s username=%s", user_id, message.from_user.username if message.from_user else None)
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
            parse_mode=ParseMode.HTML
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
            parse_mode=ParseMode.HTML
        )

async def cleanup_and_handle_error(client, status_message, error: Exception):
    category = classify_error(error)
    if category in {"timeout", "transient_network"}:
        message = "❌ - Échec réseau temporaire, réessayez dans un instant. / Temporary network failure, please retry shortly."
    elif category == "unsupported_url":
        message = "❌ - Lien non supporté. / Unsupported link."
    else:
        message = "❌ - Erreur lors du téléchargement. / Error during download."
    await edit_or_send_message(client, status_message, message)
    logger.error("Audio download failed (%s): %s", category, error)


def _download_audio_with_ytdlp(link: str, ydl_opts: dict, job_dir: str, progress_hook=None):
    effective_opts = dict(ydl_opts)
    if progress_hook:
        effective_opts["progress_hooks"] = [progress_hook]
    with yt_dlp.YoutubeDL(effective_opts) as ydl:
        info = ydl.extract_info(link, download=True)
        filename = ydl.prepare_filename(info)
    base_no_ext = filename.rsplit(".", 1)[0]
    audio_file_path = base_no_ext + ".mp3"
    if os.path.exists(audio_file_path):
        return audio_file_path, base_no_ext
    generated_files = [
        os.path.join(job_dir, name)
        for name in os.listdir(job_dir)
        if os.path.isfile(os.path.join(job_dir, name)) and name.lower().endswith(".mp3")
    ]
    if not generated_files:
        raise FileNotFoundError("No MP3 file found in the job directory.")
    generated_files.sort(key=os.path.getmtime, reverse=True)
    audio_file_path = generated_files[0]
    return audio_file_path, os.path.splitext(audio_file_path)[0]


def _create_default_cover(thumb_path: str):
    if os.path.exists(thumb_path):
        return
    img = Image.new("RGB", (512, 512), color=(26, 26, 26))
    img.save(thumb_path, format="JPEG", quality=85)


def _embed_cover(audio_file_path: str, thumb_path: str, base_no_ext: str):
    temp_output = base_no_ext + ".__cover_tmp.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            audio_file_path,
            "-i",
            thumb_path,
            "-map",
            "0",
            "-map",
            "1",
            "-c",
            "copy",
            "-id3v2_version",
            "3",
            "-metadata:s:v",
            "title=Album cover",
            "-metadata:s:v",
            "comment=Cover (front)",
            temp_output,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    os.replace(temp_output, audio_file_path)

def register(app, track_command):
    start_handler = MessageHandler(track_command("a")(check_link), filters.command("a"))
    app.add_handler(start_handler)
