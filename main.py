import os, asyncio, tempfile, shutil, secrets
from pathlib import Path
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
from telegram.constants import ChatAction

TOKEN = os.environ.get('BOT_TOKEN', '').strip()
BASE_URL = os.environ.get('RENDER_EXTERNAL_URL', '').rstrip('/')
PORT = int(os.environ.get('PORT', '10000'))
WEBHOOK_SECRET = os.environ.get('WEBHOOK_SECRET', '').strip() or secrets.token_urlsafe(24)
MAX_UPLOAD_MB = 20  # Standard hosted Telegram Bot API getFile limit

if not TOKEN:
    raise RuntimeError('Set BOT_TOKEN in Render environment variables')
if not BASE_URL:
    raise RuntimeError('RENDER_EXTERNAL_URL is missing; deploy this as a Render Web Service')

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        '🎬 Selamat datang ke Video Studio!\n\n'
        'Hantar video (maksimum 20 MB), kemudian pilih resolusi dan FPS.\n'
        'Nota: upscale 4K tidak boleh mencipta semula detail asal; 60/120 FPS mungkin mengambil masa dan menghasilkan artifak.'
    )

async def handle_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    media = msg.video or msg.document
    if not media:
        return
    if media.file_size and media.file_size > MAX_UPLOAD_MB * 1024 * 1024:
        await msg.reply_text('Video melebihi had 20 MB untuk bot ini. Cuba video lebih kecil.')
        return
    context.user_data['file_id'] = media.file_id
    keyboard = [[InlineKeyboardButton('Asal', callback_data='res:original'), InlineKeyboardButton('1080p', callback_data='res:1080p')],
                [InlineKeyboardButton('4K', callback_data='res:4k')]]
    await msg.reply_text('Pilih resolusi output:', reply_markup=InlineKeyboardMarkup(keyboard))

async def choose_resolution(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data['resolution'] = q.data.split(':', 1)[1]
    keyboard = [[InlineKeyboardButton('Asal', callback_data='fps:original'), InlineKeyboardButton('30 FPS', callback_data='fps:30')],
                [InlineKeyboardButton('60 FPS', callback_data='fps:60'), InlineKeyboardButton('120 FPS', callback_data='fps:120')]]
    await q.edit_message_text('Pilih FPS:', reply_markup=InlineKeyboardMarkup(keyboard))

async def choose_fps(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    fps = q.data.split(':', 1)[1]
    resolution = context.user_data.get('resolution', 'original')
    file_id = context.user_data.get('file_id')
    if not file_id:
        await q.edit_message_text('Sesi tamat. Hantar video semula.')
        return
    await q.edit_message_text('⏳ Sedang proses. Tunggu sebentar...')
    await process_video(q.message, context, file_id, resolution, fps)

async def process_video(message, context, file_id, resolution, fps):
    workdir = tempfile.mkdtemp(prefix='video_studio_')
    src = os.path.join(workdir, 'input.mp4')
    out = os.path.join(workdir, 'output.mp4')
    try:
        tgfile = await context.bot.get_file(file_id)
        await tgfile.download_to_drive(custom_path=src)
        vf = []
        if resolution == '1080p':
            vf.append('scale=-2:1080:flags=lanczos')
        elif resolution == '4k':
            vf.append('scale=-2:2160:flags=lanczos')
        if fps != 'original':
            vf.append(f'minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir')
        cmd = ['ffmpeg', '-y', '-i', src]
        if vf:
            cmd += ['-vf', ','.join(vf)]
        cmd += ['-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '24', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', out]
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(stderr.decode(errors='ignore')[-1200:])
        if os.path.getsize(out) > 49 * 1024 * 1024:
            await message.reply_text('Output melebihi had penghantaran 50 MB. Cuba video lebih pendek atau resolusi lebih rendah.')
            return
        with open(out, 'rb') as f:
            await message.reply_video(video=f, caption=f'✅ Siap! Resolusi: {resolution} | FPS: {fps}')
    except Exception as e:
        await message.reply_text('Maaf, pemprosesan gagal. Cuba video lebih pendek/rendah resolusi.\n' + str(e)[:700])
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

async def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler('start', start))
    app.add_handler(CallbackQueryHandler(choose_resolution, pattern=r'^res:'))
    app.add_handler(CallbackQueryHandler(choose_fps, pattern=r'^fps:'))
    app.add_handler(MessageHandler(filters.VIDEO | filters.Document.VIDEO, handle_video))
    await app.initialize()
    await app.start()
    await app.updater.start_webhook(
        listen='0.0.0.0', port=PORT, url_path=WEBHOOK_SECRET,
        webhook_url=f'{BASE_URL}/{WEBHOOK_SECRET}',
        secret_token=WEBHOOK_SECRET,
        allowed_updates=Update.ALL_TYPES,
    )
    print('Video Studio webhook is running')
    try:
        await asyncio.Event().wait()
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()

if __name__ == '__main__':
    asyncio.run(main())
