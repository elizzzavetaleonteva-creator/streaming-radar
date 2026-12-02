

import json
import os
import time
from datetime import datetime, timezone
from uuid import uuid4
import requests
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY", "").strip()


class TelegramAPIError(RuntimeError):
    def __init__(self, method, status_code, description):
        self.method = method
        self.status_code = status_code
        self.description = description
        super().__init__(f"Telegram {method} failed (HTTP {status_code}): {description}")


def split_message(text, max_length=4000):
    """Split a formatted digest between complete film cards."""
    if max_length <= 0:
        raise ValueError("max_length must be positive")

    blocks = text.split("\n\n")
    if len(blocks) == 1:
        return [text] if len(text) <= max_length else _oversized_block(text)

    header = blocks[0]
    source = None
    if blocks[-1].startswith("<a href="):
        source = blocks.pop()

    # A film card starts with a bold title and contains further lines. A date
    # heading is a standalone bold block and is kept with the next card.
    cards = []
    pending_date = None
    for block in blocks[1:]:
        if block.startswith("<b>") and "\n" not in block:
            pending_date = block if pending_date is None else pending_date + "\n\n" + block
            continue
        if block:
            card = (pending_date + "\n\n" if pending_date else "") + block
            cards.append(card)
            pending_date = None
    if pending_date:
        # Keep an unusual trailing heading intact rather than dropping it.
        cards.append(pending_date)

    messages = []
    current = header
    for card in cards:
        candidate = current + "\n\n" + card
        if len(candidate) <= max_length:
            current = candidate
            continue
        if current != header:
            messages.append(current)
            current = card
        else:
            # If the first card does not fit with the header, retain it whole
            # in its own message and leave the header in the first message.
            if len(header) <= max_length:
                messages.append(header)
                current = card
            else:
                raise ValueError("Digest header exceeds Telegram message limit")
        if len(current) > max_length:
            raise ValueError("A complete film card exceeds Telegram message limit")

    if source:
        candidate = current + "\n\n" + source
        if len(candidate) <= max_length:
            current = candidate
        else:
            if current:
                messages.append(current)
            if len(source) > max_length:
                raise ValueError("Digest source exceeds Telegram message limit")
            current = source

    if current:
        messages.append(current)
    return messages


def _oversized_block(block):
    raise ValueError("A complete digest block exceeds Telegram message limit")


def get_active_subscribers():
    if not SUPABASE_URL or not SUPABASE_SECRET_KEY:
        raise ValueError("Не настроены данные Supabase")

    url = f"{SUPABASE_URL}/rest/v1/subscribers"

    headers = {
        "apikey": SUPABASE_SECRET_KEY,
        "Content-Type": "application/json",
    }

    response = requests.get(
        url,
        params={
            "select": "telegram_id,username,first_name",
            "is_active": "eq.true",
        },
        headers=headers,
        timeout=30,
    )

    response.raise_for_status()

    subscribers = response.json()

    return subscribers


def _telegram_post(method, payload, timeout=30, files=None):
    if not TOKEN:
        raise ValueError("Не найден TELEGRAM_BOT_TOKEN")

    try:
        request_data = {"timeout": timeout}
        if files is None:
            request_data["json"] = payload
        else:
            request_data["data"] = payload
            request_data["files"] = files
        response = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/{method}",
            **request_data,
        )
    except requests.RequestException as error:
        # Do not let requests print the token-bearing URL in the exception.
        raise RuntimeError(
            f"Telegram {method} request failed ({type(error).__name__})"
        ) from None

    try:
        result = response.json()
    except ValueError:
        result = {}

    if not response.ok or not result.get("ok"):
        description = result.get("description") or "Unknown Telegram API error"
        if TOKEN and TOKEN in description:
            description = description.replace(TOKEN, "[redacted]")
        raise TelegramAPIError(method, response.status_code, description)

    return result.get("result")


def send_one_message(chat_id, text):
    _telegram_post(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )


def send_one_photo(chat_id, photo_url):
    _telegram_post(
        "sendPhoto",
        {
            "chat_id": chat_id,
            "photo": photo_url,
        },
    )


