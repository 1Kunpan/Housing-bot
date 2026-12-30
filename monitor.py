"""Следит за сайтами affordable housing и шлёт новые объявления в Telegram."""
import asyncio, datetime as dt, hashlib, html, json, os, re, sys
from pathlib import Path
from urllib.parse import urlsplit

import requests
from playwright.async_api import async_playwright

import stabilized as rs

HERE = Path(__file__).parent
API = os.environ.get("TELEGRAM_API", "https://api.telegram.org")
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
INCOME = int(re.sub(r"\D", "", os.environ.get("INCOME", "")) or 0)
STATE = Path(os.environ.get("STATE_FILE", HERE / "state.json"))
STATS = STATE.with_name("stats.json")  # счёт по сайтам: прислано, подходит, интересно, мимо
KEEP_DAYS = 3  # исчезло на 3+ дня и вернулось = снова новое

SIGNAL = re.compile(r"\$\s?\d|bed(room)?s?\b|studio|\bunits?\b|\brent|apartment|vacan|wait\s?list|lottery|\bAMI\b|"
                    r"avenue|\bave\b|street|\bst\b|application|apply|household", re.I)
NOISE = re.compile(r"^(\W*|\d{1,4}|\d+\s+(results?|re-?rentals?|listings?|properties)|(posted\s+)?\d+\s+(min|hour|day|week)s?\s+ago|"
                   r"\d{1,2}[:/.]\d{2}.*|(mon|tues|wednes|thurs|fri|satur|sun)day.{0,25}|"
                   r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\.? \d{1,2},? \d{4}|©.*|copyright.*)$", re.I)
BLOCKED = re.compile(r"just a moment|security verification|verify you are (a )?human|access denied|attention required|captcha", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]*\w")
FORM = re.compile(r"apply|application|intake|interest form|solicitud|questionnaire|forms\.gle|docs\.google\.com/forms|"
                  r"jotform|adobesign|echosign|formassembly|typeform|/flow/public", re.I)
OTHER_AREA = re.compile(r"\bbronx\b|staten island|\b10[34]\d\d\b", re.I)
ALIASES = {"brooklyn": r"brooklyn|\b112\d\d\b", "queens": r"queens|flushing|jamaica|astoria|long island city|rockaway|\b11[1346]\d\d\b",
           "manhattan": r"manhattan|harlem|new york, (ny|new york)|\b10[012]\d\d\b", "new jersey": r"new jersey|\bNJ\b|jersey city",
           "hoboken": r"hoboken"}


def key(s):
    return hashlib.sha256(s.lower().encode()).hexdigest()[:16]


def clean_url(u):
    p = urlsplit(u)
    return f"{p.scheme}://{p.netloc}{p.path}".rstrip("/")


def numbers(text):
    return [float(x.replace(",", "")) for x in re.findall(r"\$\s?(\d[\d,]*(?:\.\d+)?)", text)]


