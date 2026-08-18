import os
import json
import re
import time
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import urljoin, urlsplit, urlunsplit

import feedparser
import requests
from bs4 import BeautifulSoup


BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()

SEEN_FILE = "seen.json"

MAX_NEW_PER_RUN = 25
MAX_ITEMS_PER_SOURCE = 60
RSS_MAX_AGE_DAYS = 45
REQUEST_TIMEOUT = 35


HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0 Safari/537.36 OpportunityHunter/1.0"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


RSS_SOURCES = [
    {
        "name": "Opportunity Desk",
        "url": "https://opportunitydesk.org/feed/",
    },
    {
        "name": "Opportunities for Africans",
        "url": "https://www.opportunitiesforafricans.com/feed/",
    },
]


HTML_SOURCES = [
    {
        "name": "Youth Opportunities",
        "url": "https://www.youthop.com/browse",
        "same_domain_only": True,
    },
    {
        "name": "SALTO-YOUTH",
        "url": "https://www.salto-youth.net/tools/european-training-calendar/browse",
        "same_domain_only": True,
    },
    {
        "name": "European Youth Portal",
        "url": "https://youth.europa.eu/search_en",
        "same_domain_only": True,
    },
]


STRONG_KEYWORDS = [
    "fully funded",
    "full scholarship",
    "partially funded",
    "travel grant",
    "travel reimbursement",
    "travel reimbursed",
    "accommodation covered",
    "accommodation and food",
    "all costs covered",
    "all costs will be covered",
    "stipend",
    "scholarship",
    "fellowship",
    "volunteer",
    "volunteering",
    "erasmus",
    "solidarity corps",
    "youth exchange",
    "training course",
    "grant",
]


GENERAL_KEYWORDS = [
    "conference",
    "summit",
    "forum",
    "internship",
    "traineeship",
    "residency",
    "award",
    "competition",
    "challenge",
    "leadership",
    "youth",
    "exchange",
    "research",
    "programme",
    "program",
    "academy",
    "school",
    "delegation",
    "call for applications",
    "call for participants",
]


FUNDING_KEYWORDS = [
    "fully funded",
    "full scholarship",
    "partially funded",
    "travel grant",
    "travel reimbursement",
    "travel reimbursed",
    "accommodation covered",
    "accommodation and food",
    "all costs covered",
    "all costs will be covered",
    "stipend",
    "grant",
    "scholarship",
    "fellowship",
]


BAD_TITLE_TEXT = {
    "home",
    "about",
    "contact",
    "login",
    "register",
    "read more",
    "learn more",
    "apply",
    "apply now",
    "next",
    "previous",
    "subscribe",
    "newsletter",
    "all opportunities",
    "view all",
    "search",
}


MONTH_PATTERN = (
    r"(?:January|February|March|April|May|June|July|August|"
    r"September|October|November|December)"
)


def normalize_space(text):
    return re.sub(
        r"\s+",
        " ",
        unescape(text or ""),
    ).strip()


def canonical_url(url):
    parts = urlsplit(url)

    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()

    path = re.sub(
        r"/+$",
        "",
        parts.path,
    ) or "/"

    return urlunsplit(
        (
            scheme,
            netloc,
            path,
            "",
            "",
        )
    )


def load_seen():
    try:
        with open(
            SEEN_FILE,
            "r",
            encoding="utf-8",
        ) as f:

            data = json.load(f)

        if isinstance(data, list):
            return set(
                str(x)
                for x in data
            )

    except (
        FileNotFoundError,
        json.JSONDecodeError,
    ):
        pass

    return set()


def save_seen(seen):
    with open(
        SEEN_FILE,
        "w",
        encoding="utf-8",
    ) as f:

        json.dump(
            sorted(seen),
            f,
            ensure_ascii=False,
            indent=2,
        )


def strip_html(html):
    soup = BeautifulSoup(
        html or "",
        "html.parser",
    )

    return normalize_space(
        soup.get_text(
            " ",
            strip=True,
        )
    )


def is_recent_feed_entry(entry):

    parsed = (
        entry.get("published_parsed")
        or entry.get("updated_parsed")
        or entry.get("created_parsed")
    )

    if not parsed:
        return True

    try:

        published = datetime(
            *parsed[:6],
            tzinfo=timezone.utc,
        )

    except Exception:
        return True

    minimum_date = (
        datetime.now(timezone.utc)
        - timedelta(days=RSS_MAX_AGE_DAYS)
    )

    return published >= minimum_date