def send_poster_album_resilient(chat_id, films):
    posters = []
    for index, film in enumerate(films, start=1):
        photo_url = film.get("poster_url")
        if not photo_url:
            continue
        try:
            response = requests.get(
                photo_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; StreamingRadar/1.0)"},
                timeout=20,
            )
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "image/jpeg")
            if not content_type.lower().startswith("image/"):
                raise ValueError("URL did not return an image")
            posters.append((index, response.content, content_type.split(";", 1)[0]))
            if len(posters) == 10:
                break
        except Exception as error:
            print(f"Poster {index} download failed; skipping ({type(error).__name__})")

    if not posters:
        return False

    media = []
    files = {}
    for offset, (_, content, content_type) in enumerate(posters):
        file_key = f"poster{offset}"
        extension = "png" if content_type == "image/png" else "jpg"
        media.append({"type": "photo", "media": f"attach://{file_key}"})
        files[file_key] = (f"{file_key}.{extension}", content, content_type)

    try:
        if len(posters) == 1:
            _telegram_post(
                "sendPhoto",
                {"chat_id": chat_id},
                files={"photo": files["poster0"]},
            )
        else:
            _telegram_post(
                "sendMediaGroup",
                {"chat_id": chat_id, "media": json.dumps(media)},
                timeout=60,
                files=files,
            )
        return True
    except Exception as error:
        print(f"Poster album upload failed; trying photos individually: {error}")
        sent = 0
        for offset, (poster_index, content, content_type) in enumerate(posters):
            if offset:
                time.sleep(1)
            extension = "png" if content_type == "image/png" else "jpg"
            try:
                _telegram_post(
                    "sendPhoto",
                    {"chat_id": chat_id},
                    files={"photo": (f"poster{poster_index}.{extension}", content, content_type)},
                )
                sent += 1
            except Exception as photo_error:
                print(
                    f"Poster {poster_index} upload failed; skipping "
                    f"({type(photo_error).__name__})"
                )
        return sent > 0


def send_poster_album(chat_id, films):
    posters = [
        film.get("poster_url")
        for film in films
        if film.get("poster_url")
    ][:10]

    if not posters:
        return False

    if len(posters) == 1:
        send_one_photo(chat_id, posters[0])
    else:
        media = [
            {"type": "photo", "media": photo_url}
            for photo_url in posters
        ]
        _telegram_post(
            "sendMediaGroup",
            {"chat_id": chat_id, "media": media},
            timeout=60,
        )
    time.sleep(0.05)
    return True


def classify_delivery_error(error):
    description = str(getattr(error, "description", error)).lower()

    if "bot was blocked by the user" in description:
        return "blocked", "bot_blocked_by_user"
    if "user is deactivated" in description:
        return "unreachable", "user_deactivated"
    if "chat not found" in description or "can't initiate conversation" in description:
        return "unreachable", "chat_unavailable"
    if "request failed" in description:
        return "error", "telegram_request_error"
    return "error", "telegram_api_error"


def update_subscriber_delivery_status(
    telegram_id, status, error_code=None, event_time=None
):
    if not SUPABASE_URL or not SUPABASE_SECRET_KEY:
        raise RuntimeError("Supabase credentials are not configured")

    now = event_time or datetime.now(timezone.utc).isoformat()
    payload = {
        "delivery_status": status,
        "last_delivery_error": error_code,
        "last_delivery_error_at": now if error_code else None,
    }

    if status in {"blocked", "unreachable", "stopped"}:
        payload["is_active"] = False
        payload["unsubscribed_at"] = now
    elif status == "active":
        payload["is_active"] = True
        payload["unsubscribed_at"] = None

    if status == "blocked":
        payload["blocked_at"] = now

    response = requests.patch(
        f"{SUPABASE_URL}/rest/v1/subscribers",
        params={"telegram_id": f"eq.{telegram_id}"},
        headers={
            "apikey": SUPABASE_SECRET_KEY,
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        },
        json=payload,
        timeout=15,
    )
    response.raise_for_status()


def clear_transient_delivery_error(telegram_id):
    if not SUPABASE_URL or not SUPABASE_SECRET_KEY:
        return

    response = requests.patch(
        f"{SUPABASE_URL}/rest/v1/subscribers",
        params={
            "telegram_id": f"eq.{telegram_id}",
            "delivery_status": "eq.error",
        },
        headers={
            "apikey": SUPABASE_SECRET_KEY,
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        },
        json={
            "delivery_status": "active",
            "last_delivery_error": None,
            "last_delivery_error_at": None,
        },
        timeout=15,
    )
    response.raise_for_status()


