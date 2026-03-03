from pyrogram import filters
from pyrogram.types import Message
from pyrogram.handlers import MessageHandler
import logging
import requests
from PIL import Image
from io import BytesIO

from modules.download_runtime import DEFAULT_HTTP_TIMEOUT, classify_error, job_scope, retry_with_backoff, run_blocking

logger = logging.getLogger("bot.image")

async def image_command(client, message: Message):
    logger.info(f"Commande /i utilisée par {message.from_user.first_name} (ID: {message.from_user.id})")
    
    # Vérifier si un lien a été fourni
    if len(message.command) < 2:
        await message.reply("Veuillez fournir un lien vers une image. Exemple : /i https://example.com/image.jpg")
        return

    image_url = message.command[1]
    
    user_id = message.from_user.id if message.from_user else 0
    try:
        async with job_scope("image", user_id=user_id, logger=logger):
            async def image_download_attempt():
                return await run_blocking(_download_and_convert_image, image_url, timeout=60)

            img_buffer = await retry_with_backoff("image_download", image_download_attempt, logger)
            await message.reply_photo(
                photo=img_buffer,
                caption="Voici l'image demandée en format PNG ou JPEG."
            )
    except Exception as e:
        category = classify_error(e)
        logger.error("Image processing failed (%s): %s", category, str(e))
        if category in {"timeout", "transient_network"}:
            await message.reply("Erreur réseau temporaire pendant le téléchargement de l'image. Réessayez dans un instant.")
        else:
            await message.reply("Désolé, une erreur s'est produite lors du traitement de l'image. Veuillez vérifier le lien et réessayer.")


def _download_and_convert_image(image_url: str) -> BytesIO:
    response = requests.get(image_url, timeout=DEFAULT_HTTP_TIMEOUT)
    response.raise_for_status()
    image = Image.open(BytesIO(response.content))
    if image.format not in ["PNG", "JPEG"]:
        image = image.convert("RGB")
    img_buffer = BytesIO()
    image.save(img_buffer, format="PNG" if image.mode == "RGBA" else "JPEG")
    img_buffer.seek(0)
    return img_buffer

def register(app, track_command):
    image_handler = MessageHandler(track_command("i")(image_command), filters.command("i"))
    app.add_handler(image_handler)