def judge(text, cfg, region="NYC", income=None):
    """-> (решение, пояснения): skip = точно не подходит, quiet = сомнительно, ok = обычный алерт."""
    income = INCOME if income is None else income
    size, notes = cfg["household_size"], []
    wanted = "|".join(ALIASES.get(a.lower(), re.escape(a)) for a in cfg["wanted_areas"])
    if cfg.get("skip_other_boroughs") and region != "NJ" and OTHER_AREA.search(text) and not re.search(wanted, text, re.I):
        return "skip", ["другой район"]
    if re.search(r"\b(55|62|65)\s?(\+|and (older|over|up)|years)|\bsenior (housing|living|apartments)", text, re.I):
        return "skip", ["только для пожилых"]
    m = re.search(r"(\d+)\s*(?:person|people)?s?\s*(?:-|–|to)\s*(\d+)\s*(?:person|people)", text, re.I)
    if m and not int(m[1]) <= size <= int(m[2]):
        return "skip", [f"семья {m[1]}–{m[2]} чел."]
    people = {int(x) for x in re.findall(r"\b(\d)\s*(?:person|people)\b", text, re.I)}
    if not m and people and size not in people and len(people) == 1:
        return "skip", ["другой размер семьи"]
    beds = {int(x) for x in re.findall(r"\b(\d)\s*\+?[- ]?(?:bed(?:room)?s?\b|br\b)", text, re.I)}
    if re.search(r"studio", text, re.I):
        beds.add(0)
    if beds and min(beds) > size:
        return "skip", ["слишком большая квартира"]
    # Аренда = суммы от $400 до $20 000; пропускаем, только если даже самая низкая выше бюджета.
    rents = [n for n in numbers(text) if 400 <= n < 20000]
    if cfg.get("max_rent") and rents and min(rents) > cfg["max_rent"]:
        return "skip", [f"аренда от ${min(rents):,.0f}"]
    level = "ok"
    if cfg.get("max_rent") and not rents:
        notes.append("💵 цена не указана, проверь сам")
    amounts = [n for n in numbers(text) if n >= 20000]
    if income and len(amounts) >= 2:
        lo, hi = min(amounts), max(amounts)
        if lo <= income <= hi:
            notes.append(f"✅ доход попадает в диапазон ${lo:,.0f}–${hi:,.0f}")
        else:
            level = "quiet"
            notes.append(f"⚠️ доход вне диапазона ${lo:,.0f}–${hi:,.0f}")
    elif income and len(amounts) == 1 and re.search(r"max\w*\s+(household\s+)?income", text, re.I) and amounts[0] < income:
        level = "quiet"
        notes.append(f"⚠️ максимум дохода ${amounts[0]:,.0f}")
    elif income and region != "NJ":
        ami = [int(x) for x in re.findall(r"(\d{2,3})\s?%\s*(?:of\s+)?(?:the\s+)?(?:AMI|area median)", text, re.I)]
        cap = max(ami, default=0) * cfg["ami_100_nyc_for_household"] / 100
        if ami and cap < income:
            level = "quiet"
            notes.append(f"⚠️ {max(ami)}% AMI: лимит около ${cap:,.0f}")
    if re.search(r"mobility|vision/hearing|hearing[- /](and )?vision|visual(ly)?[ /-]", text, re.I):
        level = "quiet"
        notes.append("♿ возможно, квартира для людей с инвалидностью")
    return level, notes


def split_links(links):
    pdfs, forms, mails, pages = [], [], [], []
    for text, href in links:
        if href.startswith("mailto:"):
            mails += EMAIL.findall(href)
        elif FORM.search(text + " " + href):
            forms.append(href)
        elif re.search(r"\.(pdf|docx?)($|\?)", href, re.I):
            pdfs.append(href)
        else:
            pages.append(href)
    return [list(dict.fromkeys(x)) for x in (pdfs, forms, mails, pages)]


def find_new(pages, seen):
    """Новые строки и новые PDF -> блоки с текстом и ссылками."""
    blocks, used = [], set()
    for data in pages:
        lines, cards = data["lines"], data["cards"]
        fresh = [i for i, l in enumerate(lines) if not l["nav"] and not NOISE.match(l["t"]) and key(l["t"]) not in seen]
        picked, loose = [], []
        for i in fresh:
            (picked if lines[i]["card"] >= 0 else loose).append(i)
        ids = list(dict.fromkeys(lines[i]["card"] for i in picked))
        for n, c in enumerate(cards):
            if n not in ids and any(re.search(r"\.pdf($|\?)", h, re.I) and key(clean_url(h)) not in seen for _, h in c["links"]):
                ids.append(n)
        for c in ids:
            blocks.append((cards[c]["text"], cards[c]["links"]))
        groups = []
        for i in loose:
            if groups and i - groups[-1][-1] <= 4:
                groups[-1].append(i)
            else:
                groups.append([i])
        for g in groups:
            text = [lines[i]["t"] for i in range(g[0], min(g[-1] + 3, len(lines))) if not lines[i]["nav"]]
            joined = " ".join(text)
            blocks.append((text, [l for l in data["links"] if len(l[0]) > 3 and (l[0] in joined or len(text[0]) > 5 and text[0] in l[0])]))
        covered = {h for _, ls in blocks for _, h in ls}
        for t, h in data["links"]:
            if re.search(r"\.pdf($|\?)", h, re.I) and h not in covered and key(clean_url(h)) not in seen:
                blocks.append(([t or "Новый PDF", "Application / PDF"], [[t, h]]))
                covered.add(h)
    out = []
    owner = {}
    merged = []
    for text, links in blocks:  # куски одного объявления узнаём по общему PDF
        pdf = next((h for _, h in links if re.search(r"\.pdf($|\?)", h, re.I)), None)
        if pdf and pdf in owner:
            o = owner[pdf]
            o[0].extend(t for t in text if t not in o[0])
            o[1].extend(l for l in links if l not in o[1])
            continue
        merged.append((list(text), list(links)))
        if pdf:
            owner[pdf] = merged[-1]
    for text, links in merged:
        k = key(" ".join(text) + "".join(h for _, h in links))
        if k not in used and SIGNAL.search(" ".join(text)):
            used.add(k)
            out.append({"text": text, "links": links})
    return out


