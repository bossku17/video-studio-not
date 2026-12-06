import asyncio
import hmac
import logging
import os
import shutil
import subprocess
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    ApplicationBuilder, CallbackQueryHandler, CommandHandler,
    ContextTypes, MessageHandler, filters,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("video-studio")
BOT_TOKEN = os.getenv("BOT_TOKEN")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET")
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "20"))
DEFAULT_CRF = 27
RESOLUTIONS = {"original": "Asal", "1080": "1080p", "4k": "4K UHD"}
FPS_OPTIONS = {"original": "Asal", "30": "30 FPS", "60": "60 FPS", "120": "120 FPS"}

if not BOT_TOKEN or not WEBHOOK_SECRET or not BASE_URL:
    raise RuntimeError("Tetapkan BOT_TOKEN, WEBHOOK_SECRET dan RENDER_EXTERNAL_URL.")
if len(WEBHOOK_SECRET) < 16:
    raise RuntimeError("WEBHOOK_SECRET mesti sekurang-kurangnya 16 aksara.")
if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
    raise RuntimeError("FFmpeg/ffprobe tidak dijumpai.")

bot_app = ApplicationBuilder().token(BOT_TOKEN).build()

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "🎬 Video Studio\n\nHantar video sebagai Video atau File. Kemudian pilih resolusi dan FPS.\n\n"
        "• Compress MP4\n• Upscale ke 1080p / 4K\n• 30 / 60 / 120 FPS\n\n"
        "Nota: 4K upscale tidak mengembalikan detail asal. Interpolasi FPS boleh menghasilkan artifak. "
        "Hosting percuma mempunyai had; cuba video pendek dan kecil dahulu.\n\nGuna /help untuk bantuan."
    )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "Cara guna:\n1. Hantar video.\n2. Pilih resolusi.\n3. Pilih FPS.\n4. Tunggu MP4 siap.\n\n"
        f"Had muat turun sementara: {MAX_UPLOAD_MB} MB. Video panjang, 4K dan 120 FPS mungkin gagal pada hosting percuma."
    )

async def receive_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    media = msg.video or msg.document
    if not media:
        return
    size = media.file_size or 0
    if size and size > MAX_UPLOAD_MB * 1024 * 1024:
        await msg.reply_text(f"Fail melebihi had bot sekarang ({MAX_UPLOAD_MB} MB). Cuba video lebih kecil.")
        return
    suffix = Path(getattr(media, "file_name", None) or "input.mp4").suffix.lower()
    if suffix not in {".mp4", ".mov", ".m4v", ".webm", ".mkv"}:
        suffix = ".mp4"
    context.user_data["pending_video"] = {"file_id": media.file_id, "file_name": f"input{suffix}"}
    keyboard = [[
        InlineKeyboardButton("Asal", callback_data="res:original"),
        InlineKeyboardButton("1080p", callback_data="res:1080"),
        InlineKeyboardButton("4K UHD", callback_data="res:4k"),
    ]]
    await msg.reply_text("Pilih resolusi output:", reply_markup=InlineKeyboardMarkup(keyboard))

