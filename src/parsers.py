"""Dedicated parsers for sources whose markup the generic heuristics can't
read reliably. Each takes (source, today) and returns raw event dicts:

    title, date (datetime), url, description
    end_date  (datetime, optional)   — last day, for multi-day items
    ongoing   (bool, optional)       — an exhibition/series to list in the
                                       "Ongoing now" section, not by day
    venue     (str, optional)        — physical venue, when known

Selected from sources.yaml with `parser: <name>`.
"""
import json
import logging
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup

import dates_es
from scraper import fetch

try:
    from zoneinfo import ZoneInfo
    _MADRID = ZoneInfo("Europe/Madrid")
except Exception:  # pragma: no cover - tzdata missing
    _MADRID = None

log = logging.getLogger("parsers")

_TIME_H = re.compile(r"(?<!\d)(\d{1,2})[:.](\d{2})\s*h\b|(?<!\d)(\d{1,2})\s*h\b")
_TIME_HHMM = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")


def _norm(text):
    return re.sub(r"\W+", " ", text.lower()).strip()


def _dedupe(events):
    """Drop exact repeats, and a longer title that merely restates a shorter
    one at the same moment ("Gramàtica del català antic" / "PUV presenta la
    'Gramàtica del català antic' a l'Aula Magna…")."""

    out = []
    for e in sorted(events, key=lambda e: (e["date"], len(e["title"]))):
        n = _norm(e["title"])
        if any(o["date"] == e["date"] and not o.get("ongoing") and not e.get("ongoing")
               and (_norm(o["title"]) == n or _norm(o["title"]) in n) for o in out):
            continue
        out.append(e)
    return out


def _soup(url):
    r = fetch(url)
    if not r:
        return None
    try:
        return BeautifulSoup(r.text, "lxml")
    except Exception:
        return None


def _with_time(day, hour, minute):
    return day.replace(hour=hour, minute=minute)


# ----------------------------------------------------------------------
# IVAM — WordPress, card markup with "15 dic. 2026 – 05 abr. 2027" dates
# ----------------------------------------------------------------------

def _ivam_cards(soup):
    """Yield (section, card) for every card not under "pasadas"."""
    for block in soup.select("div.custom-posts-shortcode-abc"):
        h = block.find("h2")
        section = h.get_text(strip=True).lower() if h else ""
        if section == "pasadas":
            continue
        for card in block.select("div.ivam-post-card"):
            yield section, card


def _ivam_fields(card):
    a = card.select_one("a[href] h3")
    link = a.find_parent("a") if a else None
    title = a.get_text(strip=True) if a else ""
    date_txt = card.select_one("p.date")
    spans = [s.get_text(strip=True) for s in card.select(".categories span")]
    centre = next((s for s in spans if s.upper().startswith("IVAM")), "IVAM")
    tags = [s for s in spans if s != centre]
    return title, (link["href"] if link else None), (date_txt.get_text(" ", strip=True) if date_txt else ""), tags, centre


def ivam_exhibitions(source, today):
    soup = _soup(source["url"])
    if not soup:
        return []

    events = []
    for section, card in _ivam_cards(soup):
        title, href, date_txt, _tags, centre = _ivam_fields(card)
        rng = dates_es.parse_range(date_txt)
        if not (title and href and rng):
            continue
        start, end = rng
        events.append({
            "title": title,
            "date": start,
            "end_date": end,
            "ongoing": True,
            "url": href,
            "venue": centre,
            "description": "",
        })
    return events


def _ivam_start_time(text):
    """(hour, minute) from the "Horario:" line, preferring the start of the
    show over door-opening time ("Apertura de puertas 20h; inicio concierto
    21h" -> 21:00). None when the page doesn't say."""

    m = re.search(r"Horario:\s*\|?\s*(.{0,140})", text)
    if not m:
        return None
    seg = m.group(1)
    t = (re.search(r"(?:inicio|comienz\w*|empiez\w*|comenzar\w*)\D{0,30}?(\d{1,2})(?:[:.](\d{2}))?\s*h", seg, re.IGNORECASE)
         or re.search(r"(\d{1,2})(?:[:.](\d{2}))?\s*h", seg))
    if not t:
        return None
    hh = int(t.group(1))
    return (hh, int(t.group(2) or 0)) if hh < 24 else None