def extract_deadline(text):

    text = normalize_space(text)

    patterns = [

        rf"Application deadline"
        rf"(?:\s*\([^)]*\))?"
        rf"\s*:?\s*"
        rf"({MONTH_PATTERN}\s+\d{{1,2}}"
        rf"(?:st|nd|rd|th)?"
        rf"(?:,)?\s+\d{{4}})",

        rf"Application Deadline"
        rf"\s*:?\s*"
        rf"({MONTH_PATTERN}\s+\d{{1,2}}"
        rf"(?:st|nd|rd|th)?"
        rf"(?:,)?\s+\d{{4}})",

        rf"Deadline\s*:?\s*"
        rf"({MONTH_PATTERN}\s+\d{{1,2}}"
        rf"(?:st|nd|rd|th)?"
        rf"(?:,)?\s+\d{{4}})",

        rf"Apply by\s+"
        rf"(\d{{1,2}}\s+"
        rf"{MONTH_PATTERN}\s+\d{{4}})",

        r"Application deadline"
        r"(?:\s*\([^)]*\))?"
        r"\s*:?\s*"
        r"(\d{1,2}[./-]\d{1,2}[./-]\d{4})",
    ]

    for pattern in patterns:

        match = re.search(
            pattern,
            text,
            flags=re.IGNORECASE,
        )

        if match:

            return normalize_space(
                match.group(1)
            )

    if re.search(
        r"\bongoing\b|"
        r"\bon going\b|"
        r"no application deadline",
        text,
        re.I,
    ):

        return "Ongoing / no fixed deadline"

    return ""


def funding_label(text, source_name):

    text = text.lower()

    if (
        "fully funded" in text
        or "full scholarship" in text
    ):

        return "🟢 ممولة بالكامل"

    if "partially funded" in text:

        return "🟡 ممولة جزئياً"

    if (
        "all costs covered" in text
        or "all costs will be covered" in text
        or (
            "travel" in text
            and "accommodation" in text
            and (
                "covered" in text
                or "reimburse" in text
            )
        )
    ):

        return "🟢 التكاليف الأساسية مغطاة"

    if (
        "travel grant" in text
        or "travel reimbursement" in text
        or "travel reimbursed" in text
    ):

        return "✈️ دعم/تعويض السفر"

    if "scholarship" in text:

        return "🎓 منحة دراسية"

    if (
        "grant" in text
        or "stipend" in text
    ):

        return "💰 منحة/دعم مالي"

    if "fellowship" in text:

        return (
            "🌍 Fellowship — "
            "تحقق من تفاصيل التمويل"
        )

    if (
        "salto-youth"
        in source_name.lower()
    ):

        return (
            "🟣 Erasmus+/SALTO — "
            "راجع قسم Costs"
        )

    if (
        "volunteer" in text
        or "volunteering" in text
        or "solidarity corps" in text
    ):

        return (
            "🤝 تطوع — "
            "تحقق من التغطية"
        )

    return (
        "⚪ التمويل غير واضح "
        "من صفحة القائمة"
    )


def morocco_label(text):

    text = text.lower()

    if (
        "morocco" in text
        or "moroccan" in text
    ):

        return (
            "🇲🇦 المغرب مذكور "
            "في التفاصيل"
        )

    if (
        "other countries in the world"
        in text
        or "worldwide" in text
        or "all nationalities" in text
        or "global opportunity" in text
    ):

        return (
            "🌍 قد تكون مفتوحة دولياً — "
            "تحقق من الأهلية"
        )

    return (
        "❔ الأهلية للمغاربة "
        "غير مؤكدة"
    )


def score_item(
    title,
    context,
    source,
):

    text = (
        f"{title} {context}"
    ).lower()

    score = 0

    for keyword in STRONG_KEYWORDS:

        if keyword in text:
            score += 7

    for keyword in GENERAL_KEYWORDS:

        if keyword in text:
            score += 2

    if (
        "fully funded" in text
        or "full scholarship" in text
    ):

        score += 18

    if "partially funded" in text:

        score += 10

    if (
        "morocco" in text
        or "moroccan" in text
    ):

        score += 12

    if (
        "worldwide" in text
        or "all nationalities" in text
    ):

        score += 5

    if source == "SALTO-YOUTH":
        score += 5

    if source == "European Youth Portal":
        score += 4

    return score


def is_interesting(
    title,
    context,
    source,
):

    title = normalize_space(title)
    title_lower = title.lower()

    if len(title) < 8:
        return False

    if title_lower in BAD_TITLE_TEXT:
        return False

    if title_lower.startswith(
        (
            "privacy",
            "terms",
            "cookie",
        )
    ):
        return False

    text = (
        f"{title} {context}"
    ).lower()

    has_strong = any(
        keyword in text
        for keyword in STRONG_KEYWORDS
    )

    has_general = any(
        keyword in text
        for keyword in GENERAL_KEYWORDS
    )

    if source in {
        "SALTO-YOUTH",
        "European Youth Portal",
    }:

        return (
            has_strong
            or has_general
        )

    return (
        has_strong
        or (
            has_general
            and any(
                keyword in text
                for keyword in FUNDING_KEYWORDS
            )
        )
    )


