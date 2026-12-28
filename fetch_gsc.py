"""
fetch_gsc.py — тянет данные из Google Search Console и сохраняет seo_data.json
Запускается через GitHub Actions ежедневно.
"""
import json, os, re, sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse
from google.oauth2 import service_account
from googleapiclient.discovery import build

# ── Классификатор разделов сайта по URL ─────────────────────────────────────
# Порядок важен: сначала более специфичные правила, потом общие типы товара.
CATEGORY_RULES = [
    ("horeca",    "HoReCa",                 ["horeca"]),
    ("komplekty", "Комплекти меблів",       ["komplekty-mebeli", "mebel-dlya"]),
    ("aksessuary","Текстиль та аксесуари",  ["aksessuary", "odeyala", "podushki",
                                              "namatrasnik", "zashchita-dlya-matrasa", "chehly"]),
    ("kuhni",     "Кухні",                  ["kuhni", "kuchni"]),
    ("korpus",    "Корпусні меблі",         ["korpusnaya", "stoly", "tumby", "komod",
                                              "polki", "penal", "konsoli"]),
    ("matrasy",   "Матраци",                ["matras", "mattress", "topper", "futon"]),
    ("divany",    "Дивани",                 ["divan"]),
    ("krovati",   "Ліжка",                  ["krovat", "podium"]),
    ("shkafy",    "Шафи",                   ["shkaf", "shafa"]),
    ("service",   "Сервісні сторінки",      ["o-kompanii", "markets", "dostavka", "vakansiyi",
                                              "dlya-dyzayneriv", "kontakty", "aktsii",
                                              "compare-products", "wishlist", "novelties"]),
]

def _bucket_by_period(rows, key_index, start, period_days):
    """Групує рядки (date, <key>, ...) у зрізи по `period_days` днів.
    Повертає (periods_sorted, buckets[key][period_start] = {clicks,impressions,pos_w})."""
    buckets = defaultdict(lambda: defaultdict(lambda: {"clicks": 0, "impressions": 0, "pos_w": 0.0}))
    for r in rows:
        d = date.fromisoformat(r["keys"][0])
        k = r["keys"][key_index]
        idx = (d - start).days // period_days
        period_start = str(start + timedelta(days=idx * period_days))
        clicks = r.get("clicks", 0)
        impressions = r.get("impressions", 0)
        b = buckets[k][period_start]
        b["clicks"] += clicks
        b["impressions"] += impressions
        b["pos_w"] += r.get("position", 0) * max(impressions, 1)
    periods_sorted = sorted({p for kd in buckets.values() for p in kd.keys()})
    return periods_sorted, buckets

def _periods_list(buckets, key, periods_sorted):
    periods = []
    for p in periods_sorted:
        b = buckets.get(key, {}).get(p)
        if b and b["impressions"]:
            periods.append({
                "period_start": p, "clicks": b["clicks"], "impressions": b["impressions"],
                "position": round(b["pos_w"] / b["impressions"], 1),
            })
        else:
            periods.append({"period_start": p, "clicks": 0, "impressions": 0, "position": None})
    return periods

# Доступні розрізи для срезів позицій — тиждень / 2 тижні (за замовчуванням) / місяць
GRANULARITIES = {"7": 7, "14": 14, "30": 30}

def _precompute_all_granularities(rows, key_index, start):
    """Рахує buckets для ВСІХ трьох гранулярностей ОДИН РАЗ по всьому набору рядків
    (а не окремо для кожного запиту/сторінки — так було в першій версії і це давало
    O(запитів × рядків), тобто на тисячах запитів запуск міг тривати годинами).
    Повертає {"7": (periods_sorted, buckets), "14": (...), "30": (...)}."""
    out = {}
    for gkey, days in GRANULARITIES.items():
        out[gkey] = _bucket_by_period(rows, key_index, start, days)
    return out

def _periods_by_for_key(precomputed, key):
    """Швидко (O(periods), без повторного проходу по rows) бере periods_by для
    одного ключа з уже порахованих buckets."""
    out = {}
    for gkey, (periods_sorted, buckets) in precomputed.items():
        out[gkey] = _periods_list(buckets, key, periods_sorted)
    return out

