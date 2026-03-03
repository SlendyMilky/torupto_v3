import os
import logging
import yt_dlp
from pyrogram import Client, enums, filters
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

logger = logging.getLogger("bot.gif_download")
DOWNLOAD_TIMEOUT_SECONDS = 220

async def check_gif_link(client: Client, message: Message):
    verification_message = await message.reply(
        "🔍 - Vérification du lien... / Checking link...",
        parse_mode=enums.ParseMode.HTML
    )

    # Extraction du lien GIF du message
    message_text = message.text
    link = message_text.split()[1] if len(message_text.split()) > 1 else None

    if not link:
        await edit_or_send_message(client, verification_message, "❌ - Aucun lien trouvé. / No link found.")
        return

    await edit_or_send_message(client, verification_message, "📥 - Téléchargement du GIF... / Downloading GIF...")
    await download_gif(client, message, link, verification_message)

async def download_gif(client: Client, message: Message, link: str, status_message):
    user_id = message.from_user.id if message.from_user else 0
    try:
        async with job_scope("gif", user_id=user_id, logger=logger) as job:
            progress_tracker = DownloadProgressTracker()
            animator = StatusAnimator(
                update_func=lambda text: edit_or_send_message(client, status_message, text),
                base_text="Téléchargement GIF en cours... / GIF download in progress...",
                detail_supplier=progress_tracker.status_line,
            )
            ydl_opts = {
                "format": "best[ext=gif]/best",
                "outtmpl": os.path.join(job.job_dir, "%(id)s.%(ext)s"),
                "restrictfilenames": True,
                "noplaylist": True,
                "quiet": True,
                "merge_output_format": "gif",
                "socket_timeout": 30,
                "retries": 2,
                "fragment_retries": 2,
            }

            async def download_attempt():
                return await run_blocking(
                    _download_gif_with_ytdlp,
                    link,
                    ydl_opts,
                    job.job_dir,
                    progress_tracker.hook,
                    timeout=DOWNLOAD_TIMEOUT_SECONDS,
                )

            await animator.start()
            try:
                gif_file_path = await retry_with_backoff("gif_download", download_attempt, logger)
            finally:
                await animator.stop(final_text="🔄 - Finalisation du GIF... / Finalizing GIF...")
            if not os.path.exists(gif_file_path):
                raise FileNotFoundError("GIF file not found after download.")

            await edit_or_send_message(client, status_message, "📤 - Téléversement du GIF... / Uploading GIF...")
            await client.send_document(
                chat_id=message.chat.id,
                document=gif_file_path,
                reply_to_message_id=message.id,
            )
            await client.delete_messages(chat_id=message.chat.id, message_ids=status_message.id)
            logger.info("GIF job uploaded for user=%s username=%s", user_id, message.from_user.username if message.from_user else None)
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
    else:
        message = "❌ - Erreur lors du téléchargement. / Error during download."
    await edit_or_send_message(client, status_message, message)
    logger.error("GIF download failed (%s): %s", category, error)


def _download_gif_with_ytdlp(link: str, ydl_opts: dict, job_dir: str, progress_hook=None) -> str:
    effective_opts = dict(ydl_opts)
    if progress_hook:
        effective_opts["progress_hooks"] = [progress_hook]
    with yt_dlp.YoutubeDL(effective_opts) as ydl:
        info_dict = ydl.extract_info(link, download=True)
        filename = ydl.prepare_filename(info_dict)
    base, ext = os.path.splitext(filename)
    candidates = [f"{base}.gif", f"{base}.mp4", filename]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    generated_files = [
        os.path.join(job_dir, name)
        for name in os.listdir(job_dir)
        if os.path.isfile(os.path.join(job_dir, name))
    ]
    if not generated_files:
        raise FileNotFoundError("No GIF output file found in the job directory.")
    generated_files.sort(key=os.path.getmtime, reverse=True)
    return generated_files[0]

def register(app, track_command):
    start_handler = MessageHandler(track_command("g")(check_gif_link), filters.command("g"))
    app.add_handler(start_handler)