def best_context(link):

    title = normalize_space(
        link.get_text(
            " ",
            strip=True,
        )
    )

    for parent in list(
        link.parents
    )[:6]:

        if not getattr(
            parent,
            "get_text",
            None,
        ):
            continue

        text = normalize_space(
            parent.get_text(
                " ",
                strip=True,
            )
        )

        if (
            len(text)
            < len(title) + 10
        ):
            continue

        if len(text) <= 1600:
            return text

    return title


def scrape_rss_source(source):

    items = []

    response = requests.get(
        source["url"],
        headers=HEADERS,
        timeout=REQUEST_TIMEOUT,
    )

    response.raise_for_status()

    feed = feedparser.parse(
        response.content
    )

    for entry in feed.entries[
        :MAX_ITEMS_PER_SOURCE
    ]:

        if not is_recent_feed_entry(
            entry
        ):
            continue

        title = normalize_space(
            entry.get(
                "title",
                "",
            )
        )

        url = normalize_space(
            entry.get(
                "link",
                "",
            )
        )

        content = ""

        if entry.get("content"):

            content = entry.get(
                "content",
                [{}],
            )[0].get(
                "value",
                "",
            )

        summary = strip_html(
            entry.get(
                "summary",
                "",
            )
            or entry.get(
                "description",
                "",
            )
            or content
        )

        if (
            not title
            or not url
        ):
            continue

        if not is_interesting(
            title,
            summary,
            source["name"],
        ):
            continue

        url = canonical_url(url)

        context = summary[:1800]

        items.append(
            {
                "title": title,
                "url": url,
                "source": source["name"],
                "context": context,
                "deadline": extract_deadline(
                    context
                ),
            }
        )

    return items


def scrape_html_source(source):

    items = []

    response = requests.get(
        source["url"],
        headers=HEADERS,
        timeout=REQUEST_TIMEOUT,
    )

    response.raise_for_status()

    soup = BeautifulSoup(
        response.text,
        "html.parser",
    )

    base_domain = urlsplit(
        source["url"]
    ).netloc.lower()

    used = set()

    for link in soup.find_all(
        "a",
        href=True,
    ):

        title = normalize_space(
            link.get_text(
                " ",
                strip=True,
            )
        )

        href = normalize_space(
            link.get(
                "href",
                "",
            )
        )

        if (
            not title
            or not href
        ):
            continue

        url = urljoin(
            source["url"],
            href,
        )

        if not url.startswith(
            (
                "http://",
                "https://",
            )
        ):
            continue

        if source.get(
            "same_domain_only"
        ):

            if (
                urlsplit(url)
                .netloc
                .lower()
                != base_domain
            ):
                continue

        url = canonical_url(url)

        if url in used:
            continue

        context = best_context(link)

        if not is_interesting(
            title,
            context,
            source["name"],
        ):
            continue

        used.add(url)

        items.append(
            {
                "title": title,
                "url": url,
                "source": source["name"],
                "context": context[:1800],
                "deadline": extract_deadline(
                    context
                ),
            }
        )

        if (
            len(items)
            >= MAX_ITEMS_PER_SOURCE
        ):
            break

    return items


def enrich_item(item):

    text = (
        f"{item['title']} "
        f"{item['context']}"
    )

    item["funding"] = funding_label(
        text,
        item["source"],
    )

    item["morocco"] = morocco_label(
        text
    )

    item["score"] = score_item(
        item["title"],
        item["context"],
        item["source"],
    )

    return item


def deduplicate(items):

    by_url = {}

    for item in items:

        old = by_url.get(
            item["url"]
        )

        if (
            old is None
            or item["score"]
            > old["score"]
        ):

            by_url[
                item["url"]
            ] = item

    by_title = {}

    for item in by_url.values():

        key = re.sub(
            r"[^a-z0-9]+",
            " ",
            item["title"].lower(),
        ).strip()

        old = by_title.get(key)

        if (
            old is None
            or item["score"]
            > old["score"]
        ):

            by_title[key] = item

    return list(
        by_title.values()
    )


def telegram_request(
    method,
    data,
):

    url = (
        "https://api.telegram.org/"
        f"bot{BOT_TOKEN}/"
        f"{method}"
    )

    response = requests.post(
        url,
        data=data,
        timeout=REQUEST_TIMEOUT,
    )

    if not response.ok:

        print(
            "Telegram status:",
            response.status_code,
        )

        print(
            "Telegram response:",
            response.text,
        )

    response.raise_for_status()

    return response.json()


