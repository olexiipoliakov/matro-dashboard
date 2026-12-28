"""
fetch_bitrix.py — тянет Угоди (Deals), Ліди (Leads) та прострочені задачі
з Bitrix24 REST API через вхідний вебхук і зберігає bitrix_data.json.

Формат виводу навмисно "сирий" (по рядку на угоду/лід — так само, як
fetch_meta.py віддає по рядку на (дата, кампанія) в data.json) — це дозволяє
bitrix.html самостійно перерахувати будь-яку розбивку (воронку, менеджерів,
UTM, статуси) під довільно вибраний період, а не тільки під той, що був
зафіксований на момент генерації файлу.

Запускається через GitHub Actions за тим самим принципом, що й
fetch_meta.py / fetch_gsc.py.
"""
import json, os, re, sys, time
from datetime import date, datetime, timedelta
from pathlib import Path

# Один спосіб рахувати ключ телефону для обох збирачів — див. phone_key.py
from phone_key import phone_key
import urllib.request
import urllib.parse

# ── Настройки ──────────────────────────────────────────────────────────────
# Вхідний вебхук створюється в Bitrix24: Налаштування → Розробникам → Інше →
# Вхідний вебхук. Дай доступ до розділів "CRM" (crm) ТА "Задачі" (task) —
# без "task" прострочені задачі не потягнуться (fetch_overdue_tasks тоді
# просто поверне порожній список і залогує причину, решта не зламається).
# URL виглядає так: https://<портал>.bitrix24.eu/rest/<user_id>/<webhook_key>/
# Кладеться в GitHub Secret BITRIX_WEBHOOK_URL — у файл не вписувати.
WEBHOOK_URL = os.environ.get("BITRIX_WEBHOOK_URL", "").rstrip("/")

# Деякі хостинги (в т.ч. Bitrix24.eu) віддають "HTTP Error 403: Forbidden"
# на запити без "браузерного" User-Agent — стандартний urllib.request шле
# "Python-urllib/x.x", який часто банить анти-бот захист. Помічено при
# переїзді з GitHub Actions на Render: той самий вебхук раптом почав
# падати з 403 на всі методи одразу (crm.* і tasks.*).
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MatroDashboardBot/1.0)"}

DAYS_BACK = 90  # той самий горизонт, що й у fetch_meta.py (DATE_PRESET=last_90d)

OUT = Path(__file__).parent / "bitrix_data.json"

# ── Низькорівневий виклик REST-методу з пагінацією ──────────────────────────
def call(method, params=None, tries=3, result_key=None):
    """result_key потрібен для методів, де result — не список, а об'єкт
    з вкладеним списком (напр. tasks.task.list повертає {"tasks": [...]})."""
    if not WEBHOOK_URL:
        raise RuntimeError("BITRIX_WEBHOOK_URL не задано")
    params = params or {}
    all_items = []
    start = 0
    while True:
        q = dict(params)
        q["start"] = start
        url = f"{WEBHOOK_URL}/{method}.json?{urllib.parse.urlencode(q, doseq=True)}"
        data = None
        for attempt in range(tries):
            try:
                req = urllib.request.Request(url, headers=HTTP_HEADERS)
                with urllib.request.urlopen(req, timeout=30) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                break
            except Exception as e:
                if attempt == tries - 1:
                    raise RuntimeError(f"Bitrix API {method} failed: {e}")
        if "error" in data:
            raise RuntimeError(f"Bitrix API {method}: {data.get('error_description', data['error'])}")
        result = data.get("result", [])
        if result_key:
            result = result.get(result_key, []) if isinstance(result, dict) else []
        all_items.extend(result if isinstance(result, list) else [])
        nxt = data.get("next")
        if nxt is None or not result:
            break
        start = nxt
    return all_items

# ── Довідники (стадії угод, статуси/джерела лідів, користувачі) ────────────
def fetch_deal_stages():
    """{stage_id: {"name":..., "sort":..., "category_id":..., "semantics":...}}.
    semantics: 'S' (успішна), 'F' (провалена/забракована), 'P' (в роботі) —
    офіційне поле Bitrix, надійніше за пошук підрядка "WON"/"LOSE" в STAGE_ID."""
    stages = {}
    categories = call("crm.dealcategory.list")
    cat_ids = [0] + [int(c["ID"]) for c in categories]  # 0 — стандартна воронка
    for cat_id in cat_ids:
        try:
            rows = call("crm.dealcategory.stage.list", {"id": cat_id})
        except Exception:
            continue
        for r in rows:
            stages[r["STATUS_ID"]] = {
                "name": r["NAME"], "sort": int(r.get("SORT", 0)),
                "category_id": cat_id, "semantics": r.get("SEMANTICS", ""),
            }
    return stages

def fetch_lead_statuses():
    rows = call("crm.status.list", {"filter[ENTITY_ID]": "STATUS"})
    return {r["STATUS_ID"]: r["NAME"] for r in rows}

def fetch_lead_sources():
    rows = call("crm.status.list", {"filter[ENTITY_ID]": "SOURCE"})
    return {r["STATUS_ID"]: r["NAME"] for r in rows}

def fetch_users():
    """{user_id: "Ім'я Прізвище"} — для підпису менеджерів у сделках/лідах/задачах."""
    rows = call("user.get", {"ACTIVE": "true"})
    out = {}
    for u in rows:
        name = f"{u.get('NAME','')} {u.get('LAST_NAME','')}".strip()
        out[str(u["ID"])] = name or u.get("EMAIL") or f"ID {u['ID']}"
    return out

# ── Угоди (Deals) ────────────────────────────────────────────────────────────
DEAL_FIELDS = ["ID", "TITLE", "STAGE_ID", "CATEGORY_ID", "OPPORTUNITY", "CURRENCY_ID",
               "DATE_CREATE", "CLOSEDATE", "CLOSED", "SOURCE_ID", "ASSIGNED_BY_ID",
               # Потрібен, щоб дотягнути телефон клієнта й зіставити угоду з
               # вхідним дзвінком у Ringostat (модуль балів менеджерів).
               "CONTACT_ID",
               # «Додатково про джерело» — єдине місце, де видно, З ЯКОГО САЙТУ
               # замовлення. Джерело в усіх них однакове («WEB»), воронка одна,
               # поле «Матролюкс/cімплер» порожнє — відрізнити інакше нічим.
               "SOURCE_DESCRIPTION",
               "UTM_SOURCE", "UTM_MEDIUM", "UTM_CAMPAIGN", "UTM_CONTENT", "UTM_TERM"]

