from pyrogram import filters
from pyrogram.handlers import MessageHandler
from pyrogram.types import Message
from pyrogram.enums import ParseMode
import yt_dlp
import logging
import os
import asyncio
import subprocess
from PIL import Image

# Configuration du logger pour ce module
logger = logging.getLogger('bot.audio_download')

download_directory = './download'
os.makedirs(download_directory, exist_ok=True)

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
    ydl_opts = {
        'format': 'bestaudio/best',
        'outtmpl': os.path.join(download_directory, '%(title)s.%(ext)s'),
        'restrictfilenames': True,
        'noplaylist': True,
        'quiet': True,
        'writethumbnail': True,  # Always write thumbnail to disk when available
        'postprocessors': [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'mp3',
            'preferredquality': '192',
        }, {
            'key': 'EmbedThumbnail',  # Embed written thumbnail into the final audio file
        }, {
            'key': 'FFmpegMetadata',
        }],
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(link, download=True)

            await edit_or_send_message(client, status_message, "🔄 - Traitement de l'audio... / Processing audio...")

            filename = ydl.prepare_filename(info)
            base_no_ext = filename.rsplit('.', 1)[0]
            audio_file_path = base_no_ext + '.mp3'
    except yt_dlp.DownloadError as e:
        await cleanup_and_handle_error(client, status_message, e)
        return

    if os.path.getsize(audio_file_path) > 2 * 1024 * 1024 * 1024:
        os.remove(audio_file_path)
        await edit_or_send_message(client, status_message, "❌ - Fichier trop grand. / File too big.")
        return

    # Determine thumbnail path written by yt-dlp, else create a fallback
    possible_thumb_paths = [
        base_no_ext + ext for ext in ('.jpg', '.png', '.webp')
    ]
    thumb_path = next((p for p in possible_thumb_paths if os.path.exists(p)), None)

    # Create a default cover if none exists
    if not thumb_path:
        thumb_path = os.path.join(download_directory, 'default_cover.jpg')
        if not os.path.exists(thumb_path):
            try:
                img = Image.new('RGB', (512, 512), color=(26, 26, 26))
                img.save(thumb_path, format='JPEG', quality=85)
            except Exception as e:
                logger.error(f"Failed to create default cover image: {str(e)}")

        # Ensure the audio has an embedded cover even when the source has none
        try:
            temp_output = base_no_ext + '.__cover_tmp.mp3'
            subprocess.run([
                'ffmpeg', '-y', '-i', audio_file_path, '-i', thumb_path,
                '-map', '0', '-map', '1', '-c', 'copy', '-id3v2_version', '3',
                '-metadata:s:v', 'title=Album cover', '-metadata:s:v', 'comment=Cover (front)',
                temp_output
            ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            os.replace(temp_output, audio_file_path)
        except Exception as e:
            logger.warning(f"FFmpeg cover embedding fallback failed: {str(e)}")

    await edit_or_send_message(client, status_message, "📤 - Téléversement de l'audio... / Uploading audio...")

    await client.send_audio(
        chat_id=message.chat.id,
        audio=audio_file_path,
        thumb=thumb_path if os.path.exists(thumb_path) else None,
        reply_to_message_id=message.id
    )

    os.remove(audio_file_path)
    # Clean up written thumbnail files produced by yt-dlp
    for p in possible_thumb_paths:
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass

    await client.delete_messages(
        chat_id=message.chat.id,
        message_ids=status_message.id
    )

    # Logging information
    logger.info(
        f"Audio téléchargé par {message.from_user.first_name} (ID: {message.from_user.id}, "
        f"Username: {message.from_user.username}, Langue: {message.from_user.language_code})"
    )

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
    # Supprimer tous les fichiers dans le répertoire de téléchargement
    for f in os.listdir(download_directory):
        os.remove(os.path.join(download_directory, f))

    await edit_or_send_message(client, status_message, "❌ - Erreur lors du téléchargement. / Error during download.")
    logger.error(error)

def register(app, track_command):
    start_handler = MessageHandler(track_command("a")(check_link), filters.command("a"))
    app.add_handler(start_handler)
