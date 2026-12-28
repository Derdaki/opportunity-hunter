import os, json, re, time, hashlib
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import feedparser
import requests
from bs4 import BeautifulSoup
from dateutil import parser as dateparser

# Eligibility-first matching engine
PROFILE = {
    "nationality": "Morocco",
    "residence": "Morocco",
    "age": 22,  # Update when the applicant has a birthday.
    "education": "two-year digital development vocational diploma (DTS)",
    "professional_years": None,  # Do not invent a number of years.
    "health_professional": False,
}

REGIONS = {
    "africa": r"african(?: countries| nations)?|africa|african union(?: member states)?",
    "mena": r"mena|middle east and north africa|north africa(?:n)?|arab(?: countries| states| region| world)?",
    "europe": r"europe(?:an)?(?: union| countries| citizens)?|eu(?:/eea)?|eea|european economic area",
    "other": r"united states|u\.?s\.?a\.?|u\.s\.|united kingdom|u\.?k\.?|canada|australia|new zealand|india|pakistan|bangladesh|china|japan|south korea|indonesia|malaysia|philippines|vietnam|thailand|nigeria|kenya|uganda|ghana|ethiopia|south africa|egypt|tunisia|algeria|spain|france|germany|italy|portugal|netherlands|belgium|ireland|sweden|norway|denmark|switzerland|poland|romania|ukraine|brazil|mexico|argentina|sub[- ]saharan africa|east africa|west africa|southern africa|asia(?:n)?|latin america|caribbean|oceania|pacific islands",
}
MOROCCO = r"morocc(?:o|an(?:s)?)|maroc(?:ain(?:e|s|es)?)?"
OPEN = r"all nationalities|any nationality|all countries|any country|worldwide|global applicants|international applicants|international candidates|applicants from around the world|open globally"
GEO_SCOPE = r"(?:citizens?|nationals?|residents?|applicants?|candidates?|participants?|young people|youth|students?|individuals?)\s+(?:who (?:are|live)\s+)?(?:from|of|in|based in|residing in|living in)\b|(?:open|restricted|limited|available|eligible)\s+(?:only\s+)?to\b|\b(?:citizenship|nationality|residency|nationality requirements?|eligible countries|eligible nationalities|participating countries)\s*:|must (?:be (?:a )?(?:citizen|national|resident|moroccan)|reside|live|be based)\b|\b(?:moroccan|african|european|american|british|canadian|eu)\s+(?:citizens?|nationals?|residents?)\b"
OPTIONAL = r"\b(?:preferred|preferably|desirable|a plus|advantage|encouraged|not required|not necessary|no prior experience|no experience required|no age limit)\b"
MANDATORY = r"\b(?:must|required|requirement|mandatory|only|at least|minimum|must have|shall|need to|eligible|eligibility|who can apply)\b"

# Profile-relevant topics. Generic "conference" and "fully funded" are not interests.
CORE = r"\b(?:wikimedia|wikipedia|wikidata|open knowledge|open data|open source|digital|tech|digital rights|digital literacy|digital inclusion|digital transformation|software|coding|programming|developer|technology|technical|computer science|artificial intelligence|ai|responsible ai|hackathon|internet governance|data science|cybersecurity|digital innovation|ict|information technology)\b"
COMMUNITY = r"\b(?:youth|young leaders?|leadership|volunteer(?:ing|s)?|civic engagement|civil society|community|social impact|changemakers?|education|training|cultural heritage|culture|glam|human rights|intercultural|sustainable development|social entrepreneurship|nonprofits?|capacity building|advocacy)\b"
EARLY = r"\b(?:students?|early[- ]career|young professionals?|young people|youth|recent graduates?|emerging leaders?|young leaders?|undergraduates?|entry[- ]level)\b"
HEALTH_PRO = r"\b(?:health(?:care| care| sector)? professionals?|health workers?|medical professionals?|medical doctors?|physicians?|registered nurses?|licensed nurses?|clinical professionals?|clinicians?|pharmacists?|dentists?|medical practitioners?|qualified doctors?|public health professionals?|medical students?|nursing students?|health science students?)\b"
HEALTH_DEGREE = r"\b(?:degree|diploma|qualification|background|training|stud(?:y|ies))\s+(?:in|of)\s+(?:medicine|nursing|pharmacy|dentistry|clinical sciences?|medical sciences?|health sciences?|public health)\b"


def has(pattern, text):
    return bool(re.search(pattern, text, re.I))