# Мітки сайтів у полі «Додатково про джерело». Зліва — те, що шукаємо в
# тексті (у нижньому регістрі), справа — та сама назва сайту, що її пише
# fetch_ringostat.py у дзвінках. Назви мають збігатись: таблиця магазинів
# зводить угоди й дзвінки саме за нею.
SITE_MARKERS = (
    ("matroluxecom", "matroluxe.com"),
    ("matroluxeua",  "matroluxe.ua"),
    ("simplershop",  "simplershop"),
)


def deal_site(d):
    """Сайт замовлення або '' — коли мітки немає.

    Самого тексту поля нікуди не зберігаємо: воно вільне, туди потрапляє
    що завгодно, аж до прізвищ, а файл даних лежить у публічному репозиторії.
    Назва сайту — рівно стільки, скільки потрібно таблиці."""
    hay = str(d.get("SOURCE_DESCRIPTION") or "").lower().replace(" ", "")
    for needle, name in SITE_MARKERS:
        if needle in hay:
            return name
    return ""

def fetch_deals(start_date):
    return call("crm.deal.list", {
        "filter[>=DATE_CREATE]": start_date.isoformat(),
        "select[]": DEAL_FIELDS,
        "order[DATE_CREATE]": "ASC",
    })

# ── Категоризація товарних позицій угод (методика DEAL_*.xls) ──────────────
# Джерело: docs/deal-categorization-methodology.md — ручна методика розбору
# дневного экспорта, перенесена сюди 1:1, щоб дашборд рахував те саме
# автоматично з тих самих даних Bitrix (продуктові рядки угод).

# Крок 1 — виключити угоду ЦІЛКОМ з товарообігу.
# "рекламация" додана поверх методики: по ній товар повертають і гроші
# віддають назад, тож у виручку дня вона потрапляти не має — так само,
# як відмова клієнта чи помилково заведена угода.
EXCLUDED_STAGE_NAMES = {"отказ клиента", "ошибочный", "рекламация"}

# Службовий рядок — не товар, у оборот не входить.
#
# Перевірка тільки НА ПОЧАТКУ назви. Раніше шукали підрядок будь-де, і через
# це «Ліжко ТЕО 160x200 … занос 2 поверх» ціною в 16 тисяч вважалось послугою
# і зникало з обороту: слово «занос» стояло всередині назви товару. Послугу
# заводять окремим рядком, і її назва з цього слова починається.
SERVICE_RE = re.compile(
    r"^\s*(?:наложк|наложен|наклад|налокж|доставк|достав|доств|достак|"
    r"занос|3анос|виніс|підйом на поверх|послуга збірки)", re.IGNORECASE)

# ── Категорія товарного рядка ───────────────────────────────────────────
# Порядок перевірок і є методикою: перший збіг перемагає, і саме від порядку
# залежить результат. Нижче кожне правило з поясненням, чому воно стоїть тут,
# а не вище чи нижче.

# 1. Назва ПОЧИНАЄТЬСЯ з «матрац» — це матрац цілком, навіть якщо далі
#    «+ Подушка»: подушка в такому комплекті окремої ціни не має. Саме через
#    те, що раніше аксесуари перевірялись першими, «Матрац LEO + Подушка»
#    цілою сумою падав в аксесуари й роздував їх.
MATTRESS_HEAD_RE = re.compile(
    r"^\s*(?:\(?ортопедичний\)?\s*|безпружинний\s*)?матра[цс]", re.IGNORECASE)

# 2. М'які меблі. «Ліжко ТЕО + матрац LEO» — це ліжко цілком, «Диван … три
#    подушки» — диван. Виняток — назви, що починаються з матраца/подушки/
#    ковдри: там слово «комплект» чи «каркас» стосується не меблів.
SOFT_RE = re.compile(r"ліжко|кровать|диван|подіум|крісло|каркас|комплект", re.IGNORECASE)
SOFT_SKIP_HEAD_RE = re.compile(r"^\s*(?:на)?(?:матрац|матрас|подушк|ковдра)", re.IGNORECASE)

# 3. «Сидіння для передпокою» — корпусні меблі, а не крісло: інакше його
#    забрало б правило м'яких меблів вище.
HALL_SEAT_RE = re.compile(r"сидіння для передпок", re.IGNORECASE)

# 4. Аксесуари. Сюди ж потрапляють рядки «ДОВОЗ …» (довіз аксесуара до
#    замовлення) і подарункові позиції по 0 грн: на суму вони не впливають,
#    але в кількості позицій рахуються.
ACCESSORY_RE = re.compile(
    r"наматрац|наматрас|підматрац|подматрас|підматарц|подушк|ковдра|чохол|чехол",
    re.IGNORECASE)

# 5-6. Решта меблів.
CASE_RE = re.compile(r"передпокій|прихож|\bтумба\b|\bстіл\b|\bстол\b|\bкомод\b|корпус",
                     re.IGNORECASE)
WARDROBE_RE = re.compile(r"шафа|шкаф|антресол|пенал", re.IGNORECASE)

CATEGORY_NAMES_PRODUCT = {
    "mattresses": "Матраци",
    "soft_furniture": "М'яка меблі",
    "wardrobes": "Шафи",
    "case_furniture": "Корпусні меблі",
    "accessories": "Аксесуари",
    "unrecognized": "Нерозпізнано",
}

# Назви, що не впізнались жодним правилом і пішли у фолбек «матраци».
# Збираємо, щоб наприкінці збору їх надрукувати: так видно, коли в CRM
# з'явився товар, якого методика ще не знає.
FALLBACK_NAMES = set()


def is_service_line(name):
    """Крок 2 — рядок-послуга (доставка/наложка/занос/підйом/збірка), не товар."""
    return bool(SERVICE_RE.match((name or "").strip()))

def has_sluzhbovka_flag(name):
    """Прапор «службовка» в назві — підсвічуємо, не виключаємо автоматично."""
    return "службов" in (name or "").lower()

def classify_product_category(name):
    """Категорія товарного рядка за методикою. Порядок перевірок критичний —
    пояснення до кожного кроку див. у регулярках вище."""
    n = (name or "").strip().lower()
    if not n:
        return "unrecognized"
    if MATTRESS_HEAD_RE.match(n):
        return "mattresses"
    if SOFT_RE.search(n) and not SOFT_SKIP_HEAD_RE.match(n):
        return "soft_furniture"
    if HALL_SEAT_RE.search(n):
        return "case_furniture"
    if ACCESSORY_RE.search(n):
        return "accessories"
    if CASE_RE.search(n):
        return "case_furniture"
    if WARDROBE_RE.search(n):
        return "wardrobes"
    # «Голі» назви моделей (Азалія, Прованс, Ліон, Бордо…) — це матраци.
    FALLBACK_NAMES.add(n[:60])
    return "mattresses"