def fetch_query_devices(service, url, start, end, row_limit=250000):
    """Розбивка позиції/кліків по пристроях (desktop/mobile/tablet) для кожного
    запиту за 28-денний період — без історії по періодах (щоб не роздувати дані)."""
    rows = query(service, url, start, end, ["query", "device"], row_limit=row_limit)
    agg = defaultdict(lambda: defaultdict(lambda: {"clicks": 0, "impressions": 0, "pos_w": 0.0}))
    for r in rows:
        q_text, device = r["keys"][0], r["keys"][1]
        clicks = r.get("clicks", 0)
        impressions = r.get("impressions", 0)
        b = agg[q_text][device.lower()]
        b["clicks"] += clicks
        b["impressions"] += impressions
        b["pos_w"] += r.get("position", 0) * max(impressions, 1)
    out = {}
    for q_text, devs in agg.items():
        out[q_text] = {}
        for device, b in devs.items():
            out[q_text][device] = {
                "clicks": b["clicks"],
                "impressions": b["impressions"],
                "position": round(b["pos_w"] / b["impressions"], 1) if b["impressions"] else None,
            }
    return out

def fetch_device_summary(service, url, start, end):
    """Загальна розбивка сайту по пристроях за 28 днів — для картки на дашборді."""
    rows = query(service, url, start, end, ["device"], row_limit=10)
    out = []
    for r in rows:
        clicks = r.get("clicks", 0)
        impressions = r.get("impressions", 0)
        out.append({
            "device": r["keys"][0],
            "clicks": clicks,
            "impressions": impressions,
            "ctr": round(r.get("ctr", 0) * 100, 2),
            "position": round(r.get("position", 0), 1),
        })
    out.sort(key=lambda x: -x["clicks"])
    return out

def fetch_cannibalization(service, url, start, end, row_limit=250000, top_n=80, min_share=0.1):
    """Знаходить запити, за якими в топі одночасно кілька сторінок сайту
    (канібалізація) — коли друга сторінка отримує не менше `min_share`
    показів відносно першої, інакше це просто шумовий хвіст."""
    rows = query(service, url, start, end, ["query", "page"], row_limit=row_limit)
    by_query = defaultdict(lambda: defaultdict(lambda: {"clicks": 0, "impressions": 0, "pos_w": 0.0}))
    for r in rows:
        q_text, page = r["keys"][0], r["keys"][1]
        clicks = r.get("clicks", 0)
        impressions = r.get("impressions", 0)
        b = by_query[q_text][page]
        b["clicks"] += clicks
        b["impressions"] += impressions
        b["pos_w"] += r.get("position", 0) * max(impressions, 1)

    result = []
    for q_text, pages in by_query.items():
        plist = []
        for page, b in pages.items():
            plist.append({
                "page": page, "clicks": b["clicks"], "impressions": b["impressions"],
                "position": round(b["pos_w"] / b["impressions"], 1) if b["impressions"] else None,
            })
        plist.sort(key=lambda x: -x["impressions"])
        if len(plist) < 2:
            continue
        top_impr = plist[0]["impressions"] or 1
        competing = [p for p in plist if p["impressions"] >= top_impr * min_share]
        if len(competing) < 2:
            continue
        total_clicks = sum(p["clicks"] for p in plist)
        result.append({"query": q_text, "total_clicks": total_clicks, "pages": competing})

    result.sort(key=lambda x: -x["total_clicks"])
    return result[:top_n]

def classify_category(page_url):
    try:
        path = urlparse(page_url).path.lower()
    except Exception:
        path = str(page_url).lower()
    path = re.sub(r'^/(ua|ru)/', '/', path)
    if path in ('', '/'):
        return ("home", "Головна")
    for key, name, keywords in CATEGORY_RULES:
        if any(k in path for k in keywords):
            return (key, name)
    return ("other", "Інше")

# ── Классификатор пошукових запитів ─────────────────────────────────────────
# Порядок важливий: брендові запити перевіряються першими (навіть якщо запит
# також згадує тип товару — це все одно брендовий трафік).
BRAND_SUBSTR = ["matro", "матро", "matroluxe", "leo", "лео", "toscano", "тоскано", "plume", "плюм"]
BRAND_WORDS  = ["сан", "тео", "нардо"]  # короткі назви — тільки як окреме слово, щоб не ловити зайве

