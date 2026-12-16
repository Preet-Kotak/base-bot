import asyncio
import aiohttp
import http.server
import threading
import logging
from config import TOKEN, RENDER_URL, PORT, KEEPALIVE_INTERVAL
from bot import DiscordBot
import discord
import database

logger = logging.getLogger(__name__)


def start_http_server_sync(port: int):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Bot is alive!")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("0.0.0.0", port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"[HTTP] Server started on port {port}")


async def self_ping(bot):
    """Keep the Render dyno alive by pinging /health every KEEPALIVE_INTERVAL seconds.
    Waits for the bot to be fully ready before the first ping, then waits one full
    interval before pinging again — so startup never triggers a Cloudflare hit.
    """
    if not RENDER_URL:
        print("[Keepalive] RENDER_URL not set — self-ping disabled.")
        return

    # Wait until the bot is fully logged in before doing anything.
    await bot.wait_until_ready()
    # Then wait one full interval so the very first ping is spaced well away from
    # the startup burst of Discord API calls (login + optional tree.sync).
    print(f"[Keepalive] Bot ready — first ping in {KEEPALIVE_INTERVAL // 60} min.")
    await asyncio.sleep(KEEPALIVE_INTERVAL)

    async with aiohttp.ClientSession() as session:
        while not bot.is_closed():
            try:
                async with session.get(
                    f"{RENDER_URL}/health",
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    print(f"[Keepalive] Ping → {resp.status}")
            except Exception as exc:
                print(f"[Keepalive] Ping failed: {exc}")
            await asyncio.sleep(KEEPALIVE_INTERVAL)


async def main():
    max_retries = 5
    retry_count = 0
    base_wait = 5  # Start with 5 seconds
    
    while retry_count < max_retries:
        # Reset the DB pool so a fresh connection is made on each attempt
        database._pool = None

        # Create a fresh bot instance for each attempt so we get a fresh session
        bot = DiscordBot()
        
        try:
            async with bot:
                bot.loop.create_task(self_ping(bot))
                await bot.start(TOKEN)
            break
        except (discord.errors.HTTPException, RuntimeError) as e:
            error_str = str(e)
            is_rate_limit = "429" in error_str or "rate limit" in error_str.lower()
            is_session_closed = "Session is closed" in error_str
            
            if is_rate_limit or is_session_closed:
                retry_count += 1
                if retry_count >= max_retries:
                    print(f"❌ Max retries ({max_retries}) exceeded. Giving up.")
                    raise
                wait_time = base_wait * (2 ** (retry_count - 1))
                reason = "rate limited" if is_rate_limit else "session closed"
                print(f"⚠️  {reason.capitalize()}! Retry {retry_count}/{max_retries} in {wait_time}s...")
                await asyncio.sleep(wait_time)
            else:
                raise
        except Exception as e:
            print(f"❌ Unexpected error: {type(e).__name__}: {e}")
            raise


if __name__ == "__main__":
    start_http_server_sync(PORT)
    asyncio.run(main())