async def choose_resolution(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not context.user_data.get("pending_video"):
        await q.edit_message_text("Video tidak dijumpai. Hantar video sekali lagi.")
        return
    resolution = q.data.split(":", 1)[1]
    context.user_data["selected_resolution"] = resolution
    keyboard = [[InlineKeyboardButton("Asal", callback_data="fps:original"),
                 InlineKeyboardButton("30", callback_data="fps:30"),
                 InlineKeyboardButton("60", callback_data="fps:60"),
                 InlineKeyboardButton("120", callback_data="fps:120")]]
    await q.edit_message_text(f"Resolusi: {RESOLUTIONS[resolution]}\nSekarang pilih FPS:", reply_markup=InlineKeyboardMarkup(keyboard))

async def choose_fps(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    pending = context.user_data.get("pending_video")
    if not pending:
        await q.edit_message_text("Video tidak dijumpai. Hantar video sekali lagi.")
        return
    fps = q.data.split(":", 1)[1]
    resolution = context.user_data.get("selected_resolution", "original")
    await q.edit_message_text(f"⏳ Sedang proses…\nResolusi: {RESOLUTIONS[resolution]}\nFPS: {FPS_OPTIONS[fps]}\n\nTunggu sebentar.")
    chat_id = update.effective_chat.id
    temp_dir = Path(tempfile.mkdtemp(prefix="video_studio_"))
    input_path = temp_dir / pending["file_name"]
    output_path = temp_dir / "video-studio.mp4"
    try:
        await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.UPLOAD_DOCUMENT)
        tg_file = await context.bot.get_file(pending["file_id"])
        await tg_file.download_to_drive(custom_path=str(input_path))
        await asyncio.to_thread(transcode_video, input_path, output_path, resolution, fps)
        if not output_path.exists() or output_path.stat().st_size == 0:
            raise RuntimeError("Output kosong")
        out_size = output_path.stat().st_size
        if out_size > 50 * 1024 * 1024:
            raise RuntimeError("Output melebihi had penghantaran Telegram (50 MB).")
        with output_path.open("rb") as f:
            await context.bot.send_document(
                chat_id=chat_id, document=f, filename="video-studio.mp4",
                caption=f"✅ Siap!\nResolusi: {RESOLUTIONS[resolution]}\nFPS: {FPS_OPTIONS[fps]}\nSaiz: {out_size / 1048576:.1f} MB",
                read_timeout=300, write_timeout=300, connect_timeout=60,
            )
    except Exception as e:
        log.exception("Video processing failed")
        message = str(e) if "melebihi had penghantaran" in str(e) else "Proses gagal. Cuba video lebih pendek atau tetapan lebih rendah."
        await context.bot.send_message(chat_id, f"❌ {message}")
    finally:
        context.user_data.pop("pending_video", None)
        context.user_data.pop("selected_resolution", None)
        shutil.rmtree(temp_dir, ignore_errors=True)

def transcode_video(src: Path, dst: Path, resolution: str, fps: str):
    vf = []
    if resolution in {"1080", "4k"}:
        max_dim = 1920 if resolution == "1080" else 3840
        vf.append(f"scale=w='if(gte(iw,ih),{max_dim},-2)':h='if(gte(iw,ih),-2,{max_dim})'")
    if fps in {"30", "60", "120"}:
        target = int(fps)
        vf.append(f"minterpolate=fps={target}:mi_mode=mci:mc_mode=aobmc:me_mode=bilat" if target > 30 else f"fps={target}")
    vf.append("setsar=1")
    cmd = ["ffmpeg", "-hide_banner", "-y", "-threads", "1", "-i", str(src), "-vf", ",".join(vf),
           "-map", "0:v:0", "-map", "0:a?", "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast",
           "-crf", str(DEFAULT_CRF), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(dst)]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900)

bot_app.add_handler(CommandHandler("start", start))
bot_app.add_handler(CommandHandler("help", help_cmd))
bot_app.add_handler(CallbackQueryHandler(choose_resolution, pattern=r"^res:"))
bot_app.add_handler(CallbackQueryHandler(choose_fps, pattern=r"^fps:"))
bot_app.add_handler(MessageHandler(filters.VIDEO | filters.Document.VIDEO, receive_video))

@asynccontextmanager
async def lifespan(app: FastAPI):
    await bot_app.initialize()
    await bot_app.start()
    await bot_app.bot.set_webhook(
        url=f"{BASE_URL}/telegram", secret_token=WEBHOOK_SECRET,
        allowed_updates=Update.ALL_TYPES, drop_pending_updates=True,
    )
    log.info("Video Studio webhook started")
    yield
    await bot_app.bot.delete_webhook()
    await bot_app.stop()
    await bot_app.shutdown()

api = FastAPI(lifespan=lifespan)

@api.get("/")
async def health():
    return {"status": "Video Studio is running"}

@api.post("/telegram")
async def telegram_webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    if not x_telegram_bot_api_secret_token or not hmac.compare_digest(x_telegram_bot_api_secret_token, WEBHOOK_SECRET):
        raise HTTPException(status_code=403, detail="Forbidden")
    data = await request.json()
    update = Update.de_json(data, bot_app.bot)
    await bot_app.update_queue.put(update)
    return {"ok": True}
