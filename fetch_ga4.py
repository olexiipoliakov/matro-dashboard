"""
fetch_ga4.py — тягне трафік із Google Analytics 4 і зберігає ga_data.json
Запускається через GitHub Actions разом з рештою збирачів.

Рахує по місяцях, у розрізі розділів сайту (ті самі категорії, що й на
сторінці SEO — щоб дві сторінки говорили однією мовою) і окремо виділяє
прямий трафік. Прямий тут — це не «люди, що набрали адресу руками»:
на matroluxe.ua це 70% користувачів із 8 секундами залученості й 1,35
перегляду на людину, тобто переважно боти. Тому в файл їдуть обидві
цифри, а сторінка дає перемикач: із прямим і без нього.
"""
import json, os, sys
from datetime import date, timedelta
from pathlib import Path
from google.oauth2 import service_account
from googleapiclient.discovery import build

# ── Ресурси ────────────────────────────────────────────────────────────────
# ID ресурса — це число після «p» в адресі GA4:
# analytics.google.com/analytics/web/#/a385957934p526423496/...
#                                              ^^^^^^^^^
PROPERTIES = [
    {"id": "526423496", "name": "Matroluxe UA",  "host": "matroluxe.ua"},
    {"id": "372229863", "name": "Matroluxe COM", "host": "matroluxe.com"},
    # Simpler — теж меблі (ліжка, матраци, комплекти), але слаги українські:
    # /lizhka/, /lizhko-san/, /mattress-leo-70kh190-sm/, /komplekt-nardo-leo/.
    # Тому правила нижче тримають обидва написання, російське й українське.
    {"id": "482442633", "name": "Simpler Shop",  "host": "simplershop.com.ua"},
]

# ── Класифікатор розділів ──────────────────────────────────────────────────
# Повторює CATEGORY_RULES із fetch_gsc.py: ключі й назви однакові, щоб
# показники GA і Search Console можна було класти поруч. Порядок важливий —
# спрацьовує перше правило, далі сторінка в інші розділи вже не потрапляє.
CATEGORY_RULES = [
    ("horeca",    "HoReCa",                 ["horeca"]),
    ("komplekty", "Комплекти меблів",       ["komplekty-mebeli", "mebel-dlya", "komplekt-"]),
    ("aksessuary","Текстиль та аксесуари",  ["aksessuary", "tekstil", "odeyala", "podushk",
                                              "namatrasnik", "zashchita-dlya-matrasa", "chehly"]),
    ("kuhni",     "Кухні",                  ["kuhni", "kuchni"]),
    ("korpus",    "Корпусні меблі",         ["korpusnaya", "korpusni", "stoly", "stoli", "stol-", "stil-",
                                              "tumb", "komod", "polki", "polyc", "penal", "konsoli"]),
    ("matrasy",   "Матраци",                ["matras", "matrac", "mattress", "topper", "toper", "futon"]),
    ("divany",    "Дивани",                 ["divan", "dyvan"]),
    ("krovati",   "Ліжка",                  ["krovat", "lizhk", "podium"]),
    ("shkafy",    "Шафи",                   ["shkaf", "shafa", "shafy", "hozh", "urban-"]),
    ("service",   "Сервісні сторінки",      ["o-kompanii", "markets", "dostavka", "vakansiyi",
                                              "dlya-dyzayneriv", "kontakty", "aktsii",
                                              "compare-products", "wishlist", "novelties",
                                              "account", "simplecheckout", "search"]),
]

OUT = Path(__file__).parent / "ga_data.json"
SCOPES = ["https://www.googleapis.com/auth/analytics.readonly"]
MONTHS_BACK = 24

# Пошта сервісного акаунта — їде у файл поруч із даними, щоб відповідь на
# «чому сайту немає на сторінці» була видна на самій сторінці. Причина
# майже завжди одна: доступ у GA4 видали не цій пошті.
SERVICE_ACCOUNT_EMAIL = ""

# Ключ той самий, що й у Search Console: один сервісний акаунт на все.
# GA4_SERVICE_ACCOUNT_JSON — на випадок, якщо колись знадобиться окремий.
KEY_ENV = (os.environ.get("GA4_SERVICE_ACCOUNT_JSON", "")
           or os.environ.get("GSC_SERVICE_ACCOUNT_JSON", ""))
KEY_FILE_CANDIDATES = [
    Path(__file__).parent / "ga4_key.json",
    Path(__file__).parent / "gsc_key.json",
]