def fetch_batch(commands, tries=3):
    """До 50 команд Bitrix REST за один HTTP-запит (batch.json). POST, а не GET —
    щоб не впертися в ліміт довжини URL при десятках угод в одному батчі."""
    if not WEBHOOK_URL:
        raise RuntimeError("BITRIX_WEBHOOK_URL не задано")
    body = {"halt": "0"}
    for k, v in commands.items():
        body[f"cmd[{k}]"] = v
    data_bytes = urllib.parse.urlencode(body).encode("utf-8")
    url = f"{WEBHOOK_URL}/batch.json"
    data = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data_bytes, method="POST", headers=HTTP_HEADERS)
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except Exception as e:
            if attempt == tries - 1:
                raise RuntimeError(f"Bitrix batch failed: {e}")
    if "error" in data:
        raise RuntimeError(f"Bitrix batch error: {data.get('error_description', data['error'])}")
    # Bitrix у batch віддає помилки ОКРЕМО по кожній команді, у result_error,
    # і загального "error" при цьому немає. Раніше ми це поле не дивились —
    # тому пачка, яка цілком упала по ліміту чи таймауту, виглядала як
    # «товарів немає». Виключення не було, except нижче не спрацьовував,
    # підстраховка не вмикалась, і у файл лягали порожні категорії та нулі
    # в обороті. Саме так оборот і зникав зі сторінки.
    res = data.get("result", {}) or {}
    out = res.get("result", {}) or {}
    errs = res.get("result_error", {}) or {}
    if errs and not out:
        first = list(errs.values())[0]
        if isinstance(first, dict):
            first = first.get("error_description") or first.get("error") or first
        raise RuntimeError(f"Bitrix batch: усі {len(errs)} команд повернули помилку: {first}")
    if errs:
        print(f"     ⚠ у пачці {len(errs)} команд з помилкою, решта {len(out)} — ок")
    return out

def fetch_lead_tasks(lead_ids, chunk_size=25):
    """Незавершені задачі лідів: {lead_id: {task_id, title, deadline, overdue}}.

    Привʼязка задачі до CRM у Bitrix — поле UF_CRM_TASK зі значеннями виду
    "L_<id>" для ліда й "D_<id>" для угоди. Окремого методу «задачі цього
    ліда» немає, тому питаємо по одному ліду, але пачками через batch —
    так само, як товарні рядки угод.

    Беремо лише тих лідів, що зараз у роботі: задач на порталі майже 17
    тисяч, з дедлайнами ще з 2023 року, і тягнути все заради 500 лідів
    немає сенсу. Якщо задач у ліда кілька — лишаємо найтермінову.
    """
    out = {}
    ids = [str(i) for i in lead_ids if i]
    today = date.today()
    for i in range(0, len(ids), chunk_size):
        chunk = ids[i:i + chunk_size]
        cmds = {}
        for j, lid in enumerate(chunk):
            # select саме списком з індексами: без дужок портал відповідає
            # HTTP 400 (той самий урок, що й у fetch_overdue_tasks).
            q = urllib.parse.urlencode({
                "filter[UF_CRM_TASK][0]": f"L_{lid}",
                "filter[!STATUS]": 5,                 # 5 = Завершена
                "select[0]": "ID", "select[1]": "TITLE", "select[2]": "DEADLINE",
                "select[3]": "STATUS", "select[4]": "RESPONSIBLE_ID",
            })
            cmds[f"t{j}"] = f"tasks.task.list?{q}"
        res = fetch_batch(cmds)
        for j, lid in enumerate(chunk):
            r = res.get(f"t{j}")
            rows = r.get("tasks", []) if isinstance(r, dict) else (r or [])
            best = None
            for t in rows or []:
                if str(_tv(t, "status", "STATUS") or "") == "5":
                    continue
                dl = _tv(t, "deadline", "DEADLINE")
                day = None
                if dl:
                    try:
                        day = date.fromisoformat(str(dl)[:10])
                    except ValueError:
                        day = None
                item = {
                    "task_id": str(_tv(t, "id", "ID") or ""),
                    "task_title": _tv(t, "title", "TITLE") or "(без назви)",
                    "task_deadline": day.isoformat() if day else "",
                    "task_overdue_days": (today - day).days if day else 0,
                }
                # Найтерміновіша: спершу та, що з дедлайном, і з ранішим.
                if best is None: best = item
                elif item["task_deadline"] and (not best["task_deadline"]
                     or item["task_deadline"] < best["task_deadline"]): best = item
            if best:
                out[lid] = best
    return out

def fetch_lead_reasons(lead_ids, chunk_size=50):
    """Причини забракування для списку лідів, батчами через crm.lead.get.

    Чому не одним crm.lead.list: списковий метод на цьому порталі не віддає
    користувацькі поля — ні перелічені поштучно, ні по масці "UF_*"; поле
    приходить порожнім, хоча в картці значення стоїть. crm.lead.get по
    одному ліду віддає його справно (перевірено вручну), тому тягнемо
    саме ним і лише по забракованих лідах, щоб не роздувати час вивантаження.

    Повертає {lead_id: (reason_id, reason_text)}.
    """
    out = {}
    lead_ids = list(lead_ids)
    for i in range(0, len(lead_ids), chunk_size):
        chunk = lead_ids[i:i + chunk_size]
        cmds = {f"l{j}": f"crm.lead.get?id={lid}" for j, lid in enumerate(chunk)}
        try:
            result = fetch_batch(cmds)
        except Exception as e:
            print(f"  ⚠ причини забракування: батч {i//chunk_size + 1} не вдався: {e}", flush=True)
            continue
        for j, lid in enumerate(chunk):
            row = result.get(f"l{j}") or {}
            if isinstance(row, dict):
                out[lid] = (_one(row.get(LEAD_REJECT_REASON_FIELD)),
                            _one(row.get(LEAD_REJECT_REASON_TEXT_FIELD)))
        # Пауза між батчами: забракованих лідів понад тисячу, а портал уже
        # відповідав 503 на щільну серію запитів.
        time.sleep(0.3)
    return out

def fetch_contact_phones(contact_ids, chunk_size=25):
    """{contact_id: [хеші телефонів]} — батчами, як і товарні рядки.

    У контакта може бути кілька номерів (робочий, мобільний), тому повертаємо
    список: дзвінок міг прийти з будь-якого з них.
    """
    out = {}
    ids = [c for c in dict.fromkeys(contact_ids) if c]
    for i in range(0, len(ids), chunk_size):
        chunk = ids[i:i + chunk_size]
        cmds = {f"c{j}": f"crm.contact.get?id={cid}" for j, cid in enumerate(chunk)}
        try:
            result = fetch_batch(cmds)
        except Exception as e:
            print(f"  ⚠ не вдалося отримати контакти (батч {i}): {e}")
            continue
        for j, cid in enumerate(chunk):
            c = result.get(f"c{j}") or {}
            keys = []
            for ph in (c.get("PHONE") or []):
                k = phone_key(ph.get("VALUE"))
                if k and k not in keys:
                    keys.append(k)
            if keys:
                out[cid] = keys
    return out