# Ключі перевіряються як підрядки, тому українське й російське написання
# треба перелічувати окремо: «матрац» не містить у собі «матрас», а
# «топпер» — «топер». Без цього україномовні запити (а сайт саме
# україномовний) мовчки падали в «Інше».
QUERY_CATEGORY_RULES = [
    ("topery",  "Топери",  ["топер", "топпер", "topper"]),
    ("matrasy", "Матраци", ["матрас", "матрац", "matras", "mattress"]),
    ("divany",  "Дивани",  ["диван"]),
    ("lizhka",  "Ліжка",   ["ліжко", "ліжка", "кровать", "кровати", "krovat"]),
    ("shafy",   "Шафи",    ["шафа", "шафи", "шкаф"]),
]

# Бренд у кожного сайту свій. Якщо шукати «матро» в запитах simplershop,
# брендового трафіку там не знайдеться взагалі — і графік покаже нуль, хоча
# насправді бренд просто називається інакше. Тому перед обробкою кожного
# сайту підставляємо його власні списки.
_ACTIVE_BRAND_SUBSTR = BRAND_SUBSTR
_ACTIVE_BRAND_WORDS = BRAND_WORDS


def set_active_brand(site):
    global _ACTIVE_BRAND_SUBSTR, _ACTIVE_BRAND_WORDS
    _ACTIVE_BRAND_SUBSTR = site.get("brand_substr", BRAND_SUBSTR)
    _ACTIVE_BRAND_WORDS = site.get("brand_words", BRAND_WORDS)


def classify_query(q):
    text = (q or "").lower()
    if any(b in text for b in _ACTIVE_BRAND_SUBSTR) or \
       any(re.search(rf'\b{w}\b', text) for w in _ACTIVE_BRAND_WORDS):
        return ("brand", "Брендовий трафік")
    for key, name, keywords in QUERY_CATEGORY_RULES:
        if any(k in text for k in keywords):
            return (key, name)
    return ("other", "Інше (нішеві / загальні запити)")

# ── Настройки ──────────────────────────────────────────────────────────────
# alt_ids — запасні написання ресурсу в Search Console. Той самий сайт може
# бути доданий як URL-префікс (https://сайт/) або як домен (sc-domain:сайт),
# і сервісний акаунт бачить рівно те написання, до якого йому дали доступ.
# Перевіряємо всі варіанти й беремо той, що реально відкривається.
SITES = [
    {"id": "https://matroluxe.ua/",  "name": "Matroluxe UA",
     "alt_ids": ["sc-domain:matroluxe.ua"]},
    # matroluxe.com — другий сайт того самого бренду й того самого ринку
    # (українська мова, гривні, ті самі матраци). Тому brand_substr і
    # brand_words не перевизначаємо: бренд той самий, що й у matroluxe.ua.
    {"id": "https://matroluxe.com/", "name": "Matroluxe COM",
     "alt_ids": ["sc-domain:matroluxe.com",
                 "https://www.matroluxe.com/",
                 "http://matroluxe.com/",
                 "http://www.matroluxe.com/"]},
    {"id": "https://simplershop.com.ua/", "name": "Simpler Shop",
     "alt_ids": ["sc-domain:simplershop.com.ua",
                 "https://www.simplershop.com.ua/",
                 "http://simplershop.com.ua/"],
     "brand_substr": ["simpler", "сімплер", "симплер", "simplershop",
                      "ridnetut", "ріднетут", "рідне тут", "родное тут"],
     "brand_words": []},
]

OUT = Path(__file__).parent / "seo_data.json"
SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]

# Заповнюється в get_service() і їде у файл — щоб відповідь на «чому сайту
# немає на сторінці» була видна на самій сторінці, а не тільки в логу
# GitHub Actions, куди по кожному такому питанню лізти незручно.
SERVICE_ACCOUNT_EMAIL = ""

# Ключ — либо из переменной окружения (GitHub Actions), либо из файла рядом
KEY_ENV  = os.environ.get("GSC_SERVICE_ACCOUNT_JSON", "")
KEY_FILE = Path(__file__).parent / "gsc_key.json"