def ivam_activities(source, today):
    soup = _soup(source["url"])
    if not soup:
        return []

    window_end = today + timedelta(days=14)
    events = []
    for section, card in _ivam_cards(soup):
        title, href, date_txt, tags, centre = _ivam_fields(card)
        rng = dates_es.parse_range(date_txt)
        if not (title and href and rng):
            continue
        start, end = rng

        if start.date() < today:
            # Already running. Standing programmes (baby room, family
            # workshops) aren't events, but the collection interventions
            # ("Fondos ciegos") are exhibitions in all but name.
            if "Colección" in tags and end.date() >= today:
                events.append({"title": title, "date": start, "end_date": end,
                               "ongoing": True, "url": href, "venue": centre,
                               "description": ""})
            continue

        if start.date() > window_end:
            continue

        # The card has a date but no time; the detail page states it under
        # a "Horario:" label. (The first time on the page is not reliable —
        # it can be e.g. the moment tickets are released.)
        detail = _soup(href)
        if detail:
            hm = _ivam_start_time((detail.find("main") or detail).get_text(" | ", strip=True))
            if hm:
                start = _with_time(start, *hm)

        events.append({
            "title": title,
            "date": start,
            "end_date": end if end != rng[0] else None,
            "url": href,
            "venue": centre,
            "description": " ".join(tags),
        })
    return events


# ----------------------------------------------------------------------
# Fundación Bancaja — "2 Octubre 2026 ➟ 24 Enero 2027" cards
# ----------------------------------------------------------------------

def bancaja_exhibitions(source, today):
    soup = _soup(source["url"])
    if not soup:
        return []

    events = []
    for item in soup.select("div.listado-item"):
        link = item.select_one(".item-content a")
        fechas = item.select_one(".item-fechas")
        if not (link and fechas):
            continue
        rng = dates_es.parse_range(fechas.get_text(" ", strip=True))
        excerpt = (item.select_one(".post-excerpt") or item).get_text(" ", strip=True)
        if not rng or rng[1].date() < today:
            continue
        if "permanente" in excerpt.lower():
            continue  # standing collection display, not an exhibition to announce
        events.append({
            "title": link.get_text(strip=True),
            "date": rng[0],
            "end_date": rng[1],
            "ongoing": True,
            "url": link["href"],
            "venue": "Fundación Bancaja",
            "description": excerpt[:200],
        })
    return events + _bancaja_home_activities(source, today, {e["url"] for e in events})


def _bancaja_home_activities(source, today, known_urls):
    """The homepage lists newer shows (e.g. *La Albufera. El paisaje revelado*)
    before they reach the /exposiciones/ page. Take exhibitions and one-off
    events held at the Valencia venue; skip long-running workshops, radio
    programmes and events at other towns' cultural centres."""

    root = re.match(r"https?://[^/]+/", source["url"]).group(0)
    soup = _soup(root)
    if not soup:
        return []

    events, seen = [], set(known_urls)
    for item in soup.select("div.listado-item"):
        link = item.select_one(".item-content a[href*='/actividad/']")
        fechas = item.select_one(".item-fechas")
        if not (link and fechas) or link["href"] in seen:
            continue
        seen.add(link["href"])
        raw_title = link.get_text(" ", strip=True)
        rng = dates_es.parse_range(fechas.get_text(" ", strip=True))
        if not rng or rng[1].date() < today:
            continue

        detail = _soup(link["href"])
        text = (detail.find("main") or detail).get_text(" | ", strip=True) if detail else ""
        centre = re.search(r"Centro\s*\|\s*([^|]+)", text)
        centre = centre.group(1).strip() if centre else ""
        if "bancaja" not in centre.lower():
            continue  # held at a cultural centre in another town

        is_expo = bool(re.match(r"Exposici[óo]n", raw_title, re.IGNORECASE))
        title = re.sub(r"^Exposici[óo]n:?\s*", "", raw_title).strip() or raw_title
        multi_day = (rng[1].date() - rng[0].date()).days > 0

        if multi_day and not is_expo:
            continue
        if multi_day:
            events.append({"title": title, "date": rng[0], "end_date": rng[1], "ongoing": True,
                           "url": link["href"], "venue": "Fundación Bancaja", "description": ""})
        else:
            hm = re.search(r"(?<!\d)(\d{1,2})[:.](\d{2})\s*h", text)
            start = rng[0].replace(hour=int(hm.group(1)), minute=int(hm.group(2))) if hm and int(hm.group(1)) < 24 else rng[0]
            events.append({"title": title, "date": start, "url": link["href"],
                           "venue": "Fundación Bancaja", "description": ""})
    return events