def fetch_deal_products(deal_ids, chunk_size=25, method="crm.deal.productrows.get"):
    """Товарні рядки для списку угод, батчами по `chunk_size` (ліміт Bitrix —
    50 команд на batch-запит, беремо з запасом). Повертає {deal_id: [rows]}.

    `method` дозволяє тим самим кодом забрати товари ліда
    (crm.lead.productrows.get) — у ліда є своя вкладка «Товари», і саме вона,
    а не текст заголовка, каже, про що була заявка."""
    out = {}
    deal_ids = list(deal_ids)
    for i in range(0, len(deal_ids), chunk_size):
        chunk = deal_ids[i:i + chunk_size]
        cmds = {f"d{j}": f"{method}?id={did}" for j, did in enumerate(chunk)}
        result = fetch_batch(cmds)
        for j, did in enumerate(chunk):
            out[did] = result.get(f"d{j}", []) or []
    return out

def build_deal_categories(deals_raw, product_rows_by_id, stage_names, rejected_only=False):
    """Крок 1-8 методики: для кожної угоди (крім LOSE/Ошибочный) рахує оборот
    по категоріях з її товарних рядків. Повертає сирий список по угодах —
    так само, як deals/leads — щоб bitrix.html міг перезрізати по будь-якому
    періоду на клієнті, а не тільки по тому, що зафіксовано на момент генерації.

    rejected_only=True рахує рівно навпаки — ТІЛЬКИ відмовлені угоди, і
    результат іде в окремий розділ deal_rejects. Окремий розділ, а не прапорець
    усередині deal_categories, бо цей список читають шість файлів (головна,
    kpi-trend, smm-crm, shop-table, shop, bitrix) і скрізь підсумовують без
    жодних перевірок: варто домішати туди відмови — і оборот усюди підскочить."""
    out = []
    for d in deals_raw:
        stage_id = d.get("STAGE_ID", "")
        stage_name = stage_names.get(stage_id, {}).get("name", "").strip().lower()
        if (stage_name in EXCLUDED_STAGE_NAMES) != rejected_only:
            continue  # крок 1

        deal_id = d.get("ID")
        rows = product_rows_by_id.get(deal_id, [])
        cat_sums = {"mattresses": 0.0, "soft_furniture": 0.0, "wardrobes": 0.0, "case_furniture": 0.0}
        accessories = 0.0
        unrecognized = 0.0
        turnover = 0.0
        wholesale_amount = 0.0
        flags = {"wholesale": False, "sluzhbovka": False, "empty_product": False}
        # Товарні рядки окремо — для топу товарів на головній. Раніше вони
        # рахувались у категорії й викидались, і топ доводилось би будувати
        # з короткого підпису «Матрац LEO + ще 2 поз.»: уся сума угоди
        # приписувалась би першій позиції. За листопад це 131 угода з 596 і
        # третина обороту не на тих товарах.
        prods = {}

        for r in rows:
            name = r.get("PRODUCT_NAME", "") or ""
            price = float(r.get("PRICE_BRUTTO") or r.get("PRICE") or 0)
            qty = float(r.get("QUANTITY") or 0)
            amount = price * qty

            if not name.strip() and amount:
                flags["empty_product"] = True  # потребує ручної перевірки — не додаємо в оборот
                continue
            if is_service_line(name):
                continue  # крок 2 — повністю виключено (не товар)
            if has_sluzhbovka_flag(name):
                flags["sluzhbovka"] = True
            if qty >= 15:  # оптова партія — приклади з методики: 44 шт/169k; 31+68+59 шт/361k
                flags["wholesale"] = True
                wholesale_amount += amount

            cat = classify_product_category(name)
            # Однакові назви в одній угоді складаємо: інакше той самий
            # матрац двома рядками дав би два записи в топі.
            key = name.strip()
            e = prods.get(key)
            if e is None:
                e = prods[key] = [0.0, 0.0]
            e[0] += qty
            e[1] += amount
            turnover += amount
            if cat == "accessories":
                accessories += amount
            elif cat in cat_sums:
                cat_sums[cat] += amount
            else:
                unrecognized += amount

        rec = {
            "deal_id": deal_id,
            "date": to_date(d.get("DATE_CREATE")),
            "source_id": d.get("SOURCE_ID", ""),
            "site": deal_site(d),
            "turnover": round(turnover, 2),
            "turnover_excl_wholesale": round(turnover - wholesale_amount, 2),
            "categories": {k: round(v, 2) for k, v in cat_sums.items()},
            "accessories": round(accessories, 2),
            "unrecognized": round(unrecognized, 2),
            # [назва, кількість, сума]. Відсортовано за сумою — якщо колись
            # доведеться різати довгі угоди, першими лишаться головні позиції.
            "products": [[k, round(v[0], 2), round(v[1], 2)]
                         for k, v in sorted(prods.items(), key=lambda kv: -kv[1][1])],
            "flags": flags,
        }
        if rejected_only:
            # Поля причини відмови в угоди немає — на відміну від ліда. Тому
            # розрізняємо відмови рівно так, як їх розрізняє сам Bitrix:
            # назвою стадії (відмова клієнта / помилковий / рекламація).
            rec["reject_stage"] = stage_names.get(stage_id, {}).get("name", "").strip()
            # Сума угоди з картки — коли товарних рядків у відмовленій угоді
            # немає зовсім (а таких більшість), це єдине число про її розмір.
            rec["amount"] = round(float(d.get("OPPORTUNITY") or 0), 2)
        out.append(rec)
    return out

# ── Ліди (Leads) ──────────────────────────────────────────────────────────
# Причина забракування ліда — користувацьке поле в Bitrix. Їх два:
# основне (список із 18 варіантів, ним і користуються менеджери) і старе
# текстове з майже такою ж назвою. Тягнемо обидва: якщо в списку порожньо,
# пробуємо текстове, щоб не втратити старі ліди.
LEAD_REJECT_REASON_FIELD = "UF_CRM_1720011123359"        # тип enumeration
LEAD_REJECT_REASON_TEXT_FIELD = "UF_CRM_1612946419988"   # тип string (застаріле)