# ── Авторизація ────────────────────────────────────────────────────────────
def get_credentials():
    info = None
    if KEY_ENV:
        info = json.loads(KEY_ENV)
    else:
        for path in KEY_FILE_CANDIDATES:
            if path.exists():
                info = json.loads(path.read_text())
                break
    if info is None:
        raise RuntimeError(
            "Ключ не знайдено: задайте GA4_SERVICE_ACCOUNT_JSON або "
            "GSC_SERVICE_ACCOUNT_JSON, або покладіть ga4_key.json поруч")
    global SERVICE_ACCOUNT_EMAIL
    SERVICE_ACCOUNT_EMAIL = info.get("client_email", "")
    print(f"сервісний акаунт: {SERVICE_ACCOUNT_EMAIL or '?'}")
    return service_account.Credentials.from_service_account_info(info, scopes=SCOPES)


def get_data_service(creds):
    return build("analyticsdata", "v1beta", credentials=creds, cache_discovery=False)


def accessible_properties(creds):
    """Які ресурси сервісний акаунт взагалі бачить. Потребує ввімкненого
    Admin API; якщо він вимкнений — не привід валити весь запуск, просто
    не буде діагностики."""
    try:
        admin = build("analyticsadmin", "v1beta", credentials=creds, cache_discovery=False)
        found = []
        page = None
        while True:
            resp = admin.accountSummaries().list(pageSize=200, pageToken=page).execute()
            for acc in resp.get("accountSummaries", []):
                for prop in acc.get("propertySummaries", []):
                    # property — рядок виду "properties/526423496"
                    found.append({
                        "id": prop.get("property", "").split("/")[-1],
                        "name": prop.get("displayName", ""),
                        "account": acc.get("displayName", ""),
                    })
            page = resp.get("nextPageToken")
            if not page:
                break
        return found
    except Exception as e:
        print(f"  ℹ список ресурсів недоступний ({e.__class__.__name__}), "
              f"працюю за ID з конфігурації")
        return []


# ── Запити ─────────────────────────────────────────────────────────────────
def _regex(words):
    return "|".join(words)


def _category_filter(index):
    """Фільтр «сторінка належить саме цьому розділу».

    Правила впорядковані, спрацьовує перше — отже розділ №5 це «підходить
    під свої слова І не підходить під слова розділів 1–4». Регулярки в GA4
    це RE2, а він не вміє lookahead, тож «не раніші» доводиться вішати
    окремою умовою notExpression, а не в самому виразі.
    """
    own = _regex(CATEGORY_RULES[index][2])
    earlier = [w for _, _, words in CATEGORY_RULES[:index] for w in words]
    own_filter = {
        "filter": {
            "fieldName": "pagePath",
            "stringFilter": {"matchType": "PARTIAL_REGEXP", "value": own,
                             "caseSensitive": False},
        }
    }
    if not earlier:
        return own_filter
    return {
        "andGroup": {"expressions": [
            own_filter,
            {"notExpression": {
                "filter": {
                    "fieldName": "pagePath",
                    "stringFilter": {"matchType": "PARTIAL_REGEXP",
                                     "value": _regex(earlier), "caseSensitive": False},
                }
            }},
        ]}
    }


def run_report(service, property_id, start, end, dimension_filter=None):
    """Місяць × канал. Розріз по каналах потрібен рівно для того, щоб
    відняти Direct — у GA4 немає метрики «сесії без прямого трафіку»,
    її доводиться складати самому."""
    body = {
        "dateRanges": [{"startDate": str(start), "endDate": str(end)}],
        "dimensions": [{"name": "yearMonth"}, {"name": "sessionDefaultChannelGroup"}],
        "metrics": [{"name": "sessions"},
                    {"name": "activeUsers"},
                    {"name": "screenPageViews"},
                    {"name": "userEngagementDuration"}],
        "limit": 100000,
        "keepEmptyRows": False,
    }
    if dimension_filter:
        body["dimensionFilter"] = dimension_filter
    resp = service.properties().runReport(
        property=f"properties/{property_id}", body=body).execute()
    return resp.get("rows", [])


def _num(value, integer=True):
    try:
        return int(float(value)) if integer else round(float(value), 2)
    except (TypeError, ValueError):
        return 0