# ----------------------------------------------------------------------
# Consorci de Museus (Centre del Carme etc.) — homepage exhibition slider
# ----------------------------------------------------------------------

_SMALL = {"of", "de", "del", "dels", "la", "las", "les", "el", "els", "los", "en", "i", "y", "a",
          "al", "l", "d", "per", "amb", "un", "una"}
_ACRONYMS = {"upv", "uv", "ivam", "cccc", "ccc"}


def _smart_title(text):
    """ALL-CAPS headlines -> readable case, keeping small words lower and
    known acronyms upper ("MACHINES OF DISRUPTION. RESIDÈNCIES UPV")."""

    if not text.isupper():
        return text
    out = []
    for i, w in enumerate(re.split(r"(\s+)", text.lower())):
        core = re.sub(r"[^\wàèéíòóúçïü·]", "", w)
        if not core or w.isspace():
            out.append(w)
        elif core in _ACRONYMS:
            out.append(w.upper())
        elif core in _SMALL and i > 0 and not out[-1].endswith((".", ":")):
            out.append(w)
        else:
            out.append(re.sub(r"^([^\w]*)(\w)", lambda m: m.group(1) + m.group(2).upper(), w))
    return "".join(out)


def consorci_exhibitions(source, today):
    soup = _soup(source["url"])
    if not soup:
        return []

    only = [v.lower() for v in source.get("only_venues", [])]
    events = []
    for slide in soup.select("div.ls-slide"):
        spans = [s.get_text(" ", strip=True) for s in slide.select("a.ls-l span") if s.get_text(strip=True)]
        link = slide.select_one("a.ls-link") or slide.select_one("a.ls-l")
        if len(spans) < 3 or not link:
            continue
        title, when, venue = spans[0], spans[1], spans[2]
        if only and venue.lower() not in only:
            continue
        url = link["href"]

        if when.lower().startswith("fins al"):
            rng = dates_es.parse_range(when, today.year)
            if not rng:
                continue
            # The slider only says when it ends; it's open now.
            events.append({"title": _smart_title(title),
                           "date": datetime(today.year, today.month, today.day),
                           "end_date": rng[0], "ongoing": True,
                           "url": url, "venue": venue, "description": ""})
        elif when.lower().startswith("inaugur"):
            rng = dates_es.parse_range(when, today.year)
            if not rng:
                continue
            opening = rng[0]
            nice = _smart_title(title)
            events.append({"title": nice, "date": opening, "ongoing": True,
                           "url": url, "venue": venue, "description": ""})
            t = _TIME_HHMM.search(when)
            events.append({
                "title": f"Inauguración: {nice}",
                "date": opening.replace(hour=int(t.group(1)), minute=int(t.group(2))) if t else opening,
                "url": url, "venue": venue, "description": "",
            })
    return events


# ----------------------------------------------------------------------
# Universitat de València — agenda month view
# ----------------------------------------------------------------------

# Obviously internal notices: staff/student services, enrolment, surveys…
_UV_INTERNAL = re.compile(
    r"\b(PDI|PTGAS)\b|estudiantat|alumnat|personal de la UV|matr[ií]cula|enquestes|"
    r"mentor|vacunaci|webinar|\bTFG\b|\bTFM\b|ECTS|assessorament|gatekeepers|"
    r"campanya|estudia\b|idiomes|idiomas",
    re.IGNORECASE,
)
# "…programació d'octubre a desembre": a pointer to a season, not an event.
_UV_PROGRAMME = re.compile(r"programaci[óo]", re.IGNORECASE)
_UV_DAY = re.compile(r"(\d{1,2})\s+de\s+(?:de\s+)?([a-zçà]+)\s+de\s+(\d{4})", re.IGNORECASE)


def _uv_detail(url):
    soup = _soup(url)
    if not soup:
        return "", None, None
    box = soup.select_one(".content-agenda") or soup
    text = box.get_text(" | ", strip=True)
    place = None
    m = re.search(r"Lloc de realització\s*\|\s*([^|]+)", text)
    if m:
        place = m.group(1).strip()
    period = None
    m = re.search(r"Període de l'esdeveniment:?\s*\|?\s*(.+?)(?:\||$)", text)
    if m:
        period = dates_es.parse_range(m.group(1))
    return text, place, period