def all_keys(pages):
    ks = set()
    for d in pages:
        ks |= {key(l["t"]) for l in d["lines"] if not NOISE.match(l["t"])}
        ks |= {key(clean_url(h)) for _, h in d["links"] if re.search(r"\.pdf($|\?)", h, re.I)}
    return ks


class Failed(Exception):
    pass


async def settle(page):
    last = -1
    for _ in range(10):
        n = await page.evaluate("document.body ? document.body.innerText.length : 0")
        if n == last and n > 0:
            return
        last = n
        await page.wait_for_timeout(1000)


async def open_page(ctx, url):
    page = await ctx.new_page()
    resp = await page.goto(url, wait_until="domcontentloaded", timeout=40000)
    try:
        await page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass
    await settle(page)
    head = (await page.title()) + " " + (await page.evaluate("document.body.innerText"))[:600]
    if BLOCKED.search(head):
        raise Failed("сайт просит проверку от ботов")
    if resp and resp.status >= 400:
        raise Failed(f"ошибка HTTP {resp.status}")
    return page


async def read_frames(page, js):
    """Страница и встроенные в неё блоки: некоторые сайты держат объявления внутри iframe."""
    out = [await page.evaluate(js)]
    for f in page.frames[1:]:
        try:
            out.append(await asyncio.wait_for(f.evaluate(js), 10))
        except Exception:
            pass
    return out


async def read_site(ctx, site, js):
    page = await open_page(ctx, site["url"])
    try:
        if site.get("wait_for"):
            try:
                await page.wait_for_function("r => new RegExp(r, 'i').test(document.body.innerText)", arg=site["wait_for"], timeout=20000)
            except Exception:
                if "no results" not in (await page.evaluate("document.body.innerText")).lower():
                    raise Failed("список объявлений не загрузился")
            await settle(page)
        if site.get("load_more"):
            for _ in range(15):
                b = page.get_by_role("button", name=site["load_more"])
                if not await b.count() or not await b.first.is_visible():
                    break
                await b.first.evaluate("e => e.click()")
                await page.wait_for_timeout(1200)
        if site.get("click_first"):
            b = page.get_by_role("button", name=re.compile(site["click_first"], re.I))
            if not await b.count():
                raise Failed("не нашёл выбор города")
            await b.first.click()
            await page.wait_for_timeout(2500)
            await settle(page)
        out = await read_frames(page, js)
        if site.get("page_buttons"):
            for n in range(2, 11):
                b = page.locator("li", has_text=re.compile(rf"^\s*{n}\s*$"))
                if not await b.count():
                    break
                await b.last.evaluate("e => (e.querySelector('a,button') || e).click()")
                await page.wait_for_timeout(1500)
                await settle(page)
                out.append(await page.evaluate(js))
        for _ in range(site.get("next_pages", 0)):
            b = page.get_by_role("button", name="Next", exact=True)
            if not await b.count() or not await b.first.is_enabled():
                break
            await b.first.evaluate("e => e.click()")  # всплывающее окно не мешает
            await page.wait_for_timeout(2000)
            await settle(page)
            out.append(await page.evaluate(js))
        if sum(len(l["t"]) for d in out for l in d["lines"]) < 60:  # медленная страница: ждём и читаем ещё раз
            await page.wait_for_timeout(8000)
            out = await read_frames(page, js)
        if sum(len(l["t"]) for d in out for l in d["lines"]) < 60:
            print(f"  пусто: {await page.title()!r}, html {len(await page.content())}")
            raise Failed("страница пустая")
        return out
    finally:
        await page.close()


async def enrich(ctx, site, block, js):
    """Заходит на страницу объявления и ищет там анкету, PDF и почту."""
    text = " ".join(block["text"])
    pdfs, forms, mails, pages = split_links(block["links"])
    mails += [m for m in EMAIL.findall(text) if m not in mails]
    host = urlsplit(site["url"]).netloc
    detail = next((u for u in pages if urlsplit(u).netloc == host and clean_url(u) != clean_url(site["url"])
                   and urlsplit(u).path not in ("", "/")), None)
    extra = ""
    if detail:
        try:
            page = await open_page(ctx, detail)
            try:
                d = await page.evaluate(js)
            finally:
                await page.close()
            extra = " ".join(l["t"] for l in d["lines"] if not l["nav"])
            p2, f2, m2, _ = split_links(d["links"])
            pdfs, forms = list(dict.fromkeys(pdfs + p2)), list(dict.fromkeys(forms + f2))
            mails = list(dict.fromkeys(mails + EMAIL.findall(extra) + m2))
        except Exception as e:
            print(f"  подробности не открылись: {type(e).__name__}")
    return {**block, "pdfs": pdfs, "forms": forms, "mails": mails, "detail": detail, "extra": extra}


