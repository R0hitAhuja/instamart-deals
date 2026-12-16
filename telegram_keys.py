"""Telegram settings for instamart.py on GitHub Actions.

instamart.py calls telegram_target / env_file to find the bot. They read environment variables
set from the repo's encrypted Actions secrets, so no token is ever stored in the repo.
"""
import os


def env_file(path=None) -> dict:
    return {k: os.environ[k] for k in ("IN_TELEGRAM_BOT_TOKEN", "IN_TELEGRAM_CHAT_ID") if os.environ.get(k)}


def telegram_target(cfg: dict) -> tuple[str | None, str | None, str]:
    if cfg.get("IN_TELEGRAM_BOT_TOKEN") and cfg.get("IN_TELEGRAM_CHAT_ID"):
        return cfg["IN_TELEGRAM_BOT_TOKEN"], cfg["IN_TELEGRAM_CHAT_ID"], "in bot"
    return None, None, "none"
