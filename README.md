# Video Studio Telegram Bot (Render Free starter)

Deploy as a Render **Web Service** using Docker. Set `BOT_TOKEN` in Render Environment. Render supplies `RENDER_EXTERNAL_URL` and `PORT` automatically. The bot registers a Telegram webhook on startup.

Important limits: hosted Telegram Bot API `getFile` downloads are limited to 20 MB; this starter rejects larger uploads. Render Free has limited memory/CPU and sleeps when idle, so long 4K/120 FPS jobs may fail or be very slow. Upscaling does not restore original detail; frame interpolation can create artifacts. Test with short clips first. For dependable 4K/120 FPS processing, use a paid server with more memory/CPU.

Do not commit your bot token to GitHub. Set it only in Render Environment Variables.