# ── Авторизация ────────────────────────────────────────────────────────────
def get_service():
    if KEY_ENV:
        info = json.loads(KEY_ENV)
    elif KEY_FILE.exists():
        info = json.loads(KEY_FILE.read_text())
    else:
        raise RuntimeError("GSC ключ не найден: задайте GSC_SERVICE_ACCOUNT_JSON или положите gsc_key.json рядом")
    # Пошта сервісного акаунта: саме її треба додати в «Користувачі та
    # дозволи» ресурса в Search Console. Найчастіша причина «немає доступу» —
    # додали власну пошту замість цієї, а дізнатись її інакше нізвідки:
    # приватний ключ лежить у секреті GitHub і в лог не потрапляє.
    global SERVICE_ACCOUNT_EMAIL
    SERVICE_ACCOUNT_EMAIL = info.get("client_email", "")
    print(f"сервісний акаунт: {SERVICE_ACCOUNT_EMAIL or '?'}")
    creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    return build("searchconsole", "v1", credentials=creds, cache_discovery=False)

# ── Запрос данных ──────────────────────────────────────────────────────────
GSC_API_PAGE_LIMIT = 25000  # жорсткий максимум GSC API за один запит

def query(service, site_url, start, end, dimensions, row_limit=1000):
    """Тягне рядки з GSC, автоматично пагінуючи через startRow, якщо
    row_limit перевищує ліміт API одного запиту (25000) — інакше дані
    за частину дат/запитів обрізаються мовчки (спостерігалось на практиці:
    навіть популярні запити типу "дивани" зникали з останнього періоду)."""
    all_rows = []
    start_row = 0
    remaining = row_limit
    while remaining > 0:
        page_size = min(remaining, GSC_API_PAGE_LIMIT)
        body = {
            "startDate": str(start),
            "endDate":   str(end),
            "dimensions": dimensions,
            "rowLimit": page_size,
            "startRow": start_row,
            "dataState": "final",
        }
        resp = service.searchanalytics().query(siteUrl=site_url, body=body).execute()
        rows = resp.get("rows", [])
        all_rows.extend(rows)
        if len(rows) < page_size:
            break  # останній рядок — далі даних немає
        start_row += page_size
        remaining -= page_size
    return all_rows

def fetch_category_months(service, url, months=16):
    """Покази, кліки й позиція по розділах сайту за кожен місяць, якнайдалі
    назад (Search Console тримає близько 16 місяців).

    Навіщо окремо від fetch_categories. Та дає 12 тижнів — на ній не видно
    ні сезону, ні порівняння з торішнім. А питання «попит на корпус росте
    чи падає» без року даних не має відповіді взагалі.

    Запитуємо помісячно, по одному запиту на місяць з розрізом [page].
    Можна було б одним запитом [date, page] на весь період, але там легко
    набігає понад сто тисяч рядків і сторінкування; тут — 16 передбачуваних
    запитів на кілька тисяч рядків кожен.

    ВАЖЛИВО для трактування: покази — це НЕ попит ринку. Вони залежать і
    від того, на яких позиціях сайт. Тому поруч із показами обовʼязково
    зберігається позиція: падіння показів при тій самій позиції — це
    справді попит, а падіння разом з позицією — це втрата видимості.
    """
    today = date.today()
    end = today - timedelta(days=3)
    out = {}
    cat_names = {}
    for i in range(months):
        # Межі місяця: йдемо назад від місяця, у якому закінчуються дані.
        y, m = end.year, end.month - i
        while m <= 0:
            m += 12
            y -= 1
        m_start = date(y, m, 1)
        nxt = date(y + (m == 12), (m % 12) + 1, 1)
        m_end = min(nxt - timedelta(days=1), end)
        if m_end < m_start:
            continue
        label = f"{y}-{m:02d}"
        try:
            rows = query(service, url, m_start, m_end, ["page"], row_limit=25000)
        except Exception as e:
            print(f"    ⚠ {label}: {e}")
            continue
        agg = defaultdict(lambda: {"clicks": 0, "impressions": 0, "pos_w": 0.0})
        for r in rows:
            key, name = classify_category(r["keys"][0])
            cat_names[key] = name
            impressions = r.get("impressions", 0)
            b = agg[key]
            b["clicks"] += r.get("clicks", 0)
            b["impressions"] += impressions
            b["pos_w"] += r.get("position", 0) * max(impressions, 1)
        for key, b in agg.items():
            out.setdefault(key, {"key": key, "name": cat_names[key], "months": {}})
            out[key]["months"][label] = {
                "clicks": b["clicks"], "impressions": b["impressions"],
                "position": round(b["pos_w"] / b["impressions"], 1) if b["impressions"] else None,
                # Неповний місяць (поточний) не можна порівнювати з повними.
                "days": (m_end - m_start).days + 1,
            }
    return sorted(out.values(), key=lambda c: -sum(
        v["impressions"] for v in c["months"].values()))