LEAD_FIELDS = ["ID", "TITLE", "STATUS_ID", "SOURCE_ID", "OPPORTUNITY", "DATE_CREATE",
               "STATUS_SEMANTIC_ID", "ASSIGNED_BY_ID",
               # Та сама мітка сайту, що й в угодах. Зʼявиться лише у лідів,
               # створених після цієї зміни: заднім числом Bitrix її не
               # проставить, тож перші тижні вкладки магазинів по лідах
               # будуть неповними.
               "SOURCE_DESCRIPTION",
               # Телефон ліда — лише щоб порахувати хеш і зіставити лід із
               # дзвінком у Ringostat: у Bitrix не записано, з якого сайту
               # прийшов дзвінок, а в Ringostat це єдине місце, де видно.
               # Сам номер у файл даних не потрапляє (див. phone_key).
               "PHONE",
               "UTM_SOURCE", "UTM_MEDIUM", "UTM_CAMPAIGN", "UTM_CONTENT", "UTM_TERM",
               # Користувацькі поля crm.lead.list віддає ТІЛЬКИ по масці "UF_*".
               # Перелічені поштучно коди (UF_CRM_1720011123359 тощо) він мовчки
               # ігнорує — поле приходить порожнім, хоча в картці значення є.
               # Перевірено на живому ліді: crm.lead.get віддає "490",
               # а crm.lead.get зі списком кодів — порожній рядок.
               "UF_*"]

def call_object(method, params=None, tries=3):
    """Для методів, що повертають ОБ'ЄКТ, а не список (crm.lead.fields тощо).

    Звичайний call() написаний під списки: він склеює сторінки через extend
    і мовчки викидає все, що не список. На crm.lead.fields це давало порожній
    результат — довідник причин не завантажувався, і код 490 не було чим
    розшифрувати."""
    if not WEBHOOK_URL:
        raise RuntimeError("BITRIX_WEBHOOK_URL не задано")
    q = urllib.parse.urlencode(params or {}, doseq=True)
    url = f"{WEBHOOK_URL}/{method}.json" + (f"?{q}" if q else "")
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers=HTTP_HEADERS)
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except Exception as e:
            if attempt == tries - 1:
                raise RuntimeError(f"Bitrix API {method} failed: {e}")
    if "error" in data:
        raise RuntimeError(f"Bitrix API {method}: {data.get('error_description', data['error'])}")
    return data.get("result") or {}


def fetch_reject_reasons():
    """Довідник причин забракування: {id варіанта: текст}. Живе не в
    crm.status.list, а в описі самого поля ліда, тому питаємо crm.lead.fields."""
    try:
        fields = call_object("crm.lead.fields") or {}
    except Exception as e:
        print(f"  ⚠ не вдалося прочитати довідник причин забракування: {e}", flush=True)
        return {}
    field = fields.get(LEAD_REJECT_REASON_FIELD) or {}
    return {str(i.get("ID")): (i.get("VALUE") or "").strip()
            for i in (field.get("items") or []) if i.get("ID")}

def fetch_leads(start_date):
    return call("crm.lead.list", {
        "filter[>=DATE_CREATE]": start_date.isoformat(),
        "select[]": LEAD_FIELDS,
        "order[DATE_CREATE]": "ASC",
    })

# ── Прострочені задачі ────────────────────────────────────────────────────
def fetch_overdue_tasks():
    """Задачі з дедлайном у минулому, які не позначені виконаними.
    Потребує scope 'task' у вебхука — якщо його нема (чи фільтр не підходить
    під конкретний портал), Bitrix поверне помилку; викликач (main) ловить
    це окремо і не валить весь скрипт."""
    # Без мікросекунд і без "!DEADLINE": "" — саме ця комбінація раніше
    # ламала запит з HTTP 400 на деяких порталах.
    now_str = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    # select саме як масив (select[]) — з "select" без дужок портал відповідає
    # HTTP 400 і задачі не приходять узагалі. Перевірено перебором варіантів.
    rows = call("tasks.task.list", {
        "filter[<DEADLINE]": now_str,
        "filter[!STATUS]": 5,  # 5 = Завершена
        "select[]": ["ID", "TITLE", "DEADLINE", "STATUS", "RESPONSIBLE_ID", "GROUP_ID"],
    }, result_key="tasks")
    return rows

def _tv(task, *names):
    """tasks.task.list віддає поля в camelCase (id, deadline, responsibleId),
    а не у верхньому регістрі, як решта crm.* методів. Беремо перший ключ,
    який реально є, щоб не залежати від регістру."""
    for n in names:
        if n in task and task[n] not in (None, ""):
            return task[n]
    return None


def build_overdue(tasks, user_names):
    today = date.today()
    items = []
    for t in tasks:
        if str(_tv(t, "status", "STATUS") or "") == "5":  # підстраховка, якщо фільтр не спрацював
            continue
        deadline_str = _tv(t, "deadline", "DEADLINE")
        if not deadline_str:
            continue
        try:
            d = date.fromisoformat(str(deadline_str)[:10])
        except ValueError:
            continue
        days_overdue = (today - d).days
        if days_overdue <= 0:
            continue
        rid = str(_tv(t, "responsibleId", "RESPONSIBLE_ID") or "")
        items.append({
            "id": _tv(t, "id", "ID"),
            "title": _tv(t, "title", "TITLE") or "(без назви)",
            "deadline": str(deadline_str)[:10],      # для групування по днях
            "deadline_at": str(deadline_str),          # з часом — для показу в списку
            "days_overdue": days_overdue, "responsible_id": rid,
            "responsible_name": user_names.get(rid, rid or "(не призначено)"),
        })
    items.sort(key=lambda x: -x["days_overdue"])
    return items

# ── Перетворення в компактні "сирі" рядки для фронтенду ─────────────────────
def to_date(dt_str):
    return dt_str[:10] if dt_str else None  # Bitrix віддає ISO-8601 з таймзоною

def slim_deals(deals):
    out = []
    for d in deals:
        out.append({
            "id": d.get("ID"),
            "date": to_date(d.get("DATE_CREATE")),
            "stage_id": d.get("STAGE_ID", ""),
            "amount": float(d.get("OPPORTUNITY") or 0),
            "manager_id": str(d.get("ASSIGNED_BY_ID") or ""),
            "contact_id": str(d.get("CONTACT_ID") or ""),
            # SOURCE_ID уже запитувався у DEAL_FIELDS, але раніше губився тут —
            # без нього фронтенд не міг показати "джерело" для конкретної угоди
            # (тільки UTM, який на більшості угод порожній).
            "source_id": (d.get("SOURCE_ID") or "").strip(),
            "site": deal_site(d),
            "utm_source": (d.get("UTM_SOURCE") or "").strip(),
            "utm_campaign": (d.get("UTM_CAMPAIGN") or "").strip(),
            "utm_medium": (d.get("UTM_MEDIUM") or "").strip(),
        })
    return out

def _one(v):
    """Значення користувацького поля Bitrix → рядок. Множинні поля приходять
    списком, числові — числом, порожні — None/False."""
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    if v in (None, False):
        return ""
    return str(v).strip()