def uv_agenda(source, today):
    base = source["url"]
    pages = [base]
    if (today + timedelta(days=14)).month != today.month:
        pages.append(base.replace("p3=mes", "p3=mes-1"))

    seen = {}  # event id -> {title, url, desc, days: [(date, time_text)]}
    for page in pages:
        soup = _soup(page)
        if not soup:
            continue
        day = None
        for li in soup.select("ul.lista-eventos > li"):
            hdr = li.find("p", class_="dia-item")
            if hdr:
                m = _UV_DAY.search(hdr.get_text(" ", strip=True))
                mon = dates_es.MONTHS.get(m.group(2).lower()) if m else None
                day = datetime(int(m.group(3)), mon, int(m.group(1))) if m and mon else None
                continue
            a = li.select_one("p.evento-titulo a")
            if not (a and day):
                continue
            idm = re.search(r"[?&]id=(\d+)", a["href"])
            if not idm:
                continue
            rec = seen.setdefault(idm.group(1), {
                "title": a.get_text(" ", strip=True),
                "url": a["href"].replace("p2=mes&", "").replace("&p2=mes", ""),
                "desc": " ".join(p.get_text(" ", strip=True) for p in li.select(".evento-derecha p")[1:]),
                "days": [],
            })
            t = li.select_one("p.data")
            rec["days"].append((day, t.get_text(" ", strip=True) if t else ""))

    events = []
    for rec in seen.values():
        blurb = f"{rec['title']} {rec['desc']}"
        if _UV_INTERNAL.search(blurb) or _UV_PROGRAMME.search(rec["title"]):
            continue
        title = _smart_title(rec["title"])
        n_days = len(rec["days"])
        first_day, first_time = rec["days"][0]
        last_day = rec["days"][-1][0]

        m = _TIME_HHMM.search(first_time)
        start_dt = (first_day.replace(hour=int(m.group(1)), minute=int(m.group(2)))
                    if m and first_time.strip() != "24h" else first_day)

        if n_days == 1:
            text, place, _ = _uv_detail(rec["url"])
            if _UV_INTERNAL.search(text[:700]):
                continue
            events.append({"title": title, "date": start_dt, "url": rec["url"],
                           "venue": place, "description": rec["desc"][:200]})
            continue

        # Seen on several days: an exhibition, a series, or a standing
        # course/campaign. The detail page tells them apart and gives the
        # true run dates and place.
        text, place, period = _uv_detail(rec["url"])
        if _UV_INTERNAL.search(text[:700]):
            continue
        # "exposició" must describe the event itself: a concert organised
        # "amb motiu de l'exposició X" is a side event, not an exhibition.
        lowered = text.lower()
        is_exhibition = "exposici" in lowered and not re.search(r"(amb )?motiu de l['’]exposici|motivo de la exposici", lowered)
        start, end = period if period else (first_day, last_day)

        if n_days > 12 and not is_exhibition:
            continue  # on nearly every listed day yet not an exhibition: a standing service
        if not is_exhibition and (end - start).days > 90:
            continue  # months-long non-exhibition: a recurring circle, not an event
        if not is_exhibition and (end - start).days <= 3:
            # A short run (e.g. a performance on two nights) is just a dated event.
            events.append({"title": title, "date": start_dt, "url": rec["url"],
                           "venue": place, "description": rec["desc"][:200]})
            continue

        events.append({"title": title, "date": start, "end_date": end,
                       "ongoing": True, "url": rec["url"], "venue": place,
                       "description": ""})
    return _dedupe(events)


# ----------------------------------------------------------------------
# Radio City — dated /eventos/<slug>-DD-MM-YYYY/ pages
# ----------------------------------------------------------------------

_SLUG_DATE = re.compile(r"(\d{2})-(\d{2})-(\d{4})(?:-\d+)?/?$")