def fetch_categories(service, url, weeks=12):
    """Тянет (дата, страница) за последние `weeks` недель и группирует
    по разделу сайта и неделе: клики, показы, средневзвешенная позиция."""
    today = date.today()
    end = today - timedelta(days=3)
    start = end - timedelta(days=weeks * 7 - 1)
    rows = query(service, url, start, end, ["date", "page"], row_limit=25000)

    buckets = defaultdict(lambda: defaultdict(lambda: {"clicks": 0, "impressions": 0, "pos_w": 0.0}))
    cat_names = {}
    for r in rows:
        d = date.fromisoformat(r["keys"][0])
        page = r["keys"][1]
        key, name = classify_category(page)
        cat_names[key] = name
        week_start = str(d - timedelta(days=d.weekday()))
        clicks = r.get("clicks", 0)
        impressions = r.get("impressions", 0)
        b = buckets[week_start][key]
        b["clicks"] += clicks
        b["impressions"] += impressions
        b["pos_w"] += r.get("position", 0) * max(impressions, 1)

    weeks_sorted = sorted(buckets.keys())
    categories = []
    for key in sorted(cat_names.keys()):
        weekly = []
        for wk in weeks_sorted:
            b = buckets[wk].get(key)
            if b and b["impressions"]:
                weekly.append({
                    "week_start": wk,
                    "clicks": b["clicks"],
                    "impressions": b["impressions"],
                    "position": round(b["pos_w"] / b["impressions"], 1),
                })
            else:
                weekly.append({"week_start": wk, "clicks": 0, "impressions": 0, "position": None})
        categories.append({"key": key, "name": cat_names[key], "weekly": weekly})
    return categories

def fetch_query_categories(service, url, start_28, end, weeks=12, row_limit=250000, devices=None):
    """Тягне (date, query) за `weeks` тижнів (щоб мати й 28-денний зріз, і повну історію),
    класифікує кожен запит у категорію, і будує:
      - агрегати категорій за останні 28 днів (для барів і сортування)
      - для кожного запиту в категорії — клики/показы/CTR/позиція за 28 днів
        ТА історію позицій одразу в 3 розрізах (тиждень/2 тижні/місяць) за весь період `weeks` тижнів
      - розбивку по пристроях (desktop/mobile/tablet), якщо переданий словник `devices`
        (див. fetch_query_devices) — щоб не робити зайвий запит до API."""
    start_hist = end - timedelta(days=weeks * 7 - 1)
    rows = query(service, url, start_hist, end, ["date", "query"], row_limit=row_limit)
    devices = devices or {}

    cat_of_cache = {}
    cat_names = {}
    def cat_of(q):
        if q not in cat_of_cache:
            key, name = classify_query(q)
            cat_of_cache[q] = key
            cat_names[key] = name
        return cat_of_cache[q]

    cat_agg = defaultdict(lambda: {"clicks": 0, "impressions": 0, "pos_w": 0.0})
    query_28 = defaultdict(lambda: {"clicks": 0, "impressions": 0, "pos_w": 0.0})

    for r in rows:
        d = date.fromisoformat(r["keys"][0])
        q_text = r["keys"][1]
        key = cat_of(q_text)
        clicks = r.get("clicks", 0)
        impressions = r.get("impressions", 0)
        position = r.get("position", 0)

        if start_28 <= d <= end:
            b = cat_agg[key]
            b["clicks"] += clicks
            b["impressions"] += impressions
            b["pos_w"] += position * max(impressions, 1)
            qb = query_28[q_text]
            qb["clicks"] += clicks
            qb["impressions"] += impressions
            qb["pos_w"] += position * max(impressions, 1)

    all_queries = set(query_28.keys())

    # ОДИН прохід по всіх rows на кожну гранулярність (не на кожен запит!) —
    # раніше тут був виклик, що заново перебирав rows для кожного з тисяч
    # запитів і міг тривати годинами на реальних обсягах даних.
    precomputed = _precompute_all_granularities(rows, key_index=1, start=start_hist)

    queries_by_cat = defaultdict(list)
    for q_text in all_queries:
        key = cat_of(q_text)
        qb = query_28.get(q_text)
        qb_clicks = qb["clicks"] if qb else 0
        qb_impr = qb["impressions"] if qb else 0
        queries_by_cat[key].append({
            "query": q_text,
            "clicks": qb_clicks,
            "impressions": qb_impr,
            "ctr": round(qb_clicks / qb_impr * 100, 2) if qb_impr else 0,
            "position": round(qb["pos_w"] / qb["impressions"], 1) if qb and qb["impressions"] else None,
            "periods_by": _periods_by_for_key(precomputed, q_text),
            "devices": devices.get(q_text, {}),
        })

    total_clicks = sum(b["clicks"] for b in cat_agg.values()) or 1
    result = []
    for key, b in cat_agg.items():
        qs = sorted(queries_by_cat[key], key=lambda x: -x["clicks"])
        result.append({
            "key": key,
            "name": cat_names[key],
            "clicks": b["clicks"],
            "impressions": b["impressions"],
            "position": round(b["pos_w"] / b["impressions"], 1) if b["impressions"] else None,
            "queries_count": len(qs),
            "share": round(b["clicks"] / total_clicks * 100, 1),
            "queries": qs,
        })
    result.sort(key=lambda x: -x["clicks"])
    return result

