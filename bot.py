
import os, json, re, time, hashlib
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import feedparser
import requests
from bs4 import BeautifulSoup
from dateutil import parser as dateparser

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()
TZ = ZoneInfo("Africa/Casablanca")
SEEN_FILE = "seen.json"
TIMEOUT = 35
MAX_AGE_DAYS = 21
MAX_PER_SOURCE = 35
MAX_SEND = 100

HEADERS = {
    "User-Agent": "Mozilla/5.0 OpportunityHunter/3.0",
    "Accept-Language": "en-US,en;q=0.9,fr;q=0.7",
}

RSS_SOURCES = [
    ("Opportunity Desk", "https://opportunitydesk.org/feed/"),
    ("Opportunities for Africans", "https://www.opportunitiesforafricans.com/feed/"),
]

HTML_SOURCES = [
    ("Youth Opportunities", "https://www.youthop.com/browse"),
    ("SALTO-YOUTH", "https://www.salto-youth.net/tools/european-training-calendar/browse/"),
]

KEYWORDS = [
    "fully funded", "partially funded", "scholarship", "fellowship",
    "volunteer", "volunteering", "erasmus", "solidarity corps",
    "youth exchange", "training course", "travel grant", "grant",
    "stipend", "internship", "traineeship", "summit", "conference",
    "forum", "residency", "call for applications", "call for participants",
]

CLOSED = [
    "applications are closed", "application is closed", "applications closed",
    "deadline has passed", "no longer accepting applications",
]

SECTION_WORDS = {
    "funding": ["funding", "financial support", "benefits", "what is covered", "costs", "grant"],
    "eligibility": ["eligibility", "who can apply", "requirements", "eligible applicants"],
    "apply": ["how to apply", "application process", "application procedure", "how to submit"],
    "documents": ["required documents", "documents required", "supporting documents"],
    "selection": ["selection process", "selection criteria", "evaluation criteria", "assessment"],
}

DATE_PATTERNS = [
    r"(?:deadline|application deadline|apply by|closing date)\s*[:\-]?\s*([A-Za-z]{3,9}\s+\d{1,2}(?:st|nd|rd|th)?(?:,\s*|\s+)\d{4})",
    r"(?:deadline|application deadline|apply by|closing date)\s*[:\-]?\s*(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})",
    r"(?:deadline|application deadline|apply by|closing date)\s*[:\-]?\s*(\d{1,2}[./-]\d{1,2}[./-]\d{4})",
]

PUBLISHED_PATTERNS = [
    r"(?:published|posted|date posted|publication date)\s*[:\-]?\s*([A-Za-z]{3,9}\s+\d{1,2}(?:,\s*|\s+)\d{4})",
    r"(?:published|posted|date posted|publication date)\s*[:\-]?\s*(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})",
]


def now():
    return datetime.now(TZ)


def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def canon(url):
    p = urlsplit(url)
    path = re.sub(r"/+$", "", p.path) or "/"
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, "", ""))


def title_hash(title):
    t = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
    return hashlib.sha256(t.encode()).hexdigest()