def radiocity_agenda(source, today):
    soup = _soup(source["url"])
    if not soup:
        return []

    urls = []
    for a in soup.find_all("a", href=True):
        h = urljoin(source["url"], a["href"])
        if "/eventos/" in h and _SLUG_DATE.search(h) and h not in urls:
            urls.append(h)

    events = []
    for url in urls:
        d, mo, y = (int(x) for x in _SLUG_DATE.search(url).groups())
        day = datetime(y, mo, d)
        page = _soup(url)
        title, time = None, None
        if page:
            t = page.find("title")
            if t:
                # "Noche de Flamenco Show 15/12/2026 - Radiocity"
                title = re.sub(r"\s*-\s*Radiocity\s*$", "", t.get_text(strip=True))
                title = re.sub(r"\s*\d{1,2}[-/.]\d{1,2}[-/.]\d{4}\s*$", "", title).strip()
            body = (page.find("main") or page).get_text(" ", strip=True)
            time = _TIME_HHMM.search(body)
        if not title:
            continue
        if time:
            day = day.replace(hour=int(time.group(1)), minute=int(time.group(2)))
        events.append({"title": title, "date": day, "url": url,
                       "venue": "Radio City", "description": ""})
    return _dedupe(events)


# ----------------------------------------------------------------------
# Discoruta — club nights, embedded in the page's Next.js payload
# ----------------------------------------------------------------------

_UTM = re.compile(r"[?&]utm_[a-z]+=[^&]*", re.IGNORECASE)


def discoruta_clubs(source, today):
    """Club nights for an allowlist of venues (`venues:` slugs in
    sources.yaml). Discoruta lists ~80 club nights a week across ~20
    venues; taking them all would swamp the page, so only named clubs."""

    r = fetch(source["url"])
    if not r:
        return []

    allow = {v.lower() for v in source.get("venues", [])}
    text = r.text.replace('\\"', '"').replace("\\u0026", "&")

    events, seen_ids = [], set()
    for m in re.finditer(r'"startsAt":"([^"]+)"', text):
        before = text[max(0, m.start() - 400): m.start()]
        head = re.search(r'\{"id":(\d+),"name":"((?:[^"\\]|\\.)*)"[^{}]*$', before)
        after = text[m.end(): m.end() + 3500]
        venue = re.search(r'"venue":\{"id":\d+,"slug":"([^"]+)","kind":"[^"]*","name":"([^"]*)"', after)
        if not (head and venue) or head.group(1) in seen_ids:
            continue
        slug, vname = venue.group(1), venue.group(2)
        if allow and slug.lower() not in allow:
            continue

        try:
            name = json.loads(f'"{head.group(2)}"')
        except ValueError:
            name = head.group(2)

        start = datetime.fromisoformat(m.group(1))
        if _MADRID:
            start = start.astimezone(_MADRID)
        start = start.replace(tzinfo=None)

        tm = re.search(r'"ticketUrl":(?:"([^"]*)"|null)', after)
        ticket = tm.group(1) if tm and tm.group(1) and tm.start() < venue.start() else None
        url = _UTM.sub("", ticket).rstrip("?&") if ticket else f"https://www.discoruta.com/discotecas/{slug}/"

        seen_ids.add(head.group(1))
        events.append({"title": name, "date": start, "url": url,
                       "venue": vname, "description": ""})
    return events


# ----------------------------------------------------------------------
# CEEI València — "Próximas actividades" / "Próximos eventos provincia"
# ----------------------------------------------------------------------

_CEEI_WHEN = re.compile(
    r"^(Hoy|Mañana|(\d{2})-(\d{2})-(\d{4}))\s+(\d{1,2}):(\d{2})\s+(.+)$", re.IGNORECASE)


def ceei_agenda(source, today):
    soup = _soup(source["url"])
    if not soup:
        return []

    events, seen = [], set()
    for item in soup.select("div.itemele"):
        a = item.find("a", href=True)
        if not a:
            continue
        m = _CEEI_WHEN.match(a.get_text(" ", strip=True))
        if not m:
            continue
        if m.group(1).lower() == "hoy":
            day = datetime(today.year, today.month, today.day)
        elif m.group(1).lower() == "mañana":
            tomorrow = today + timedelta(days=1)
            day = datetime(tomorrow.year, tomorrow.month, tomorrow.day)
        else:
            day = datetime(int(m.group(4)), int(m.group(3)), int(m.group(2)))
        url = urljoin(source["url"], a["href"])
        if url in seen:
            continue
        seen.add(url)
        events.append({
            "title": m.group(7).strip(),
            "date": day.replace(hour=int(m.group(5)), minute=int(m.group(6))),
            "url": url, "description": "",
        })
    return events