def _period_history(rows, key_index, top_n, start):
    """Спільна логіка: із рядків (date, <key>) визначає top_n найкліковіших значень
    <key> (запит або сторінка) і будує їм історію позицій одразу в 3 розрізах
    (тиждень/2 тижні/місяць)."""
    totals = defaultdict(lambda: {"clicks": 0, "impressions": 0})
    for r in rows:
        k = r["keys"][key_index]
        totals[k]["clicks"] += r.get("clicks", 0)
        totals[k]["impressions"] += r.get("impressions", 0)
    top_keys = sorted(totals.keys(), key=lambda k: -totals[k]["clicks"])[:top_n]

    precomputed = _precompute_all_granularities(rows, key_index=key_index, start=start)

    result = []
    for k in top_keys:
        result.append({
            "key": k,
            "total_clicks": totals[k]["clicks"],
            "total_impressions": totals[k]["impressions"],  # аналог "частотності" — реального обсягу пошукового попиту GSC не дає
            "periods_by": _periods_by_for_key(precomputed, k),
        })
    return result

def fetch_page_history(service, url, weeks=12, top_n=20):
    """Історія позицій топ-N сторінок за останні `weeks` тижнів, одразу в 3 розрізах."""
    today = date.today()
    end = today - timedelta(days=3)
    start = end - timedelta(days=weeks * 7 - 1)
    rows = query(service, url, start, end, ["date", "page"], row_limit=25000)
    history = _period_history(rows, key_index=1, top_n=top_n, start=start)
    return [{"page": h["key"], "total_clicks": h["total_clicks"], "total_impressions": h["total_impressions"], "periods_by": h["periods_by"]} for h in history]