def load_seen():
    try:
        data = json.load(open(SEEN_FILE, encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return set()

    seen = set()
    for x in data if isinstance(data, list) else []:
        x = str(x).strip()
        if x.startswith(("http://", "https://")):
            x = "url:" + canon(x)
        seen.add(x)
    return seen


def save_seen(seen):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(seen), f, ensure_ascii=False, indent=2)


def was_seen(seen, item):
    return (
        "url:" + canon(item["url"]) in seen
        or "title:" + title_hash(item["title"]) in seen
    )


def mark_seen(seen, item):
    seen.add("url:" + canon(item["url"]))
    seen.add("title:" + title_hash(item["title"]))


def parse_date(raw):
    raw = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", raw or "", flags=re.I)
    try:
        dt = dateparser.parse(raw, fuzzy=True)
        if dt and dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt.astimezone(TZ) if dt else None
    except Exception:
        return None


def find_date(text, patterns):
    for p in patterns:
        m = re.search(p, text, re.I)
        if m:
            raw = clean(m.group(1))
            return raw, parse_date(raw)
    return "", None


def extract_section(soup, words, limit=700):
    for h in soup.find_all(["h2", "h3", "h4", "h5", "strong", "b"]):
        heading = clean(h.get_text(" ", strip=True)).lower()
        if not any(w in heading for w in words):
            continue

        parts = []
        for node in h.find_all_next():
            if node.name in ["h2", "h3", "h4", "h5"] and parts:
                break
            if node.name not in ["p", "li"]:
                continue
            text = clean(node.get_text(" ", strip=True))
            if text and text not in parts:
                parts.append(text)
            if len(" ".join(parts)) >= limit:
                break
        if parts:
            return clean(" ".join(parts))[:limit]
    return ""


def apply_link(soup, page_url):
    best = (0, page_url)
    for a in soup.find_all("a", href=True):
        label = clean(a.get_text(" ", strip=True)).lower()
        href = urljoin(page_url, a["href"])
        if not href.startswith(("http://", "https://")):
            continue
        score = 10 if "apply now" in label else 7 if "apply" in label else 0
        if any(x in href.lower() for x in ["apply", "application", "register", "form"]):
            score += 3
        if score > best[0]:
            best = (score, href)
    return canon(best[1])


def funding_label(text):
    t = text.lower()
    if "fully funded" in t or "all expenses covered" in t or "all costs covered" in t:
        return "🟢 ممولة بالكامل"
    if "partially funded" in t:
        return "🟡 ممولة جزئياً"
    if "travel grant" in t or "travel reimbursement" in t:
        return "✈️ السفر مدعوم/معوّض"
    if "scholarship" in t:
        return "🎓 منحة"
    if "stipend" in t or re.search(r"\bgrant\b", t):
        return "💰 Grant / دعم مالي"
    if "volunteer" in t or "solidarity corps" in t:
        return "🤝 تطوع مدعوم — راجع التفاصيل"
    return "⚪ التمويل غير واضح من المصدر"


def morocco_status(text):
    t = text.lower()
    if "morocco" in t or "moroccan" in t:
        return "✅ المغرب مذكور ضمن الأهلية"
    if any(x in t for x in ["all nationalities", "worldwide", "international applicants", "open to all countries"]):
        return "🌍 مفتوحة دولياً غالباً — تحقق من شرط المغرب"
    return "❔ أهلية المغرب غير واضحة"


def score(item):
    t = item["text"].lower()
    s = 0
    if "fully funded" in t or "all expenses covered" in t: s += 35
    elif "partially funded" in t: s += 22
    if "morocco" in t or "moroccan" in t: s += 20
    elif any(x in t for x in ["all nationalities", "worldwide", "international applicants"]): s += 10
    if any(x in t for x in ["travel grant", "travel reimbursement", "airfare", "flight"]): s += 10
    if "accommodation" in t: s += 8
    if "meals" in t or "food" in t: s += 5
    if "stipend" in t or "pocket money" in t: s += 7
    if item["deadline_dt"]: s += 5
    return min(s, 100)


def fetch_detail(item):
    r = requests.get(item["url"], headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    text = clean(soup.get_text(" ", strip=True))[:22000]
    deadline, deadline_dt = find_date(text, DATE_PATTERNS)
    published, published_dt = find_date(text, PUBLISHED_PATTERNS)

    item.update({
        "text": clean(item.get("context", "") + " " + text),
        "deadline": deadline,
        "deadline_dt": deadline_dt,
        "published": item.get("published") or published,
        "published_dt": item.get("published_dt") or published_dt,
        "funding_details": extract_section(soup, SECTION_WORDS["funding"]),
        "eligibility": extract_section(soup, SECTION_WORDS["eligibility"]),
        "how_apply": extract_section(soup, SECTION_WORDS["apply"]),
        "documents": extract_section(soup, SECTION_WORDS["documents"]),
        "selection": extract_section(soup, SECTION_WORDS["selection"]),
        "apply_url": apply_link(soup, item["url"]),
    })
    return item


def valid_new_opportunity(item):
    t = item["text"].lower()

    if not any(k in t for k in KEYWORDS):
        return False
    if any(x in t for x in CLOSED):
        return False
    if item["deadline_dt"] and item["deadline_dt"].date() < now().date():
        return False

    pub = item.get("published_dt")
    if pub and pub < now() - timedelta(days=MAX_AGE_DAYS):
        return False

    # If publication date is unknown, only keep pages that look current.
    if not pub:
        if str(now().year) not in t and str(now().year + 1) not in t:
            return False

    return True


def scrape_rss(name, url):
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    feed = feedparser.parse(r.content)
    out = []

    for e in feed.entries[:MAX_PER_SOURCE]:
        title, link = clean(e.get("title")), clean(e.get("link"))
        if not title or not link:
            continue

        parsed = e.get("published_parsed") or e.get("updated_parsed")
        pub_dt = datetime(*parsed[:6], tzinfo=timezone.utc).astimezone(TZ) if parsed else None

        summary = BeautifulSoup(
            e.get("summary", "") or e.get("description", ""), "html.parser"
        ).get_text(" ", strip=True)

        out.append({
            "title": title, "url": canon(link), "source": name,
            "context": clean(summary), "published": pub_dt.strftime("%Y-%m-%d") if pub_dt else "",
            "published_dt": pub_dt,
        })
    return out


def scrape_html(name, url):
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    domain = urlsplit(url).netloc.lower()
    out, used = [], set()

    for a in soup.find_all("a", href=True):
        title = clean(a.get_text(" ", strip=True))
        link = canon(urljoin(url, a["href"]))
        context = clean(a.parent.get_text(" ", strip=True) if a.parent else title)

        if len(title) < 10 or urlsplit(link).netloc.lower() != domain or link in used:
            continue
        if not any(k in (title + " " + context).lower() for k in KEYWORDS):
            continue

        used.add(link)
        out.append({
            "title": title, "url": link, "source": name, "context": context[:1500],
            "published": "", "published_dt": None,
        })
        if len(out) >= MAX_PER_SOURCE:
            break
    return out


def short(text, n=600):
    text = clean(text)
    return "غير واضح من المصدر" if not text else text if len(text) <= n else text[:n-1] + "…"


def send(text):
    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": text[:4090], "disable_web_page_preview": False},
        timeout=TIMEOUT,
    )
    if not r.ok:
        print(r.status_code, r.text)
    r.raise_for_status()


def format_item(item, i):
    return (
        f"🚀 فرصة جديدة #{i}\n\n"
        f"📌 {item['title']}\n"
        f"⭐ Match: {item['score']}/100\n"
        f"🌐 المصدر: {item['source']}\n"
        f"🆕 تاريخ النشر: {item['published'] or 'غير واضح'}\n"
        f"📅 آخر أجل: {item['deadline'] or 'غير واضح'}\n\n"
        f"💶 التمويل: {funding_label(item['text'])}\n"
        f"{morocco_status(item['text'])}\n\n"
        f"💰 شنو كيغطي التمويل؟\n{short(item['funding_details'])}\n\n"
        f"👤 شكون يقدر يدفع؟\n{short(item['eligibility'])}\n\n"
        f"📝 كيفاش تدفع؟\n{short(item['how_apply'])}\n\n"
        f"📎 الوثائق المطلوبة:\n{short(item['documents'])}\n\n"
        f"🎯 كيفاش كيتم الاختيار/الحصول على التمويل؟\n{short(item['selection'])}\n\n"
        f"🔗 رابط التقديم:\n{item['apply_url']}\n\n"
        f"📄 صفحة الفرصة:\n{item['url']}"
    )


def main():
    seen = load_seen()
    candidates, errors = [], []

    for name, url in RSS_SOURCES:
        try:
            candidates += scrape_rss(name, url)
        except Exception as e:
            errors.append(f"{name}: {e}")

    for name, url in HTML_SOURCES:
        try:
            candidates += scrape_html(name, url)
        except Exception as e:
            errors.append(f"{name}: {e}")

    unique = {}
    for x in candidates:
        unique.setdefault(title_hash(x["title"]), x)

    new_items = []

    for item in unique.values():
        if was_seen(seen, item):
            continue

        try:
            item = fetch_detail(item)
        except Exception as e:
            print("detail error:", item["url"], e)
            continue

        # Everything successfully inspected today is remembered,
        # so it cannot come back tomorrow as "new".
        mark_seen(seen, item)

        if valid_new_opportunity(item):
            item["score"] = score(item)
            new_items.append(item)

        time.sleep(0.2)

    save_seen(seen)
    new_items.sort(key=lambda x: x["score"], reverse=True)
    new_items = new_items[:MAX_SEND]

    day = now().strftime("%Y-%m-%d")

    if not new_items:
        send(
            f"🔎 Opportunity Hunter — {day}\n\n"
            "ما كايناش اليوم فرص جديدة ومفتوحة مطابقة للشروط.\n"
            f"⚠️ مشاكل المصادر: {len(errors)}"
        )
        return

    send(
        f"🌍 Opportunity Hunter — {day}\n\n"
        f"🆕 لقيت {len(new_items)} فرصة جديدة ومفتوحة.\n"
        "♻️ فرص البارح والأيام السابقة ما كيتعاودوش."
    )

    sent = 0
    for i, item in enumerate(new_items, 1):
        try:
            send(format_item(item, i))
            sent += 1
            time.sleep(0.7)
        except Exception as e:
            print("send error:", item["url"], e)

    send(
        f"✅ سالا تحديث اليوم.\n\n"
        f"📨 تصيفطات: {sent}\n"
        f"💾 عناصر الذاكرة: {len(seen)}"
    )


if __name__ == "__main__":
    main()