# ----------------------------------------------------------------------
# Xceed club pages (e.g. Miniclub) — render once, parse the event cards
# ----------------------------------------------------------------------

_XC_CARD = re.compile(
    r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\s+(\d{1,2})\s+([A-Za-z]{3})\w*,\s*(\d{1,2}):(\d{2})\s*(am|pm)\s*\|\s*(.+)$",
    re.IGNORECASE,
)
_EN_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _xceed_title(raw, venue):
    """"MINICLUB: MIERCOLES 16 - J.WHEEL | MOTORGROOVE / 00:00-7:30AM / FREE
    ENTRY ALL NIGHT" -> "Miniclub: J.Wheel + Motorgroove"."""
    t = re.sub(rf"^{re.escape(venue)}\s*[:\-]\s*", "", raw, flags=re.IGNORECASE).strip()
    t = re.sub(r"^(LUNES|MARTES|MIERCOLES|MIÉRCOLES|JUEVES|VIERNES|SABADO|SÁBADO|DOMINGO)\s+\d{1,2}\s*-\s*", "", t, flags=re.IGNORECASE)
    t = re.split(r"\s*/\s*", t)[0].strip()          # drop "/ 00:00-7:30AM / FREE ENTRY…"
    t = t.replace(" | ", " + ").replace("|", "+")
    return f"{venue}: {_smart_title(t)}"


def xceed_club(source, today):
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
    import scraper

    venue = source.get("venue") or source["name"]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(user_agent=scraper.HEADERS["User-Agent"])
        try:
            try:
                page.goto(source["url"], wait_until="networkidle", timeout=45000)
            except PlaywrightTimeoutError:
                pass
            for _ in range(4):               # the list lazy-loads on scroll
                page.mouse.wheel(0, 4000)
                page.wait_for_timeout(1000)
            rows = page.eval_on_selector_all(
                "a[href*='/event/']",
                "els => els.map(e => [e.href, e.innerText])")
        finally:
            browser.close()

    events, seen = [], set()
    for href, text in rows:
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        m = _XC_CARD.match(lines[0] + " | x") if lines else None
        if not m or href in seen:
            continue
        seen.add(href)
        mon = _EN_MONTHS.get(m.group(2).lower())
        if not mon:
            continue
        hour = int(m.group(3)) % 12 + (12 if m.group(5).lower() == "pm" else 0)
        try:
            when = datetime(today.year, mon, int(m.group(1)), hour, int(m.group(4)))
        except ValueError:
            continue
        if (today - when.date()).days > 30:      # month names carry no year
            when = when.replace(year=today.year + 1)

        # Line 2 is the event title (night name + lineup); line 3 the artists.
        # Prefer the artist line: "Lessone · Bernna Prietto · Kuke +2".
        lineup = lines[2] if len(lines) > 2 and not lines[2].isupper() else ""
        raw_title = lines[1] if len(lines) > 1 else ""
        special = not re.match(
            rf"{re.escape(venue)}\s*:\s*(LUNES|MARTES|MI[EÉ]RCOLES|JUEVES|VIERNES|S[AÁ]BADO|DOMINGO)\b",
            raw_title, re.IGNORECASE)
        if special and raw_title:           # "NOCHEVIEJA – NEW YEAR'S EVE FEST" etc.
            title = _xceed_title(raw_title, venue)
            title = re.sub(r"\s+\d{1,2}[.:]\d{2}\s*-\s*\d{1,2}[.:]\d{2}\s*(am|pm)?$", "", title, flags=re.IGNORECASE)
        elif lineup:
            title = f"{venue}: " + re.sub(r"\s*\+\d+$", "", lineup).replace(" · ", ", ")
        else:
            title = _xceed_title(lines[1] if len(lines) > 1 else "", venue)
        events.append({"title": title, "date": when, "url": href,
                       "venue": venue, "description": ""})
    return events


PARSERS = {
    "ivam_exhibitions": ivam_exhibitions,
    "ivam_activities": ivam_activities,
    "bancaja_exhibitions": bancaja_exhibitions,
    "consorci_exhibitions": consorci_exhibitions,
    "uv_agenda": uv_agenda,
    "radiocity_agenda": radiocity_agenda,
    "discoruta_clubs": discoruta_clubs,
    "ceei_agenda": ceei_agenda,
    "xceed_club": xceed_club,
}