def current_age(today=None):
    return PROFILE["age"]


def norm(text):
    return re.sub(r"[–—−]", "-", (text or "")).lower().strip()


def clauses(text):
    return [x.strip(" \t-•") for x in re.split(r"[\n\r;•]+|(?<=[.!?])\s+(?=[a-z])", norm(text)) if x.strip()]


def requirements(item):
    """Prefer eligibility sections, but include explicit criteria in article text."""
    section = item.get("eligibility") or ""
    text = item.get("text") or ""
    explicit = []
    for part in clauses(text):
        if has(GEO_SCOPE, part) or has(MANDATORY, part) or has(r"\b(?:aged|age limit|years old|years of age|years of experience)\b", part):
            explicit.append(part)
    return list(dict.fromkeys(clauses(section) + explicit)), bool(section)


def geography(parts, section_parts=()):
    for part in parts:
        if has(r"(?:not eligible|excluded|not accepting|not open to|except|excluding)\b[^.;]{0,60}\b(?:" + MOROCCO + r")\b|\b(?:" + MOROCCO + r")\b[^.;]{0,45}\b(?:not eligible|excluded|cannot apply)", part):
            return "ineligible", "المغرب مستثنى صراحةً"

    positive = False
    restrictive = False
    ambiguous = False
    for part in parts:
        if not has(GEO_SCOPE, part) and not has(OPEN, part):
            continue
        if part not in section_parts and not has(MANDATORY + r"|\b(?:open to|restricted to|limited to|available to|citizenship|nationality|residency)\b|" + OPEN, part):
            continue
        # A general statement about international candidates does not override a
        # narrower mandatory geographic condition elsewhere in the announcement.
        if has(OPEN, part) or has(MOROCCO, part):
            positive = True
            # A worldwide invitation can coexist with an additional residence rule.
            # Don't accept a conflicting geographic restriction without review.
            if has(OPEN, part) and not has(MOROCCO, part) and has(r"\b(?:must|only|restricted|limited)\b", part) and has(REGIONS["europe"] + "|" + REGIONS["other"], part):
                ambiguous = True
            continue
        # Subregions must be recognized before the broad Africa pattern.
        if has(r"sub[- ]saharan africa|east africa|west africa|southern africa", part):
            if has(REGIONS["mena"], part) or has(r"north africa", part):
                positive = True
            else:
                restrictive = True
        elif has(REGIONS["africa"], part) or has(REGIONS["mena"], part):
            positive = True
        elif has(REGIONS["europe"], part) or has(REGIONS["other"], part):
            # If a list is illustrative or references multiple unknown locations,
            # don't assume it is exhaustive. Eligibility needs manual verification.
            if has(r"\b(?:including|such as|e\.g\.|for example|among others|partner countries)\b", part):
                ambiguous = True
            elif has(MANDATORY, part) or has(r"\b(?:citizens?|nationals?|residents?)\b", part) or has(r"\b(?:from|based in|residing in|living in)\b", part):
                restrictive = True
            else:
                ambiguous = True
        else:
            ambiguous = True

    if restrictive:
        if positive:
            return "review", "شروط جغرافية متعددة أو متعارضة — تحقق من القائمة الرسمية"
        return "ineligible", "الأهلية الجغرافية محددة لمناطق/جنسيات أخرى"
    if ambiguous:
        return "review", "قائمة الدول أو الإقامة تحتاج تحقق"
    if positive:
        return "confirmed", "المغرب أو منطقة مؤهلة تشمل المغرب / جميع الجنسيات"
    return "review", "أهلية الجنسية أو الإقامة غير مؤكدة"