def create_digest_delivery_attempt(attempt_id, digest_url, subscribers, messages_total):
    if not SUPABASE_URL or not SUPABASE_SECRET_KEY:
        raise RuntimeError("Supabase credentials are not configured")

    now = datetime.now(timezone.utc).isoformat()
    rows = [
        {
            "attempt_id": attempt_id,
            "digest_url": digest_url,
            "telegram_id": subscriber["telegram_id"],
            "username": subscriber.get("username"),
            "first_name": subscriber.get("first_name"),
            "status": "pending",
            "messages_total": messages_total,
            "started_at": now,
        }
        for subscriber in subscribers
    ]
    response = requests.post(
        f"{SUPABASE_URL}/rest/v1/digest_deliveries",
        headers={
            "apikey": SUPABASE_SECRET_KEY,
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        },
        json=rows,
        timeout=30,
    )
    response.raise_for_status()


def update_digest_delivery(
    attempt_id,
    telegram_id,
    *,
    status,
    messages_sent,
    error_code=None,
    poster_status="not_requested",
    poster_error_code=None,
):
    if not SUPABASE_URL or not SUPABASE_SECRET_KEY:
        raise RuntimeError("Supabase credentials are not configured")

    response = requests.patch(
        f"{SUPABASE_URL}/rest/v1/digest_deliveries",
        params={
            "attempt_id": f"eq.{attempt_id}",
            "telegram_id": f"eq.{telegram_id}",
        },
        headers={
            "apikey": SUPABASE_SECRET_KEY,
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        },
        json={
            "status": status,
            "messages_sent": messages_sent,
            "error_code": error_code,
            "poster_status": poster_status,
            "poster_error_code": poster_error_code,
            "completed_at": datetime.now(timezone.utc).isoformat(),
        },
        timeout=15,
    )
    response.raise_for_status()


def _record_delivery_error(telegram_id, error):
    status, error_code = classify_delivery_error(error)
    try:
        update_subscriber_delivery_status(telegram_id, status, error_code)
    except Exception as status_error:
        print(
            "Could not save subscriber delivery status "
            f"({type(status_error).__name__})"
        )


def send_telegram_message(text, films=None, digest_url=None):
    if not TOKEN:
        raise ValueError("Не найден TELEGRAM_BOT_TOKEN")

    subscribers = get_active_subscribers()

    if not subscribers:
        print("Активных подписчиков пока нет.")
        return

    messages = split_message(text)

    attempt_id = str(uuid4())
    try:
        create_digest_delivery_attempt(
            attempt_id, digest_url or "unknown", subscribers, len(messages)
        )
    except Exception as error:
        print(
            "Could not create digest delivery journal "
            f"({type(error).__name__}); continuing with delivery"
        )
        attempt_id = None

    successful = 0
    failed = 0

    print(f"Активных подписчиков: {len(subscribers)}")

    for subscriber in subscribers:
        telegram_id = subscriber["telegram_id"]
        messages_sent = 0
        poster_status = "not_requested"
        poster_error_code = None
        try:
            if films:
                try:
                    poster_sent = send_poster_album(telegram_id, films)
                    poster_status = "sent" if poster_sent else "not_available"
                except Exception as error:
                    poster_status = "failed"
                    _, poster_error_code = classify_delivery_error(error)
                    print(
                        "Poster album failed; continuing with digest "
                        f"({type(error).__name__})"
                    )

            for message in messages:
                send_one_message(telegram_id, message)
                messages_sent += 1
                time.sleep(0.05)

            successful += 1
            if attempt_id:
                try:
                    update_digest_delivery(
                        attempt_id,
                        telegram_id,
                        status="delivered",
                        messages_sent=messages_sent,
                        poster_status=poster_status,
                        poster_error_code=poster_error_code,
                    )
                except Exception as error:
                    print(
                        "Could not update digest delivery journal "
                        f"({type(error).__name__})"
                    )
            try:
                clear_transient_delivery_error(telegram_id)
            except Exception as error:
                print(
                    "Could not clear subscriber delivery status "
                    f"({type(error).__name__})"
                )

        except Exception as error:
            failed += 1
            _record_delivery_error(telegram_id, error)
            status, error_code = classify_delivery_error(error)
            if attempt_id:
                try:
                    update_digest_delivery(
                        attempt_id,
                        telegram_id,
                        status="failed",
                        messages_sent=messages_sent,
                        error_code=error_code,
                        poster_status=poster_status,
                        poster_error_code=poster_error_code,
                    )
                except Exception as journal_error:
                    print(
                        "Could not update digest delivery journal "
                        f"({type(journal_error).__name__})"
                    )
            print(f"Digest delivery failed for one subscriber ({status})")

        time.sleep(0.05)

    print(f"Успешно: {successful}")
    print(f"Ошибок: {failed}")

    if failed:
        raise RuntimeError(
            f"Не удалось отправить дайджест {failed} подписчикам"
        )