def tg(method, **data):
    import time
    for attempt in range(4):
        try:
            r = requests.post(f"{API}/bot{TOKEN}/{method}", json=data, timeout=40)
        except requests.exceptions.ConnectionError:  # связь оборвалась: пробуем ещё, адрес с токеном в лог не выводим
            if attempt == 3:
                raise RuntimeError("Telegram недоступен: связь обрывается") from None
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code == 429 and attempt < 3:
            time.sleep(min(r.json().get("parameters", {}).get("retry_after", 5), 60))
            continue
        return r


def send(text, quiet=False, buttons=None):
    extra = {"reply_markup": buttons} if buttons else {}
    r = tg("sendMessage", chat_id=CHAT, text=text, parse_mode="HTML", disable_notification=quiet,
           link_preview_options={"is_disabled": True}, **extra)
    if not r.ok:
        raise RuntimeError(f"Telegram не принял сообщение: HTTP {r.status_code}")  # токен в лог не попадает


def keyboard(site_id, vote=None):
    return {"inline_keyboard": [[
        {"text": ("✅ " if vote == "yes" else "") + "👍 Интересно", "callback_data": f"yes:{site_id}"},
        {"text": ("✅ " if vote == "no" else "") + "👎 Мимо", "callback_data": f"no:{site_id}"}]]}


def site_stats(stats, site):
    return stats["sites"].setdefault(key(site["url"]), {"name": site["name"], "sent": 0, "fit": 0, "yes": 0, "no": 0})


def read_votes(stats):
    """Забирает нажатия кнопок с прошлой проверки. Голос можно поменять, считается последний."""
    r = tg("getUpdates", offset=stats["offset"], allowed_updates=["message", "callback_query"])
    if not r.ok:
        return print(f"Кнопки не прочитаны: HTTP {r.status_code}")
    changed = {}
    for u in r.json().get("result", []):
        stats["offset"] = u["update_id"] + 1
        q = u.get("callback_query")
        if not q or str(q.get("message", {}).get("chat", {}).get("id")) != CHAT:
            continue
        vote, _, site_id = q.get("data", "").partition(":")
        rec, msg = stats["sites"].get(site_id), str(q["message"]["message_id"])
        if vote not in ("yes", "no") or not rec:
            continue
        old = stats["votes"].get(msg)
        if old != vote:
            if old:
                rec[old] -= 1
            rec[vote] += 1
            stats["votes"][msg] = vote
            changed[msg] = (site_id, vote)
    for msg, (site_id, vote) in changed.items():
        tg("editMessageReplyMarkup", chat_id=CHAT, message_id=int(msg), reply_markup=keyboard(site_id, vote))
    stats["votes"] = dict(list(stats["votes"].items())[-500:])
    print(f"Новых оценок: {len(changed)}")


def save_stats(stats):
    STATS.write_text(json.dumps(stats, ensure_ascii=False, indent=1), "utf-8")


def alert(site, b, level, notes, stats):
    e = html.escape
    body = "\n".join(dict.fromkeys(b["text"]))
    body = body[:900] + ("…" if len(body) > 900 else "")
    link = lambda u, t: f'<a href="{e(u, quote=True)}">{e(t)}</a>'
    out = [f"{'🏠' if level == 'ok' else '▫️'} <b>{e(site['name'])}</b>", "", e(body), ""] + [e(n) for n in notes]
    for i, u in enumerate(b["forms"][:3]):
        out.append("📝 " + link(u, "Анкета" + (f" {i + 1}" if i else "")))
    for i, u in enumerate(b["pdfs"][:3]):
        out.append("📄 " + link(u, "PDF" + (f" {i + 1}" if i else "")))
    if b["mails"]:
        out.append("✉️ " + e(", ".join(b["mails"][:3])) + ("" if b["forms"] else " (запроси анкету)"))
    out.append("🔗 " + link(b["detail"] or site["url"], "Открыть объявление" if b["detail"] else "Открыть сайт"))
    rec = site_stats(stats, site)
    send("\n".join(out), quiet=level != "ok", buttons=keyboard(key(site["url"])))
    rec["sent"] += 1
    rec["fit"] += level == "ok"
    save_stats(stats)
    for u in b["pdfs"][:2]:  # сам файл в чат; если Telegram не смог скачать, ссылка выше остаётся
        try:
            tg("sendDocument", chat_id=CHAT, document=u, disable_notification=True)
        except requests.RequestException:
            pass