def lead_phone_keys(l):
    """Хеші телефонів ліда. У ліда їх може бути кілька (мобільний, робочий),
    тож повертаємо список — дзвінок міг прийти з будь-якого."""
    keys = []
    for ph in (l.get("PHONE") or []):
        k = phone_key(ph.get("VALUE") if isinstance(ph, dict) else ph)
        if k and k not in keys:
            keys.append(k)
    return keys


def slim_leads(leads):
    out = []
    for l in leads:
        out.append({
            "id": l.get("ID"),
            # Людський заголовок ліда (напр. ім'я з форми чи "Заявка з сайту") —
            # щоб у списку "Неякісні ліди" на дашборді не показувати голий ID.
            "title": (l.get("TITLE") or "").strip(),
            "date": to_date(l.get("DATE_CREATE")),
            "status_id": l.get("STATUS_ID", ""),
            "source_id": l.get("SOURCE_ID", ""),
            "site": deal_site(l),
            "phone_keys": lead_phone_keys(l),
            "semantic": l.get("STATUS_SEMANTIC_ID", ""),
            "amount": float(l.get("OPPORTUNITY") or 0),
            "manager_id": str(l.get("ASSIGNED_BY_ID") or ""),
            "utm_source": (l.get("UTM_SOURCE") or "").strip(),
            "utm_campaign": (l.get("UTM_CAMPAIGN") or "").strip(),
            "utm_medium": (l.get("UTM_MEDIUM") or "").strip(),
            # Причина забракування: id варіанта зі списку. Розшифровка —
            # у meta.reject_reasons, щоб не дублювати текст у кожному ліді.
            # Поле може прийти рядком, числом або списком (якщо у Bitrix його
            # колись зробили множинним) — зводимо все до одного рядка.
            "reject_reason": _one(l.get(LEAD_REJECT_REASON_FIELD)),
            "reject_reason_text": _one(l.get(LEAD_REJECT_REASON_TEXT_FIELD)),
        })
    return out

def product_rows_categories(rows):
    """Які товарні категорії є в наборі рядків. Та сама класифікація, що й
    в build_deal_categories, але без сум — для ліда важливо не «скільки», а
    «про що питали». Службові рядки (доставка, накладений платіж, збірка)
    не рахуються, інакше заявка на саму лише доставку виглядала б товарною."""
    out = []
    for r in rows or []:
        name = (r.get("PRODUCT_NAME") or "").strip()
        if not name or is_service_line(name):
            continue
        cat = classify_product_category(name)
        if cat not in out:
            out.append(cat)
    return out


def summarize_deal_products(rows):
    """Стисле людське резюме товарних позицій угоди для показу в списку
    "Угоди" на дашборді (напр. "Матрац Sleep 160×200" або "Матрац Sleep
    160×200 + ще 2 поз."). Пропускає рядки-послуги (доставка/наложка/збірка —
    та сама логіка кроку 2 методики категоризації) та порожні назви."""
    names = []
    seen = set()
    for r in rows:
        name = (r.get("PRODUCT_NAME") or "").strip()
        if not name or name in seen or is_service_line(name):
            continue
        seen.add(name)
        names.append(name)
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    return f"{names[0]} + ще {len(names) - 1} поз."

# ── Main ───────────────────────────────────────────────────────────────────
# Розділи, які мають сенс лише заповненими. Якщо Bitrix віддав порожнечу
# (портал під навантаженням, 503, урізаний scope вебхука), краще залишити
# вчорашні дані, ніж записати порожній розділ.
SECTION_IS_GOOD = {
    "meta": lambda v: isinstance(v, dict) and bool(v.get("stages")),
    "deals": lambda v: isinstance(v, list) and len(v) > 0,
    "leads": lambda v: isinstance(v, list) and len(v) > 0,
    "deal_categories": lambda v: isinstance(v, list) and len(v) > 0,
    "overdue_tasks": lambda v: isinstance(v, dict) and v.get("count") is not None,
}


# Швидкий збір: тягнемо лише останні дні й підмішуємо їх до вже зібраного.
# Навіщо. Повний прогін — це 90 днів, кілька тисяч угод, товарні рядки й
# телефони контактів; на 0.5 CPU це хвилини. А коли людині треба побачити
# замовлення, оформлене десять хвилин тому, перезбирати серпень немає сенсу.
QUICK_DAYS = 0
for _i, _a in enumerate(sys.argv):
    if _a == "--days" and _i + 1 < len(sys.argv):
        try: QUICK_DAYS = max(1, int(sys.argv[_i + 1]))
        except ValueError: QUICK_DAYS = 0

# Що склеюємо по датах. Решта розділів (довідники, прострочені задачі)
# збирається цілком — вони дешеві й не мають дат.
MERGE_BY_DATE = ("deals", "leads", "deal_categories", "deal_rejects")


def merge_window(result, prev, window_start):
    """Старі записи до вікна лишаємо, всередині вікна — беремо нові."""
    for key in MERGE_BY_DATE:
        fresh = result.get(key) or []
        old = [r for r in (prev.get(key) or [])
               if (r.get("date") or "") and r["date"] < window_start]
        result[key] = old + fresh
        print(f"     {key}: {len(old)} старих + {len(fresh)} свіжих")
    # Горизонт лишається попереднім: ми не звужували звіт, лише оновили хвіст.
    if prev.get("period_from"):
        result["period_from"] = prev["period_from"]


def save_result(result):
    """Зберігаємо результат, переносячи вцілілі розділи з попереднього файлу.

    Раніше файл переписувався цілком. Якщо Bitrix віддавав помилку по одному
    розділу, на його місце лягала порожнеча — і сторінка, яка читає файл
    цілком, показувала «Не вдалося завантажити bitrix_data.json». Саме звідси
    бралося «то працює, то не працює»: один невдалий запит знищував дані,
    зібрані вдалими.

    Запис атомарний (тимчасовий файл + rename): інакше падіння посеред
    запису лишало б обрізаний JSON, який не читається взагалі.
    """
    prev = {}
    if OUT.exists():
        try:
            prev = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            prev = {}

    carried = []
    for key, is_good in SECTION_IS_GOOD.items():
        if is_good(result.get(key)):
            continue
        if key in prev and is_good(prev.get(key)):
            result[key] = prev[key]
            carried.append(key)
    if carried:
        result["stale_sections"] = carried
        print(f"  ↺ залишено попередні дані для: {', '.join(carried)}")

    tmp = OUT.with_name(OUT.name + ".tmp")
    # Потоком і без відступів: рядок на весь файл більше не будується в
    # памʼяті, а сам файл стає вдвічі меншим. Відступи в машинному JSON
    # ніхто не читає, а сторінка качає цей файл при кожному відкритті.
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)