def fold_rows(rows):
    """Згортає місяць × канал у місяць, окремо накопичуючи прямий трафік.

    activeUsers по місяцях скласти не можна — та сама людина в двох каналах
    порахується двічі. Тому «без прямого» для користувачів рахуємо як
    різницю загального й прямого, і це верхня межа, а не точне число:
    людина, в якої були і прямі, і органічні сесії, сидить в обох групах.
    Сесії й перегляди складаються чесно.
    """
    months = {}
    for row in rows:
        dims = [d.get("value", "") for d in row.get("dimensionValues", [])]
        mets = [m.get("value", "0") for m in row.get("metricValues", [])]
        if len(dims) < 2:
            continue
        ym, channel = dims[0], dims[1]
        key = f"{ym[:4]}-{ym[4:]}" if len(ym) == 6 else ym
        slot = months.setdefault(key, {
            "sessions": 0, "users": 0, "views": 0, "engagement": 0,
            "direct": {"sessions": 0, "users": 0, "views": 0, "engagement": 0},
            "channels": {},
        })
        sessions, users = _num(mets[0]), _num(mets[1])
        views, engagement = _num(mets[2]), _num(mets[3])
        slot["sessions"] += sessions
        slot["users"] += users
        slot["views"] += views
        slot["engagement"] += engagement
        slot["channels"][channel] = slot["channels"].get(channel, 0) + sessions
        if channel == "Direct":
            d = slot["direct"]
            d["sessions"] += sessions
            d["users"] += users
            d["views"] += views
            d["engagement"] += engagement
    return months


def fetch_property(service, prop, start, end):
    print(f"\n[{prop['name']}] ресурс {prop['id']}")
    data = {
        "site_name": prop["name"],
        "host": prop["host"],
        "property_id": prop["id"],
        "total": {},
        "categories": [],
    }
    data["total"] = fold_rows(run_report(service, prop["id"], start, end))
    print(f"  ✓ разом: {len(data['total'])} міс.")
    for i, (key, title, _) in enumerate(CATEGORY_RULES):
        rows = run_report(service, prop["id"], start, end, _category_filter(i))
        months = fold_rows(rows)
        data["categories"].append({"key": key, "title": title, "months": months})
        last = max(months) if months else None
        tail = f", останній {last}: {months[last]['sessions']} сесій" if last else ""
        print(f"  ✓ {title}: {len(months)} міс.{tail}")
    return data


# ── Точка входу ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=== GA4 Data Fetch ===")
    try:
        creds = get_credentials()
        service = get_data_service(creds)
    except Exception as e:
        print(f"Помилка авторизації: {e}")
        sys.exit(1)

    available = accessible_properties(creds)
    if available:
        print(f"Доступно ресурсів у GA4: {len(available)}")
        for a in available:
            print(f"   • {a['id']} — {a['name']} ({a['account']})")

    end = date.today() - timedelta(days=1)
    first_of_month = end.replace(day=1)
    year, month = first_of_month.year, first_of_month.month - (MONTHS_BACK - 1)
    while month <= 0:
        month += 12
        year -= 1
    start = date(year, month, 1)
    print(f"Період: {start} — {end}")

    result = {"generated_at": str(date.today()), "sites": []}
    ok = True
    for prop in PROPERTIES:
        try:
            result["sites"].append(fetch_property(service, prop, start, end))
        except Exception as e:
            # Найчастіша причина — сервісному акаунту не дали доступ до
            # ресурса, або в проєкті вимкнений Google Analytics Data API.
            print(f"  ✗ {prop['name']}: {e}")
            print(f"    Додайте пошту сервісного акаунта (надрукована вище) "
                  f"в «Адміністратор → Доступ до ресурсу» з роллю «Переглядач».")
            ok = False

    # Ресурс, який цього разу не вивантажився, беремо з попереднього файлу —
    # інакше тимчасовий збій по одному сайту стирає з дашборда і другий.
    fresh = {s["site_name"] for s in result["sites"]}
    if len(fresh) < len(PROPERTIES) and OUT.exists():
        try:
            prev = json.loads(OUT.read_text())
        except Exception:
            prev = {}
        for old in prev.get("sites", []):
            if old.get("site_name") not in fresh and old.get("total"):
                old["stale_since"] = prev.get("generated_at", "")
                result["sites"].append(old)
                print(f"  ↺ {old.get('site_name')}: залишено дані від {old['stale_since']}")

    present = {s.get("site_name") for s in result["sites"]}
    result["access"] = {
        "service_account": SERVICE_ACCOUNT_EMAIL,
        "available": [a["id"] for a in available],
        "missing": [{"name": p["name"], "property_id": p["id"]}
                    for p in PROPERTIES if p["name"] not in present],
    }

    tmp = OUT.with_name(OUT.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    size = OUT.stat().st_size
    print(f"\n✓ ga_data.json збережено: сайтів {len(result['sites'])}, {size // 1024} КБ")
    if not ok:
        sys.exit(1)