def alert_stabilized(site, x, stats):
    e = html.escape
    url = rs.link_for(x, site)
    title = " · ".join(filter(None, [f"${x['price']:,.0f}", x["beds"]]))
    rec = site_stats(stats, site)
    send(f"🔑 <b>Rent stabilized</b> · {e(site['name'])}\n\n{e(x['address'])}\n{e(title)}\n\n{e(rs.note(x, site))}\n"
         f"🔗 <a href=\"{e(url, quote=True)}\">{'Открыть объявление' if x['link'] else 'Найти объявление'}</a>"
         f" · <a href=\"{e(site['url'], quote=True)}\">Сайт</a>", buttons=keyboard(key(site["url"])))
    rec["sent"] += 1
    rec["fit"] += 1
    save_stats(stats)


def show_chat_id():
    me = tg("getMe")
    if not me.ok:
        sys.exit(f"Telegram не принял токен (HTTP {me.status_code}). Проверь секрет TELEGRAM_BOT_TOKEN.")
    print("Токен верный, бот: @" + me.json()["result"]["username"])
    r = tg("getUpdates")
    if not r.ok:
        sys.exit(f"Telegram не отдал сообщения (HTTP {r.status_code})")
    ids = {u["message"]["chat"]["id"] for u in r.json().get("result", []) if "message" in u}
    for i in ids:
        tg("sendMessage", chat_id=i, text=f"Твой chat ID: {i}\nДобавь его в секрет TELEGRAM_CHAT_ID.")
    print("Chat ID отправлен тебе в Telegram." if ids else "Боту ещё никто не писал. Напиши ему любое сообщение и запусти ещё раз.")