def fetch_site(service, site):
    url = site["id"]
    today = date.today()
    # GSC лагает на 3 дня
    end   = today - timedelta(days=3)
    start_28  = end - timedelta(days=27)   # последние 28 дней
    start_12m = end - timedelta(days=364)  # последние 12 месяцев

    print(f"  → Дневные данные {start_28} — {end}")
    daily_rows = query(service, url, start_28, end, ["date"])
    daily = []
    for r in daily_rows:
        daily.append({
            "date":       r["keys"][0],
            "clicks":     r.get("clicks", 0),
            "impressions": r.get("impressions", 0),
            "ctr":        round(r.get("ctr", 0) * 100, 2),
            "position":   round(r.get("position", 0), 1),
        })

    prev_start = start_28 - timedelta(days=28)
    prev_end   = start_28 - timedelta(days=1)
    print(f"  → Попередній період (порівняння) {prev_start} — {prev_end}")
    prev_rows = query(service, url, prev_start, prev_end, [], row_limit=1)  # без dimensions = один рядок-агрегат
    prev_agg = prev_rows[0] if prev_rows else {}
    prev_period = {
        "period":      f"{prev_start} — {prev_end}",
        "clicks":      prev_agg.get("clicks", 0),
        "impressions": prev_agg.get("impressions", 0),
        "ctr":         round(prev_agg.get("ctr", 0) * 100, 2),
        "position":    round(prev_agg.get("position", 0), 1) if prev_agg else None,
    }

    print(f"  → Месячные данные {start_12m} — {end}")
    monthly_rows = query(service, url, start_12m, end, ["date"])
    # группируем по месяцу
    by_month = {}
    for r in monthly_rows:
        m = r["keys"][0][:7]  # YYYY-MM
        if m not in by_month:
            by_month[m] = {"clicks": 0, "impressions": 0, "position_sum": 0, "count": 0}
        by_month[m]["clicks"]       += r.get("clicks", 0)
        by_month[m]["impressions"]  += r.get("impressions", 0)
        by_month[m]["position_sum"] += r.get("position", 0) * r.get("clicks", 1)
        by_month[m]["count"]        += r.get("clicks", 1)
    monthly = []
    for m, v in sorted(by_month.items()):
        monthly.append({
            "month":      m,
            "clicks":     v["clicks"],
            "impressions": v["impressions"],
            "position":   round(v["position_sum"] / v["count"], 1) if v["count"] else 0,
            "ctr":        round(v["clicks"] / v["impressions"] * 100, 2) if v["impressions"] else 0,
        })

    print(f"  → Топ запросы")
    query_rows = query(service, url, start_28, end, ["query"], row_limit=50)
    queries = []
    for r in query_rows:
        queries.append({
            "query":      r["keys"][0],
            "clicks":     r.get("clicks", 0),
            "impressions": r.get("impressions", 0),
            "ctr":        round(r.get("ctr", 0) * 100, 2),
            "position":   round(r.get("position", 0), 1),
        })

    print(f"  → Топ страницы")
    page_rows = query(service, url, start_28, end, ["page"], row_limit=50)
    pages = []
    for r in page_rows:
        pages.append({
            "page":       r["keys"][0],
            "clicks":     r.get("clicks", 0),
            "impressions": r.get("impressions", 0),
            "ctr":        round(r.get("ctr", 0) * 100, 2),
            "position":   round(r.get("position", 0), 1),
        })

    print(f"  → Категорії по неділях")
    categories = fetch_categories(service, url, weeks=12)

    print(f"  → Розділи по місяцях за 16 місяців (попит і сезонність)")
    category_months = fetch_category_months(service, url, months=16)

    print(f"  → Розбивка по пристроях (desktop/mobile/tablet)")
    device_summary = fetch_device_summary(service, url, start_28, end)
    query_devices = fetch_query_devices(service, url, start_28, end)

    print(f"  → Канібалізація запитів (кілька сторінок в топі за один запит)")
    cannibalization = fetch_cannibalization(service, url, start_28, end)

    print(f"  → Запити за категоріями (бренд/матраци/топери/дивани/ліжка/шафи) + історія позицій (тиждень/2 тижні/місяць)")
    query_categories = fetch_query_categories(service, url, start_28, end, weeks=12, devices=query_devices)

    print(f"  → Історія позицій топ-сторінок (тиждень/2 тижні/місяць)")
    page_history = fetch_page_history(service, url, weeks=12, top_n=20)

    return {
        "site_url":  url,
        "site_name": site["name"],
        "period":    f"{start_28} — {end}",
        "daily":     daily,
        "monthly":   monthly,
        "queries":   queries,
        "pages":     pages,
        "categories": categories,
        "category_months": category_months,
        "query_categories": query_categories,
        "page_history": page_history,
        "prev_period": prev_period,
        "device_summary": device_summary,
        "cannibalization": cannibalization,
    }

def accessible_properties(service):
    """Ресурси, які реально бачить сервісний акаунт."""
    try:
        entries = service.sites().list().execute().get("siteEntry", [])
    except Exception as e:
        print(f"  ⚠ не вдалося отримати список ресурсів: {e}")
        return []
    return [e.get("siteUrl") for e in entries if e.get("siteUrl")]


def host_of(site_id):
    """Нормалізований хост ресурсу. sc-domain:matroluxe.com,
    https://www.matroluxe.com/ і http://matroluxe.com/ — це один сайт."""
    s = str(site_id).strip()
    if s.startswith("sc-domain:"):
        host = s[len("sc-domain:"):]
    else:
        host = urlparse(s).netloc or s
    host = host.lower().strip("/")
    return host[4:] if host.startswith("www.") else host


def resolve_site_id(site, available):
    """Обираємо те написання ресурсу, до якого є доступ."""
    for v in [site["id"]] + list(site.get("alt_ids", [])):
        if v in available:
            return v
    # Жодне з перелічених написань не збіглося — шукаємо за хостом. У Search
    # Console той самий сайт буває доданий як завгодно (домен, www, http,
    # навіть з портом), і перелічувати всі варіанти руками безнадійно:
    # matroluxe.com уже має пʼять альтернатив і все одно не знайшовся.
    # Порівнюємо саме хости цілком, а не підрядки, інакше matroluxe.com
    # зловив би matroluxe.com.ua.
    want = host_of(site["id"])
    for v in available:
        if host_of(v) == want:
            return v
    return None


