
#!/usr/bin/env python3
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

THRESHOLD = int(os.getenv("THRESHOLD_TOMAN", "1000"))
WINDOW_MIN = int(os.getenv("WINDOW_MINUTES", "60"))
COOLDOWN_MIN = int(os.getenv("COOLDOWN_MINUTES", "60"))
STATE_FILE = "state.json"

SOURCES = [
    {
        "name": "الان‌چند",
        "url": "https://alanchand.com/currencies-price/aud",
        "tz": "Asia/Tehran",
        "start": 9,
        "end": 21,
        "prices": {
            "alanchand_sell": ("فروش", "قیمت فروش دلار استرالیا"),
            "alanchand_buy": ("خرید", "قیمت خرید دلار استرالیا"),
        },
    },
    {
        "name": "نئواکس",
        "url": "https://www.neoex.com.au/aud-price/IRR",
        "tz": "Australia/Sydney",
        "start": 8,
        "end": 20,
        "prices": {
            "neoex_buy": ("خرید", "قیمت خرید دلار استرالیا"),
            "neoex_sell": ("فروش", "قیمت فروش دلار استرالیا"),
        },
    },
]

TO_EN = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789"
)
FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa(n):
    return f"{n:,}".translate(FA_DIGITS)


def fetch(url):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 Chrome/124.0 Safari/537.36",
            "Accept-Language": "fa,en;q=0.8",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception:
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))


def page_text(raw):
    raw = re.sub(
        r"(?is)<(script|style|noscript)[^>]*>.*?</\1>",
        " ", raw
    )
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    txt = html.unescape(raw).translate(TO_EN)
    txt = txt.replace("‌", " ").replace("٬", ",")
    return re.sub(r"\s+", " ", txt)


def find_price(text, label):
    pattern = re.escape(label) + r"\D{0,250}?(\d[\d,]{4,})"
    for m in re.finditer(pattern, text):
        value = int(m.group(1).replace(",", ""))
        if 20_000 <= value <= 2_000_000:
            return value
    raise RuntimeError(f"Price not found: {label}")


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def send_telegram(message):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]

    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": message,
    }).encode()

    url = f"https://api.telegram.org/bot{token}/sendMessage"

    with urllib.request.urlopen(url, data=data, timeout=30) as r:
        result = json.loads(r.read())
        if not result.get("ok"):
            raise RuntimeError("Telegram send failed")


def check_series(state, key, price, now):
    s = state.setdefault(
        key, {"history": [], "last_alert_ts": 0}
    )

    history = [
        item for item in s["history"]
        if now - item[0] <= 180 * 60
    ]

    window = [
        p for ts, p in history
        if now - ts <= WINDOW_MIN * 60 + 300
    ]

    window.append(price)

    change = price - window[0]
    swing = max(window) - min(window)

    history.append([now, price])
    s["history"] = history

    return change, swing, min(window), max(window), len(window)


def main():
    now = int(time.time())
    test = os.getenv("TEST_MESSAGE") == "1"

    state = load_state()
    alerts = []
    test_lines = []
    errors = []

    for src in SOURCES:
        local = datetime.now(ZoneInfo(src["tz"]))

        if not test and not (
            src["start"] <= local.hour < src["end"]
        ):
            print(f"Outside hours: {src['name']}")
            continue

        try:
            text = page_text(fetch(src["url"]))
        except Exception as e:
            errors.append(f"{src['name']}: {e}")
            continue

        for key, (side, label) in src["prices"].items():
            try:
                price = find_price(text, label)
            except Exception as e:
                errors.append(f"{src['name']} {side}: {e}")
                continue

            if test:
                test_lines.append(
                    f"{src['name']} {side}: {fa(price)} تومان"
                )
                continue

            change, swing, low, high, count = check_series(
                state, key, price, now
            )

            s = state[key]

            sharp = (
                abs(change) >= THRESHOLD
                or swing >= THRESHOLD
            )

            cooled = (
                now - s.get("last_alert_ts", 0)
                >= COOLDOWN_MIN * 60
            )

            if sharp and cooled and count > 1:
                if abs(change) >= THRESHOLD:
                    direction = (
                        "↑ گران شد" if change > 0
                        else "↓ ارزان شد"
                    )
                    move = f"{fa(abs(change))} تومان {direction}"
                else:
                    move = (
                        f"{fa(swing)} تومان نوسان "
                        f"(بین {fa(low)} و {fa(high)})"
                    )

                alerts.append(
                    f"• {src['name']} – {side}: {move}\n"
                    f"  الان: {fa(price)} تومان\n"
                    f"  {src['url']}"
                )

                s["last_alert_ts"] = now

    if test:
        if not test_lines:
            errors.append("هیچ قیمتی استخراج نشد.")

        message = (
            "✅ تست هشدار دلار استرالیا\n"
            + "\n".join(test_lines)
        )

        if errors:
            message += "\n⚠️ خطا:\n" + "\n".join(errors)

        send_telegram(message)
        print(message)
        sys.exit(1 if errors else 0)

    save_state(state)

    if alerts:
        tehran = datetime.now(
            ZoneInfo("Asia/Tehran")
        ).strftime("%H:%M")

        sydney = datetime.now(
            ZoneInfo("Australia/Sydney")
        ).strftime("%H:%M")

        message = (
            "⚠️ نوسان شدید دلار استرالیا\n"
            + "\n".join(alerts)
            + f"\nساعت تهران: {tehran}"
            + f"\nساعت سیدنی: {sydney}"
        )

        send_telegram(message)
        print("ALERT SENT")
    else:
        print("No alert.")

    if errors:
        print("ERRORS:", errors, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