if __name__ == "__main__":
    print("=== Bitrix24 CRM Fetch ===")
    if not WEBHOOK_URL:
        print("⚠  Задайте BITRIX_WEBHOOK_URL (GitHub Secret).")
        sys.exit(1)

    # Швидкий режим має сенс лише тоді, коли є що доповнювати. Після
    # деплою диск Render чистий, і «оновити лише сьогодні» лишило б звіт
    # з одним днем замість трьох місяців — тому в такому разі мовчки
    # збираємо все.
    quick = QUICK_DAYS
    prev_data = {}
    # Читаємо попередній файл ЗАВЖДИ, а не тільки у швидкому режимі: він
    # потрібен як підстраховка, якщо крок із товарними позиціями впаде.
    if OUT.exists():
        try:
            prev_data = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            prev_data = {}
    if quick and not (prev_data.get("deals") and prev_data.get("deal_categories")):
        print("  ⚠ попередніх даних немає — швидкий збір пропущено, беру весь період")
        quick = 0

    start_date = date.today() - timedelta(days=(quick - 1) if quick else DAYS_BACK)
    if quick:
        print(f"  ⚡ швидкий збір: лише з {start_date}")
    ok = True
    # Час, а не лише дата. Без нього шапка дашборда писала «Оновлено:
    # 2026-09-30» — і це виглядало як «дані за сьогодні повні», хоча насправді
    # вони могли бути зняті о 14:57, коли з 23 угод дня в CRM було лише 11.
    # Саме на цьому й спіймали розбіжність із вивантаженням.
    result = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
              "generated_date": str(date.today()),
              "period_from": str(start_date)}
    user_names = {}
    try:
        print("  → Довідники (стадії угод, статуси/джерела лідів, користувачі)")
        stage_names = fetch_deal_stages()
        status_names = fetch_lead_statuses()
        source_names = fetch_lead_sources()
        user_names = fetch_users()
        reject_reasons = fetch_reject_reasons()
        print(f"     причин забракування у довіднику: {len(reject_reasons)}")
        # Адресу порталу дістаємо з вебхука (https://<портал>/rest/<id>/<ключ>/),
        # щоб сторінка могла зробити посилання на задачу й на профіль
        # відповідального. Сам ключ у файл даних не потрапляє.
        portal_url = "/".join(WEBHOOK_URL.split("/")[:3]) if WEBHOOK_URL else ""

        result["meta"] = {
            "portal_url": portal_url,
            "stages": stage_names,
            "lead_statuses": status_names,
            "lead_sources": source_names,
            "users": user_names,
            "reject_reasons": reject_reasons,
        }

        print(f"  → Угоди (Deals) з {start_date}")
        deals = fetch_deals(start_date)
        print(f"     знайдено: {len(deals)}")
        result["deals"] = slim_deals(deals)

        print(f"  → Ліди (Leads) з {start_date}")
        leads = fetch_leads(start_date)
        print(f"     знайдено: {len(leads)}")
        result["leads"] = slim_leads(leads)

        # Вкладка «Товари» ліда. Доти категорію заявки доводилось вгадувати
        # за текстом заголовка, а він у 92% лідів — просто імʼя клієнта, тож
        # будь-який розріз «по товару» рахувався по тій дрібці, де менеджер
        # щось дописав. Тут — те, що реально зазначено в картці.
        try:
            lead_rows = fetch_deal_products([l["id"] for l in result["leads"]],
                                            method="crm.lead.productrows.get")
            got = 0
            for l in result["leads"]:
                rows = lead_rows.get(l["id"]) or []
                l["cats"] = product_rows_categories(rows)
                l["product"] = summarize_deal_products(rows)
                if l["cats"]:
                    got += 1
            print(f"     товари вказані у {got} лідів з {len(result['leads'])}")
        except Exception as e:
            # Не валимо збір: без категорій ліда дашборд живе, просто розріз
            # «по товару» лишається порожнім і сторінка про це скаже.
            print(f"  ⚠ не вдалося отримати товари лідів: {e}")
            result["lead_products_error"] = str(e)

        # Причини забракування доводиться добирати окремо — див. коментар
        # у fetch_lead_reasons. Робимо це тільки для забракованих лідів.
        # Списковий метод уже віддає причину для більшості лідів (маска UF_*).
        # Добираємо через crm.lead.get лише тих, у кого вона не прийшла, —
        # це і швидше, і рятує, якщо портал колись знову перестане віддавати
        # користувацькі поля у списку.
        rejected_ids = [l["id"] for l in result["leads"]
                        if l.get("semantic") == "F"
                        and not (l.get("reject_reason") or l.get("reject_reason_text"))]
        if rejected_ids:
            print(f"  → Добираю причини забракування ({len(rejected_ids)} лідів без неї)")
            reasons = fetch_lead_reasons(rejected_ids)
            for l in result["leads"]:
                got = reasons.get(l["id"])
                if got:
                    l["reject_reason"], l["reject_reason_text"] = got
        # Розшифровуємо код у назву ТУТ, а не на сторінці. Інакше сторінка
        # залежить від meta.reject_reasons, і варто цьому довіднику не
        # завантажитись (503, або файл даних старший за код) — замість
        # "немає в наявності" користувач бачить "Причина #490".
        for l in result["leads"]:
            code = l.get("reject_reason")
            l["reject_reason_name"] = (reject_reasons.get(code) if code else "") \
                                      or l.get("reject_reason_text") or ""
        with_reason = sum(1 for l in result["leads"] if l.get("reject_reason_name"))
        print(f"     з причиною забракування: {with_reason}")
    except Exception as e:
        print(f"  ✗ ошибка (deals/leads): {e}")
        ok = False
        deals = []
        stage_names = {}

    # Задачі лідів, що в роботі. Саме вони — «відкладений попит»: відмови
    # не було, угоди теж, і єдине, що показує, живий цей лід чи забутий, —
    # дата наступного контакту.
    try:
        work_ids = [l["id"] for l in result.get("leads", []) if l.get("semantic") == "P"]
        print(f"  → Задачі по лідах у роботі ({len(work_ids)} лідів)")
        lead_tasks = fetch_lead_tasks(work_ids)
        for l in result.get("leads", []):
            t = lead_tasks.get(str(l.get("id")))
            if t:
                l.update(t)
        overdue_now = sum(1 for l in result.get("leads", [])
                          if (l.get("task_overdue_days") or 0) > 0)
        print(f"     із задачею: {len(lead_tasks)}, з них прострочених: {overdue_now}")
        result["lead_tasks_error"] = ""
    except Exception as e:
        # Не валимо збір: ліди без дати наступного контакту корисні й самі
        # по собі. Але причину кладемо у файл — сторінка її покаже, і не
        # доведеться вгадувати, чому в усіх лідів «задачі немає».
        print(f"  ⚠ не вдалося отримати задачі лідів: {e}")
        result["lead_tasks_error"] = str(e)

    # Товари з попереднього файлу. Крок нижче — найважчий у всьому зборі
    # (окремий batch-запит на кожні 25 угод), і саме він падає першим на
    # слабкому інстансі. Тримаємо вчорашні назви напохваті.
    prev_products = {d.get("id"): (d.get("product") or "")
                     for d in (prev_data.get("deals") or [])}

    try:
        # Товари тягнемо і для відмовлених угод теж. Раніше їх пропускали, і
        # через це на питання «що саме в нас не купили» відповіді не було
        # взагалі: у відмовленої угоди лишалась тільки сума. Ціна питання —
        # приблизно кожна десята угода, тобто один зайвий batch на 25 угод.
        eligible_ids = [d.get("ID") for d in deals]
        print(f"  → Товарні позиції угод ({len(eligible_ids)} угод, категоризація за методикою)")
        product_rows = fetch_deal_products(eligible_ids)
        deal_categories = build_deal_categories(deals, product_rows, stage_names)
        deal_rejects = build_deal_categories(deals, product_rows, stage_names, rejected_only=True)
        result["deal_categories"] = deal_categories
        result["deal_rejects"] = deal_rejects
        print(f"     категоризовано: {len(deal_categories)} угод, "
              f"відмовлених: {len(deal_rejects)}")

        # Причепляємо людське резюме товару до вже готового result["deals"] —
        # потрібно для списку "Угоди" в деталях менеджера на bitrix.html.
        # Якщо для угоди товарів не прийшло — лишаємо те, що було в
        # попередньому файлі, а не затираємо порожнім рядком.
        product_summary_by_id = {did: summarize_deal_products(rows) for did, rows in product_rows.items()}
        for d in result.get("deals", []):
            d["product"] = (product_summary_by_id.get(d["id"]) or "") \
                           or prev_products.get(d["id"], "")

        # Телефони контактів — лише хеші (див. phone_key). Потрібні модулю
        # балів, щоб зіставити угоду з вхідним дзвінком.
        try:
            print("  → Телефони контактів (для зіставлення з дзвінками)")
            phones = fetch_contact_phones(d.get("contact_id") for d in result["deals"])
            hit = 0
            for d in result["deals"]:
                keys = phones.get(d.get("contact_id")) or []
                if keys:
                    d["phone_keys"] = keys
                    hit += 1
            print(f"     угод з телефоном: {hit} з {len(result['deals'])}")
        except Exception as e:
            print(f"  ⚠ не вдалося отримати телефони контактів: {e}")
    except Exception as e:
        # Раніше тут лишався порожній список категорій, а в кожної угоди —
        # порожнє поле product. Один невдалий прогін стирав товари з файлу,
        # і на сторінці скрізь зʼявлялось «(товар не вказано)» — доки
        # наступний вдалий збір не поверне їх назад. Звідси й виглядало,
        # ніби товари видно через раз.
        #
        # Необовʼязковий крок, що впав, не повинен псувати дані, які вже
        # зібрані. Повертаємо все з попереднього файлу й голосно кажемо, що
        # дані застарілі — помилка їде в сам файл і видно її на сторінці.
        print(f"  ⚠ не вдалося категоризувати товарообіг: {e}")
        result["deal_categories"] = prev_data.get("deal_categories") or []
        result["deal_rejects"] = prev_data.get("deal_rejects") or []
        result["deal_categories_error"] = str(e)
        kept = 0
        for d in result.get("deals", []):
            old = prev_products.get(d["id"], "")
            if old:
                d["product"] = old
                kept += 1
        print(f"     товари з попереднього файлу збережено для {kept} угод"
              f", категорій збережено: {len(result['deal_categories'])}")

    try:
        print("  → Прострочені задачі")
        overdue_raw = fetch_overdue_tasks()
        overdue = build_overdue(overdue_raw, user_names)
        result["overdue_tasks"] = {"count": len(overdue), "items": overdue[:300]}
        print(f"     прострочено: {len(overdue)}")
    except Exception as e:
        # Найчастіша причина — у вебхука немає scope 'task'. Не валимо весь
        # скрипт через це: deals/leads все одно варто зберегти.
        print(f"  ⚠ не вдалося отримати задачі (можливо, вебхуку не вистачає доступу 'task'): {e}")
        result["overdue_tasks"] = {"count": None, "items": [], "error": str(e)}

    if quick:
        merge_window(result, prev_data, str(start_date))

    # Остання лінія оборони перед записом.
    #
    # Крок із товарами може не впасти з виключенням, а просто нічого не
    # повернути (див. result_error у fetch_batch). Тоді у файл пішли б угоди
    # без категорій — а це нулі в обороті на всіх сторінках. Якщо угоди є,
    # а категорій нема, хоча в попередньому файлі вони були, — лишаємо
    # попередні й кажемо про це вголос. Застарілий оборот чесніший за нуль.
    prev_rejects = prev_data.get("deal_rejects") or []
    if result.get("deals") and not result.get("deal_rejects") and prev_rejects:
        # За квартал відмов завжди кілька сотень, тож порожньо тут означає
        # не «відмов не було», а «товари не приїхали».
        result["deal_rejects"] = prev_rejects

    prev_cats = prev_data.get("deal_categories") or []
    if result.get("deals") and not result.get("deal_categories") and prev_cats:
        result["deal_categories"] = prev_cats
        if not result.get("deal_categories_error"):
            result["deal_categories_error"] = ("товарні позиції не повернулись (порожня "
                                               "відповідь) — категорії з попереднього збору")
        kept = 0
        for d in result.get("deals", []):
            old = prev_products.get(d["id"], "")
            if old and not (d.get("product") or ""):
                d["product"] = old
                kept += 1
        print(f"  ⚠ категорій не зібрано — лишаю {len(prev_cats)} з попереднього файлу"
              f" (товарів відновлено: {kept})")

    save_result(result)
    if "deals" in result and "leads" in result:
        print(f"\n✓ bitrix_data.json сохранён: {len(result['deals'])} угод, {len(result['leads'])} лідів")
    else:
        print("\n⚠ bitrix_data.json сохранён частково (deals/leads не вдалося отримати)")

    # Назви, які не впізнало жодне правило й які пішли у фолбек «матраци».
    # Якщо серед них опиниться щось явно не матрац — значить у CRM завели
    # товар, якого методика ще не знає, і правило треба дописати.
    if FALLBACK_NAMES:
        print(f"\nℹ  У «матраци» за фолбеком потрапило {len(FALLBACK_NAMES)} різних назв:")
        for n in sorted(FALLBACK_NAMES)[:25]:
            print(f"     · {n}")
        if len(FALLBACK_NAMES) > 25:
            print(f"     … і ще {len(FALLBACK_NAMES) - 25}")

    if not ok:
        sys.exit(1)