# ── Main ───────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=== GSC Data Fetch ===")
    try:
        service = get_service()
    except Exception as e:
        print(f"Ошибка авторизации: {e}")
        sys.exit(1)

    available = accessible_properties(service)
    print(f"Доступно ресурсів у Search Console: {len(available)}")
    for a in available:
        print(f"   • {a}")

    result = {"generated_at": str(date.today()), "sites": []}
    ok = True
    for site in SITES:
        print(f"\n[{site['name']}]")
        resolved = resolve_site_id(site, available) if available else site["id"]
        if resolved is None:
            # Найчастіша причина — сервісному акаунту не дали доступ до ресурсу
            # або сайт доданий іншим написанням (домен замість URL-префікса).
            print(f"  ✗ немає доступу до {host_of(site['id'])}. "
                  f"Сервісний акаунт бачить лише: {sorted({host_of(a) for a in available}) or '— нічого —'}")
            print(f"    Додайте пошту сервісного акаунта (надрукована вище) "
                  f"в «Користувачі та дозволи» цього ресурса, роль «Обмежений».")
            ok = False
            continue
        if resolved != site["id"]:
            print(f"  ℹ ресурс відкривається як {resolved}")
        set_active_brand(site)
        try:
            data = fetch_site(service, dict(site, id=resolved))
            result["sites"].append(data)
            print(f"  ✓ готово: {len(data['daily'])} дней, {len(data['queries'])} запросов")
        except Exception as e:
            print(f"  ✗ ошибка: {e}")
            ok = False

    # Сайт, який цього разу не вивантажився, беремо з попереднього файлу.
    # Інакше тимчасовий збій по одному ресурсу стирає з дашборда і другий:
    # сторінка читає seo_data.json цілком, і чого в ньому немає — того немає.
    # Попередній файл читаємо ТІЛЬКИ якщо цього разу якийсь сайт не вивантажився.
    # Раніше його читали завжди — а це ще один повний розбір 40-мегабайтного
    # JSON (≈150 МБ обʼєктів у памʼяті) у процесі, який і без того тримає
    # щойно зібрані дані. На тарифі Starter (512 МБ) цього вистачало, щоб
    # Render убив інстанс за перевищення памʼяті.
    fresh = {s["site_name"] for s in result["sites"]}
    if len(fresh) < len(SITES):
        prev = {}
        if OUT.exists():
            try:
                prev = json.loads(OUT.read_text())
            except Exception:
                prev = {}
        for old_site in prev.get("sites", []):
            if old_site.get("site_name") not in fresh and old_site.get("daily"):
                old_site["stale_since"] = prev.get("generated_at", "")
                result["sites"].append(old_site)
                print(f"  ↺ {old_site.get('site_name')}: залишено дані від {old_site['stale_since']}")
        del prev

    # Діагностика доступу їде у файл поруч із даними. Сайт, якого немає в
    # result["sites"], на сторінці просто не має вкладки — і виглядає це так,
    # ніби дашборд зламався. Тут написано, чий це акаунт і що він насправді
    # бачить, тож сторінка може сказати це вголос.
    present = {s.get("site_name") for s in result["sites"]}
    result["access"] = {
        "service_account": SERVICE_ACCOUNT_EMAIL,
        "available": sorted({host_of(a) for a in available}),
        "missing": [{"name": s["name"], "host": host_of(s["id"])}
                    for s in SITES if s["name"] not in present],
    }

    tmp = OUT.with_name(OUT.name + ".tmp")
    # Пишемо потоком у файл і без відступів. json.dumps(..., indent=2) спершу
    # будував рядок на 41 МБ цілком у памʼяті — плюс ~200 МБ піку. Відступи в
    # машинному файлі нікому не потрібні, а розмір вони подвоюють: 41 МБ проти
    # 17 МБ. Сторінка качає цей файл при кожному відкритті, тож це ще й швидше.
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    print(f"\n✓ seo_data.json сохранён: сайтів {len(result['sites'])}")
    if not ok:
        sys.exit(1)
