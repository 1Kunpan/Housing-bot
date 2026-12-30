"""Rent stabilized: разбирает списки квартир на отдельные объявления и решает, что прислать."""
import re
from urllib.parse import quote_plus

BEDS = re.compile(r"\b(studio|\d(?:\.\d)?\s*(?:beds?|bedrooms?|br)\b)", re.I)
ADDRESS = re.compile(r"^\d+(?:-\d+)?[a-z]?\s+(?=.*[a-z]{3})", re.I)
NOT_ADDRESS = re.compile(r"\b(beds?|baths?|bedrooms?|sq|ft|people|units?|apartments?|available|results?|days?|hours?|listings?|stabilized)\b", re.I)
TYPES = re.compile(r"\b(street|st|avenue|ave|road|rd|boulevard|blvd|place|pl|drive|dr|parkway|pkwy|terrace|ter|court|ct|lane|ln)\b\.?")
SHORT = {"west": "w", "east": "e", "north": "n", "south": "s"}


def price_of(lines):
    found = [float(x.replace(",", "")) for x in re.findall(r"\$\s?(\d[\d,]*(?:\.\d+)?)", " ".join(lines))]
    found = [x for x in found if 400 <= x < 20000]
    return min(found) if found else None  # две цены = старая и сниженная


def listings(pages, site):
    """-> [{'address','price','beds','text','link'}]"""
    raw = []
    for d in pages:
        if site.get("split"):  # весь список в одном блоке: режем по строке-разделителю
            part = []
            for l in d["lines"]:
                if l["nav"]:
                    continue
                if re.fullmatch(site["split"], l["t"]):
                    raw.append((part, None))
                    part = []
                else:
                    part.append(l["t"])
        else:
            for c in d["cards"]:
                raw.append((c["text"], next((h for _, h in c["links"] if h.startswith("http")), None)))
    out = []
    for text, link in raw:
        price = price_of(text[-12:] if site.get("split") else text)
        text = text[-12:] if site.get("split") else text
        if not price or len(text) > 40:
            continue
        joined = " ".join(text)
        if site.get("must") and not re.search(site["must"], joined, re.I) or site.get("skip") and re.search(site["skip"], joined, re.I):
            continue
        address = next((t for t in text if ADDRESS.match(t) and not NOT_ADDRESS.search(t)), None)
        if not address and not site.get("no_address"):
            continue
        beds = BEDS.search(joined)
        if address and not link:
            link = by_address(address, pages)
        out.append({"address": address or text[0], "price": price, "beds": beds[0] if beds else "Studio" if re.search(r"\bbath", joined, re.I) else "",
                    "text": text, "link": link})
    return out


def by_address(address, pages):
    """Ссылка на объявление, если в ней есть номер дома и улица (streeteasy.com/building/35_19-147-street...)."""
    m = re.match(r"(\d+(?:-\d+)?)\s+([a-z0-9]+)(?:\s+([a-z0-9]+))?", re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", address.lower()))
    if m:
        slug = "/" + "-".join(filter(None, m.groups())) + "-"
        for d in pages:
            for _, h in d["links"]:
                if slug in h.lower().replace("_", "-") + "-":
                    return h
    return None


def unit_key(x):
    """Один и тот же дом с той же ценой на разных сайтах даёт один ключ. Новая цена = новое объявление."""
    a = re.split(r"[,#]", x["address"].lower())[0]
    a = TYPES.sub(" ", re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", a))
    a = " ".join(SHORT.get(w, w) for w in re.findall(r"[\w-]+", a))
    return f"{a}|{x['price']:.0f}"


def fits(x, cfg, other_area, wanted):
    joined = " ".join(x["text"]) + " " + (x["link"] or "").replace("-", " ")
    if not cfg.get("min_rent_stabilized", 900) <= x["price"] <= cfg["max_rent"]:
        return False
    if re.search(r"\b(private|shared) room|room (for rent|in)\b|sublet", joined, re.I):
        return False
    if re.match(r"[4-9]", x["beds"]):  # комната в большой квартире или жильё не для двоих
        return False
    return not (other_area.search(joined) and not re.search(wanted, joined, re.I))


def note(x, site):
    joined = " ".join(x["text"])
    if site.get("note"):
        return site["note"]
    if re.search(r"income restricted", joined, re.I):
        return "ℹ️ stabilized, но с лимитом дохода"
    if re.search(r"stabilized in description|listed as|(^|\s)rent-stabilized", joined, re.I):
        return "✅ квартира указана как rent stabilized"
    return "❔ дом из списка rent stabilized, про саму квартиру спроси"


def link_for(x, site):
    return x["link"] or "https://www.google.com/search?q=" + quote_plus(x["address"] + " apartment for rent streeteasy")