def age_bounds(part):
    patterns = [
        (r"(?:aged?|ages? between|age range|age group|between(?: the ages? of)?)\s*[: ]*?(\d{1,2})\s*(?:-|to|and)\s*(\d{1,2})\b", "range"),
        (r"\b(\d{1,2})\s*(?:-|to)\s*(\d{1,2})\s*(?:years old|years of age|year[- ]olds?)\b", "range"),
        (r"(?:minimum age(?: of)?|at least(?: aged?)?|aged? at least)\s*[: ]*?(\d{1,2})(?:\s*(?:years old|years of age))?", "min"),
        (r"(?:maximum age(?: of)?|no older than|not older than|aged? up to|up to)\s*[: ]*?(\d{1,2})\s*(?:years old|years of age|years)?", "max"),
        (r"(?:aged? under|under the age of|younger than|under)\s+(\d{1,2})\b", "under"),
        (r"(?:aged?|age)\s*[: ]*?(\d{1,2})\s*\+", "min"),
        (r"\b(\d{1,2})\s*(?:years old|years of age)\s*(?:or older|and above|or above|minimum)", "min"),
    ]
    for pattern, mode in patterns:
        for m in re.finditer(pattern, part, re.I):
            # Avoid confusing experience, grants or event durations with age.
            if not has(r"\b(?:age|aged|ages|years old|years of age|year[- ]olds?|young people|youth|young leaders?)\b", part):
                continue
            if has(r"\b(?:years of experience|months|usd|eur)\b", m.group(0)):
                continue
            lo = int(m.group(1))
            hi = int(m.group(2)) if mode == "range" else None
            if not 12 <= lo <= 80 or (hi is not None and not lo <= hi <= 80):
                continue
            yield (lo, hi) if mode == "range" else (lo, None) if mode == "min" else (None, lo - (mode == "under"))


def assess(item, today=None):
    """Return score, status, reasons and component breakdown. No network calls."""
    parts, has_section = requirements(item)
    geo, geo_reason = geography(parts, clauses(item.get("eligibility")))
    blockers, review, notes = [], [], [geo_reason]
    age = current_age(today)
    if geo == "ineligible":
        blockers.append(geo_reason)
    elif geo == "review":
        review.append(geo_reason)

    age_found = False
    experience_found = False
    for part in parts:
        # Explicit alternatives, preferences and exceptions need human review.
        optional = has(OPTIONAL, part)
        for lo, hi in age_bounds(part):
            if optional:
                continue
            age_found = True
            if (lo is not None and age < lo) or (hi is not None and age > hi):
                reason = f"شرط العمر غير مطابق ({lo if lo is not None else '—'}–{hi if hi is not None else '—'}؛ العمر {age})"
                if has(r"\b(?:or|exception|exceptions?|case by case)\b", part):
                    review.append(reason + " — راجع الاستثناءات")
                else:
                    blockers.append(reason)
        # Eligibility section bullets often omit the word "must".
        required = has(MANDATORY, part) or (has_section and part in clauses(item.get("eligibility")))
        if not required or optional:
            continue
        health = has(HEALTH_DEGREE, part) or (has(HEALTH_PRO, part) and not has(r"\b(?:support|train|work with|assist|serve|engage with|collaborate with|interest in)\b", part))
        alternatives = has(r"\bor\b|\band/or\b|\brelated fields?\b|\b(?:other|any) disciplines?\b|\b(?:all|any) backgrounds?\b", part)
        if health and not PROFILE["health_professional"]:
            # Health is not itself an exclusion: only an applicant credential.
            if alternatives:
                review.append("تخصص صحي ضمن الشروط، وقد توجد مؤهلات بديلة")
            else:
                blockers.append("يشترط صفة/تكوين مهني صحي غير متوفر في البروفايل")
        restricted_field = re.search(r"\b(?:degree|diploma|qualification|academic background|stud(?:y|ies))\s+(?:in|of)\s+(law|economics|accounting|finance|architecture|veterinary medicine|agriculture|pharmacy|dentistry|civil engineering|mechanical engineering|chemical engineering|geology|biochemistry|journalism|psychology)\b", part)
        if restricted_field and not health:
            if alternatives or has(CORE, part):
                review.append("شرط تخصص محدد مع بدائل محتملة: " + restricted_field.group(1))
            else:
                blockers.append("يشترط تخصصاً دراسياً مختلفاً: " + restricted_field.group(1))
        if has(r"\b(?:ph\.?d\.?|doctoral degree|doctorate|master'?s degree|master'?s qualification)\b", part):
            if has(r"\b(?:or|equivalent|related)\b", part):
                review.append("شرط دراسي أعلى أو مؤهل بديل يحتاج تحقق")
            else:
                blockers.append("يشترط مستوى ماستر/دكتوراه غير متوفر في البروفايل")
        elif has(r"\b(?:bachelor'?s degree|undergraduate degree|university degree|first degree)\b", part):
            review.append("شرط شهادة جامعية يحتاج تحقق (البروفايل: DTS)")
        m = re.search(r"\b(?:at least\s+|minimum(?: of)?\s+)?(\d{1,2})\s*\+?\s*years?\s+(?:of\s+)?(?:relevant\s+|professional\s+|work\s+|practical\s+)?experience\b", part)
        if m:
            experience_found = True
            minimum = int(m.group(1))
            years = PROFILE["professional_years"]
            if years is None:
                review.append(f"يشترط {minimum} سنوات خبرة؛ العدد الدقيق غير مؤكد")
            elif years < minimum:
                blockers.append(f"شرط الخبرة ({minimum} سنوات) غير مطابق")
        if has(r"\b(?:senior executives?|senior managers?|licensed professionals?|government officials?|faculty members?|tenured professors?)\b", part):
            review.append("شرط مهني أو أقدمية خاصة يحتاج تحقق")

    if age_found and not any("العمر" in r for r in blockers + review):
        notes.append(f"العمر ({age}) مطابق للنطاق المذكور")
    if not age_found:
        notes.append("لا يظهر شرط عمر صريح؛ تحقق من الإعلان")
    if not experience_found:
        notes.append("لا يظهر حد أدنى صريح لسنوات الخبرة")

    # Focus on title, eligibility and available article content, not site navigation.
    title = norm(item.get("title"))
    content = norm(item.get("text"))
    eligible = norm(item.get("eligibility"))
    if has(CORE, title + " " + eligible):
        relevance = 32
        notes.append("مطابقة قوية للتقنية/ويكيميديا/المعرفة المفتوحة")
    elif has(COMMUNITY, title + " " + eligible):
        relevance = 26
        notes.append("مطابقة للشباب/القيادة/العمل المجتمعي")
    elif has(CORE, content):
        relevance = 22
        notes.append("موضوع تقني ذو صلة")
    elif has(COMMUNITY, content):
        relevance = 16
        notes.append("موضوع مجتمعي ذو صلة")
    else:
        relevance = 6
        notes.append("الصلة بالتخصص والخبرة غير واضحة")
    career = 13 if has(EARLY, title + " " + eligible + " " + content) else 5
    funding = title + " " + (norm(item.get("funding_details")) or content)
    if has(r"\b(?:fully funded|all expenses covered|all costs covered|full funding)\b", funding):
        funding_points = 20
    elif has(r"\b(?:partially funded|partial funding)\b", funding):
        funding_points = 10
    else:
        funding_points = 0
        for pattern, pts in [(r"\b(?:travel grant|travel reimbursement|airfare|flights?)\b", 6),
                             (r"\b(?:accommodation|lodging)\b", 4),
                             (r"\b(?:stipend|pocket money|salary|paid internship|honorarium|grant|scholarship)\b", 6),
                             (r"\b(?:meals|food allowance)\b", 2)]:
            if has(pattern, funding):
                funding_points += pts
    if has(r"\b(?:self[- ]funded|unfunded|no funding|no financial support|no stipend)\b", funding):
        funding_points = 0

    points = {
        "geography": 20 if geo == "confirmed" else 0,
        "age": 10 if age_found and not any("العمر" in r for r in blockers + review) else 5,
        "relevance": relevance,
        "career": career,
        "funding": min(funding_points, 20),
        "deadline": 5 if item.get("deadline_dt") else 0,
    }
    blockers = list(dict.fromkeys(blockers))
    review = list(dict.fromkeys(review))
    status = "ineligible" if blockers else "review" if review else "likely"
    score = 0 if blockers else min(sum(points.values()), 59 if review else 100)
    return {"score": score, "status": status, "geo": geo, "geo_reason": geo_reason,
            "blockers": blockers, "review": review, "notes": notes, "points": points}