def send_telegram(text):

    if len(text) > 4000:

        text = (
            text[:3950]
            + "\n\n…"
        )

    telegram_request(
        "sendMessage",
        {
            "chat_id": CHAT_ID,
            "text": text,
            "disable_web_page_preview": False,
        },
    )


def format_item(
    item,
    index,
):

    deadline = (
        item.get("deadline")
        or "غير مستخرج تلقائياً"
    )

    return (
        f"🚀 فرصة جديدة #{index}\n\n"
        f"📌 {item['title']}\n\n"
        f"💶 التمويل: "
        f"{item['funding']}\n"
        f"{item['morocco']}\n"
        f"📅 آخر أجل: "
        f"{deadline}\n"
        f"⭐ الأولوية: "
        f"{item['score']}\n"
        f"🌐 المصدر: "
        f"{item['source']}\n\n"
        f"🔗 {item['url']}"
    )


def verify_telegram():

    url = (
        "https://api.telegram.org/"
        f"bot{BOT_TOKEN}/getMe"
    )

    response = requests.get(
        url,
        timeout=REQUEST_TIMEOUT,
    )

    response.raise_for_status()


def main():

    print(
        "Starting Opportunity Hunter..."
    )

    verify_telegram()

    seen = load_seen()

    all_items = []

    source_errors = []

    checked_sources = 0

    for source in RSS_SOURCES:

        checked_sources += 1

        try:

            print(
                f"Checking RSS: "
                f"{source['name']}"
            )

            items = scrape_rss_source(
                source
            )

            print(
                f"Found "
                f"{len(items)} "
                f"relevant items"
            )

            all_items.extend(items)

        except Exception as exc:

            message = (
                f"{source['name']}: "
                f"{type(exc).__name__}: "
                f"{exc}"
            )

            print(
                "ERROR:",
                message,
            )

            source_errors.append(
                message
            )

    for source in HTML_SOURCES:

        checked_sources += 1

        try:

            print(
                f"Checking HTML: "
                f"{source['name']}"
            )

            items = scrape_html_source(
                source
            )

            print(
                f"Found "
                f"{len(items)} "
                f"relevant items"
            )

            all_items.extend(items)

        except Exception as exc:

            message = (
                f"{source['name']}: "
                f"{type(exc).__name__}: "
                f"{exc}"
            )

            print(
                "ERROR:",
                message,
            )

            source_errors.append(
                message
            )

    enriched = [
        enrich_item(item)
        for item in all_items
    ]

    unique_items = deduplicate(
        enriched
    )

    new_items = [
        item
        for item in unique_items
        if item["url"] not in seen
    ]

    new_items.sort(
        key=lambda item: (
            item["score"],
            item["source"],
            item["title"],
        ),
        reverse=True,
    )

    today = datetime.now().strftime(
        "%Y-%m-%d"
    )

    print(
        "Unique relevant items:",
        len(unique_items),
    )

    print(
        "New items:",
        len(new_items),
    )

    if not new_items:

        message = (
            f"🔎 Opportunity Hunter "
            f"— {today}\n\n"
            f"ما لقيتش فرص جديدة اليوم.\n"
            f"🌐 المصادر المفحوصة: "
            f"{checked_sources}\n"
            f"⚠️ مصادر فيها مشكل: "
            f"{len(source_errors)}"
        )

        send_telegram(message)

        return

    to_send = new_items[
        :MAX_NEW_PER_RUN
    ]

    header = (
        f"🌍 Opportunity Hunter "
        f"— {today}\n\n"
        f"لقيت {len(new_items)} "
        f"فرصة جديدة.\n"
        f"غادي نصيفط دابا "
        f"{len(to_send)} "
        f"فرصة بالأولوية.\n"
        f"🌐 المصادر المفحوصة: "
        f"{checked_sources}\n"
        f"⚠️ مصادر فيها مشكل: "
        f"{len(source_errors)}"
    )

    send_telegram(header)

    sent_count = 0

    for index, item in enumerate(
        to_send,
        start=1,
    ):

        try:

            send_telegram(
                format_item(
                    item,
                    index,
                )
            )

            seen.add(
                item["url"]
            )

            sent_count += 1

            time.sleep(0.4)

        except Exception as exc:

            print(
                "Telegram send failed:",
                item["url"],
                type(exc).__name__,
                exc,
            )

    save_seen(seen)

    send_telegram(
        "✅ سالا تحديث اليوم.\n\n"
        f"📨 تصيفطات: "
        f"{sent_count}\n"
        f"🆕 لقا البوت: "
        f"{len(new_items)}\n"
        f"💾 الروابط المحفوظة: "
        f"{len(seen)}"
    )

    if source_errors:

        print(
            "\nSource errors:"
        )

        for error in source_errors:

            print(
                " -",
                error,
            )


if __name__ == "__main__":
    main()