async def main():
    if not TOKEN:
        return print("Жду секрет TELEGRAM_BOT_TOKEN, см. README")
    if not CHAT:
        return show_chat_id()
    cfg = json.loads((HERE / "config.json").read_text("utf-8"))
    sites = [s for s in json.loads(Path(os.environ.get("SITES_FILE", HERE / "sites.json")).read_text("utf-8")) if s.get("enabled", True)]
    state = json.loads(STATE.read_text("utf-8")) if STATE.exists() else {}
    stats = json.loads(STATS.read_text("utf-8")) if STATS.exists() else {"offset": 0, "sites": {}, "votes": {}}
    read_votes(stats)
    save_stats(stats)
    if os.environ.get("EXAMPLE") == "true":  # образец сообщения: реальная квартира, найденная до запуска
        site = next(x for x in sites if x["name"] == "iAfford NY")
        page = "https://iaffordny.com/re-rentals/2156930"
        alert(site, {"text": ["2337 Bedford Avenue, Unit 5F", "Brooklyn", "Rent: $2,125.64", "1-Bedroom, 1-3 People",
                              "2 People: $79,394 - $176,410"], "forms": [page], "pdfs": [], "mails": [], "detail": page},
              "ok", ["✅ доход попадает в диапазон $79,394–$176,410"], stats)
    js, today = (HERE / "extract.js").read_text("utf-8"), dt.date.today()
    oldest = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
    first_run, started, failed = not state, [], []
    digest, wanted = [], "|".join(ALIASES.get(a.lower(), re.escape(a)) for a in cfg["wanted_areas"])
    gate = asyncio.Semaphore(4)

    async with async_playwright() as p:
        browser = await p.chromium.launch()

        async def one(site):
            async with gate:
                ctx = await browser.new_context(locale="en-US", timezone_id="America/New_York")
                st = state.setdefault(site["url"], {"seen": {}, "fails": 0})
                try:
                    pages = await asyncio.wait_for(read_site(ctx, site, js), 150)
                    if site.get("kind") == "stabilized":
                        found = rs.listings(pages, site)
                        if not found and not site.get("may_be_empty"):
                            raise Failed("не нашёл объявления на странице")
                        return site, st, None, found, 0
                    found = []
                    if st["seen"]:
                        cands = []
                        for b in find_new(pages, st["seen"]):
                            if judge(" ".join(b["text"]), cfg, site.get("region", "NYC"))[0] != "skip":
                                cands.append(b)
                        for b in cands[:cfg["max_alerts_per_site"]]:
                            b = await enrich(ctx, site, b, js)
                            level, notes = judge(" ".join(b["text"]), cfg, site.get("region", "NYC"))
                            found.append((b, level, notes))
                        more = len(cands) - len(found)
                    else:
                        started.append(site["name"])
                        more = 0
                    return site, st, pages, found, more
                except Exception as e:
                    reason = str(e) if isinstance(e, Failed) else type(e).__name__
                    st["fails"] += 1
                    st["reason"] = reason
                    failed.append(site["name"])
                    print(f"[!] {site['name']}: {reason} ({st['fails']} подряд)")
                    if not first_run and st["fails"] == cfg["error_alert_after_failures"]:
                        send(f"⚠️ {html.escape(site['name'])}: не могу прочитать сайт ({html.escape(reason)}). "
                             f"Проверь вручную: {html.escape(site['url'])}", quiet=True)
                    return None
                finally:
                    await ctx.close()

        for job in asyncio.as_completed([one(s) for s in sites]):
            res = await job
            if not res:
                continue
            site, st, pages, found, more = res
            if pages is None:  # rent stabilized
                known = {k for s in sites if s.get("kind") == "stabilized" for k in state.get(s["url"], {}).get("seen", {})}
                fit = {rs.unit_key(x): x for x in found if rs.fits(x, cfg, OTHER_AREA, wanted)}
                new = [(k, x) for k, x in fit.items() if key(k) not in known]
                if st.get("started"):
                    for k, x in new[:cfg["max_alerts_per_site"]]:
                        alert_stabilized(site, x, stats)
                    if len(new) > cfg["max_alerts_per_site"]:
                        send(f"➕ {html.escape(site['name'])}: ещё {len(new) - cfg['max_alerts_per_site']} новых. {html.escape(site['url'])}")
                else:
                    digest += [(site, x) for _, x in new]
                st["started"] = True
                keep = (today - dt.timedelta(days=30)).isoformat()
                st["seen"] = {k: d for k, d in {**st["seen"], **{key(k): today.isoformat() for k in fit}}.items() if d >= keep}
                st["fails"] = 0
                st.pop("reason", None)
                STATE.write_text(json.dumps(state, indent=0, sort_keys=True), "utf-8")
                print(f"[ok] {site['name']}: объявлений {len(found)}, подходит {len(fit)}, новых {len(new) if st['started'] else 0}")
                continue
            for b, level, notes in found:
                alert(site, b, level, notes, stats)
            if more > 0:
                send(f"➕ {html.escape(site['name'])}: ещё {more} новых. {html.escape(site['url'])}")
            # Запоминаем только после отправки, чтобы сбой Telegram не съел объявление.
            st["seen"].update({k: today.isoformat() for k in all_keys(pages)})
            st["seen"] = {k: d for k, d in sorted(st["seen"].items()) if d >= oldest}
            st["fails"] = 0
            st.pop("reason", None)
            STATE.write_text(json.dumps(state, indent=0, sort_keys=True), "utf-8")
            print(f"[ok] {site['name']}: новых {len(found) + more}")
        await browser.close()

    STATE.write_text(json.dumps(state, indent=0, sort_keys=True), "utf-8")
    if digest:  # первый раз видим сайт: одно сообщение списком вместо десятков отдельных
        digest.sort(key=lambda p: p[1]["price"])
        for i in range(0, min(len(digest), 45), 15):
            send(f"🔑 <b>Rent stabilized: что есть сейчас</b> ({i + 1}–{min(i + 15, len(digest))} из {len(digest)})\n\n" + "\n".join(
                f"• ${x['price']:,.0f} · {html.escape(x['beds'])} · <a href=\"{html.escape(rs.link_for(x, s), quote=True)}\">{html.escape(x['address'])}</a>"
                for s, x in digest[i:i + 15]) + "\n\nДальше буду присылать только новые.")
    if first_run:
        send(f"✅ Бот запущен. Слежу за сайтами: {len(started)}. Текущие объявления запомнил, дальше пришлю только новые."
             + (f"\n\n⚠️ Не открылись: {html.escape(', '.join(failed))}" if failed else ""))
    if len(failed) == len(sites):
        sys.exit("Не открылся ни один сайт")


if __name__ == "__main__":
    asyncio.run(main())