# Opportunity collection and Telegram delivery


TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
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


def extract_section(soup, words, limit=2200):
    for h in soup.find_all(["h2", "h3", "h4", "h5", "strong", "b"]):
        heading = clean(h.get_text(" ", strip=True)).lower()
        if len(heading) > 100 or not any(w in heading for w in words):
            continue

        parts = []
        for node in h.find_all_next():
            if node.name in ["h2", "h3", "h4", "h5"]:
                break
            if node.name in ["strong", "b"]:
                label = clean(node.get_text(" ", strip=True)).lower().rstrip(":")
                if label in {w for values in SECTION_WORDS.values() for w in values}:
                    break
            if node.name not in ["p", "li"]:
                continue
            text = clean(node.get_text(" ", strip=True))
            if text and text not in parts:
                parts.append(text)
            if len(" ".join(parts)) >= limit:
                break
        if parts:
            return "\n".join(parts)[:limit]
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


def score(item):
    return assess(item)["score"]


def fetch_detail(item):
    r = requests.get(item["url"], headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    for tag in soup(["nav", "footer", "aside", "form"]):
        tag.decompose()
    article = soup.select_one(".entry-content, .post-content, .article-content") or soup.find("article") or soup.find("main") or soup
    blocks = article.find_all(["h1", "h2", "h3", "h4", "h5", "p", "li", "td"])
    # Avoid flattening an entire nested list into one misleading eligibility clause.
    parts = [clean(block.get_text(" ", strip=True)) for block in blocks
             if not block.find(["p", "li", "td"])]
    text = ("\n".join(dict.fromkeys(part for part in parts if part)) or article.get_text(" ", strip=True))[:30000]
    flat = clean(text)
    deadline, deadline_dt = find_date(flat, DATE_PATTERNS)
    published, published_dt = find_date(flat, PUBLISHED_PATTERNS)

    item.update({
        "text": text + "\n" + item.get("context", ""),
        "deadline": deadline,
        "deadline_dt": deadline_dt,
        "published": item.get("published") or published,
        "published_dt": item.get("published_dt") or published_dt,
        "funding_details": extract_section(article, SECTION_WORDS["funding"]),
        "eligibility": extract_section(article, SECTION_WORDS["eligibility"]),
        "how_apply": extract_section(article, SECTION_WORDS["apply"]),
        "documents": extract_section(article, SECTION_WORDS["documents"]),
        "selection": extract_section(article, SECTION_WORDS["selection"]),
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


def short(text, n=430):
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
    match = item["match"]
    status = "✅ مناسبة مبدئياً" if match["status"] == "likely" else "⚠️ الأهلية تحتاج تحقق"
    reasons = match["review"] + match["notes"]
    explanation = "\n".join("• " + reason for reason in dict.fromkeys(reasons))
    return (
        f"🚀 فرصة جديدة #{i}\n\n"
        f"📌 {item['title']}\n"
        f"⭐ Match: {item['score']}/100 — {status}\n"
        f"🔍 سبب التقييم:\n{explanation[:430]}\n"
        f"🌐 المصدر: {item['source']}\n"
        f"🆕 تاريخ النشر: {item['published'] or 'غير واضح'}\n"
        f"📅 آخر أجل: {item['deadline'] or 'غير واضح'}\n\n"
        f"💶 التمويل: {funding_label(item['funding_details'] or item['text'])}\n"
        f"🌍 الأهلية: {match['geo_reason']}\n\n"
        f"💰 شنو كيغطي التمويل؟\n{short(item['funding_details'])}\n\n"
        f"👤 شكون يقدر يدفع؟\n{short(item['eligibility'])}\n\n"
        f"📝 كيفاش تدفع؟\n{short(item['how_apply'])}\n\n"
        f"📎 الوثائق المطلوبة:\n{short(item['documents'])}\n\n"
        f"🎯 كيفاش كيتم الاختيار/الحصول على التمويل؟\n{short(item['selection'])}\n\n"
        f"🔗 رابط التقديم:\n{item['apply_url']}\n\n"
        f"📄 صفحة الفرصة:\n{item['url']}"
    )


def main():
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required")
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
    excluded = 0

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
            match = assess(item)
            item["match"] = match
            item["score"] = match["score"]
            if match["status"] == "ineligible":
                excluded += 1
                print("Excluded:", item["title"], "; ".join(match["blockers"]))
            else:
                new_items.append(item)

        time.sleep(0.2)

    save_seen(seen)
    new_items.sort(key=lambda x: (x["match"]["status"] == "likely", x["score"]), reverse=True)
    new_items = new_items[:MAX_SEND]

    day = now().strftime("%Y-%m-%d")

    review_count = sum(item["match"]["status"] == "review" for item in new_items)

    if not new_items:
        send(
            f"🔎 Opportunity Hunter — {day}\n\n"
            "ما كايناش اليوم فرص جديدة ومفتوحة مطابقة للشروط.\n"
            f"🚫 مستبعدة لعدم الأهلية: {excluded}\n"
            f"⚠️ مشاكل المصادر: {len(errors)}"
        )
        return

    send(
        f"🌍 Opportunity Hunter — {day}\n\n"
        f"🆕 لقيت {len(new_items)} فرصة جديدة ومفتوحة.\n"
        f"✅ مناسبة مبدئياً: {len(new_items) - review_count}\n"
        f"⚠️ تحتاج تحقق: {review_count}\n"
        f"🚫 مستبعدة لعدم الأهلية: {excluded}\n"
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
