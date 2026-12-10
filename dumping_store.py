# -*- coding: utf-8 -*-
"""
dumping_store.py — магазини, задачі й дзвінки менеджера з демпінгу.

Навіщо. Ціни відстежує окремий сервіс, і він добре знає, хто продає нижче
за нашу. Чого він не знає — що з цим зробили: кому подзвонили, коли, що
відповіли й коли передзвонити. Саме цей шар і живе тут.

Три сутності:

    магазин  — сайт, який демпінгує: назва, адреса, контакт, стан розмови
    задача   — «подзвонити такого-то числа», з датою й галочкою
    дзвінок  — запис про те, що вже зроблено: дата, хто дзвонив, результат

Задачі й дзвінки лежать в одній вкладці й різняться колонкою kind. Вони
завжди читаються разом (стрічка по магазину — це задачі й дзвінки впереміш
за датою), тому ділити їх на дві вкладки означало б два запити замість
одного заради косметики.

Сховище — Google Таблиця, та сама, що у FAQ та аудиту, тільки свої вкладки.
Диск на Render одноразовий: усе, записане під час роботи, зникає при
найближчому передеплої, тому локальний файл тут — лише запасний аеродром на
випадок, коли таблиця недоступна, а не основне місце.

Чому таблиця, а не база. Записів тут сотні на рік, не мільйони, а користь
від того, що в них можна залізти руками й подивитись очима — щодня.

Змінні середовища:
    FAQ_SHEET_ID               id таблиці (та сама, що для FAQ і аудиту)
    DUMPING_SHOPS_TAB          вкладка магазинів, за замовчуванням "DUMP_SHOPS"
    DUMPING_LOG_TAB            вкладка задач і дзвінків, за замовчуванням "DUMP_LOG"
    GSC_SERVICE_ACCOUNT_JSON   ключ сервісного акаунта
"""
import json
import os
import threading
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).parent
LOCAL_FILE = BASE_DIR / "dumping_local.json"

SHEET_ID = os.environ.get("FAQ_SHEET_ID", "").strip()
SHOPS_TAB = os.environ.get("DUMPING_SHOPS_TAB", "DUMP_SHOPS").strip() or "DUMP_SHOPS"
LOG_TAB = os.environ.get("DUMPING_LOG_TAB", "DUMP_LOG").strip() or "DUMP_LOG"
KEY_ENV = os.environ.get("GSC_SERVICE_ACCOUNT_JSON", "")
KEY_FILE = BASE_DIR / "gsc_key.json"

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

SHOP_HEADER = ["id", "name", "site", "person", "phone", "status",
               "note", "author", "created_at", "archived"]
LOG_HEADER = ["id", "shop_id", "kind", "text", "due", "status",
              "result", "author", "created_at", "done_at",
              # Поля під телефонію. Заводимо їх зараз, хоча синхронізація
              # з Бінотелом буде пізніше: вкладка переписується цілком, і
              # дописати колонку до таблиці, в якій уже лежить робота за
              # півроку, дорожче, ніж завести її порожньою сьогодні.
              #   source   manual | binotel — звідки запис
              #   call_id  generalCallID у Бінотелі, по ньому береться запис розмови
              #   internal внутрішній номер співробітника
              #   billsec  тривалість розмови в секундах
              "source", "call_id", "internal", "billsec"]

# Стан розмови з магазином. Не «етап воронки»: тут важливо лише, чи треба
# ще дзвонити, і якщо ні — то чому.
SHOP_STATUSES = {
    "new":     "новий",
    "work":    "в роботі",
    "agreed":  "домовились",
    "ignore":  "ігнорує",
    "legal":   "передано юристам",
    "closed":  "не актуально",
}

# Чим закінчився дзвінок. Коротко й без відтінків: що детальніше — у
# коментар. Довгі списки результатів ніхто не заповнює чесно.
CALL_RESULTS = {
    "agreed":   "підняли ціну",
    "promised": "обіцяли",
    "refused":  "відмовили",
    "noanswer": "не додзвонився",
    "other":    "інше",
}

LOG_KINDS = ("task", "call")

# Магазин без задачі — це магазин, про який забули. Сторінка таке
# підсвічує, і це головна користь усієї затії.
STALE_AFTER_DAYS = 30


class StorageError(Exception):
    """Не вдалося записати в таблицю. Піднімаємо нагору, щоб людина
    побачила причину, а не вирішила, що запис зберігся."""


def _readable(e):
    text = str(e)
    if "403" in text or "PERMISSION_DENIED" in text or "insufficient" in text.lower():
        return ("Таблиця відкрита лише для читання. Дайте сервісному акаунту "
                "доступ «Редактор» до неї.")
    if "404" in text or "notFound" in text:
        return "Таблицю не знайдено: перевірте FAQ_SHEET_ID у налаштуваннях сервера."
    return f"Помилка запису в таблицю: {type(e).__name__}"


_lock = threading.RLock()
_service = None
_service_error = ""
_tabs_ready = set()


# ── Google Sheets ─────────────────────────────────────────────────────────
def _credentials_info():
    if KEY_ENV:
        return json.loads(KEY_ENV)
    if KEY_FILE.exists():
        return json.loads(KEY_FILE.read_text(encoding="utf-8"))
    return None


def _get_service():
    """Клієнт Sheets або None. Помилку не піднімаємо: сторінка має
    відкриватись і без таблиці, хай і з попередженням нагорі."""
    global _service, _service_error
    if _service is not None:
        return _service
    if not SHEET_ID:
        _service_error = "FAQ_SHEET_ID не задано"
        return None
    info = _credentials_info()
    if not info:
        _service_error = "немає ключа сервісного акаунта"
        return None
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
        creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
        _service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        return _service
    except Exception as e:
        _service_error = f"{type(e).__name__}: {e}"
        return None


def _col(n):
    """Номер колонки → літера. Заголовки тут на десять колонок, але краще
    порахувати, ніж зашити «J» і зламатись на одинадцятій."""
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _ensure_tab(svc, tab, header):
    """Створюємо вкладку, якщо її немає.

    Урок із FAQ: там назва вкладки стояла жорстко, реальна вкладка
    називалась інакше, і кожен запис падав з «Unable to parse range», а
    ззовні це виглядало просто як «нічого не зберігається».
    """
    if tab in _tabs_ready:
        return
    meta = svc.spreadsheets().get(spreadsheetId=SHEET_ID).execute()
    titles = [sh["properties"]["title"] for sh in meta.get("sheets", [])]
    if tab not in titles:
        svc.spreadsheets().batchUpdate(
            spreadsheetId=SHEET_ID,
            body={"requests": [{"addSheet": {"properties": {"title": tab}}}]}).execute()
        svc.spreadsheets().values().update(
            spreadsheetId=SHEET_ID,
            range=f"{tab}!A1:{_col(len(header))}1",
            valueInputOption="RAW", body={"values": [header]}).execute()
    _tabs_ready.add(tab)


def _read_tab(svc, tab, header):
    _ensure_tab(svc, tab, header)
    resp = svc.spreadsheets().values().get(
        spreadsheetId=SHEET_ID,
        range=f"{tab}!A1:{_col(len(header))}50000").execute()
    return resp.get("values", [])


def _write_tab(svc, tab, header, records):
    """Переписуємо вкладку цілком.

    Записів тут сотні, не десятки тисяч, а цілісний перезапис рятує від
    розсинхрону номера рядка й позиції запису — на цьому вже спіткнувся
    FAQ, де видалення рядка зсувало все, що нижче.
    """
    _ensure_tab(svc, tab, header)
    rows = [header] + [[str(r.get(k, "")) for k in header] for r in records]
    rng = f"{tab}!A1:{_col(len(header))}50000"
    svc.spreadsheets().values().clear(spreadsheetId=SHEET_ID, range=rng, body={}).execute()
    svc.spreadsheets().values().update(
        spreadsheetId=SHEET_ID, range=f"{tab}!A1",
        valueInputOption="RAW", body={"values": rows}).execute()


def _rows_to_records(rows, header):
    if not rows:
        return []
    first = [str(c).strip() for c in rows[0]] if rows[0] else []
    body = rows[1:] if first[:1] == [header[0]] else rows
    out = []
    for r in body:
        r = list(r) + [""] * (len(header) - len(r))
        rec = {k: str(r[i]).strip() for i, k in enumerate(header)}
        if not rec.get("id"):
            continue
        out.append(rec)
    return out


# ── Локальний запасний файл ───────────────────────────────────────────────
def _local_read():
    if not LOCAL_FILE.exists():
        return {"shops": [], "log": []}
    try:
        d = json.loads(LOCAL_FILE.read_text(encoding="utf-8"))
        return {"shops": d.get("shops", []), "log": d.get("log", [])}
    except Exception:
        return {"shops": [], "log": []}


def _local_write(data):
    tmp = LOCAL_FILE.with_name(LOCAL_FILE.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, LOCAL_FILE)


# ── Читання й запис цілого стану ──────────────────────────────────────────
def _load():
    """Усе зі сховища. Повертає (дані, svc) — svc=None означає, що
    працюємо з локальним файлом і запис у таблицю зараз неможливий."""
    global _service_error
    svc = _get_service()
    if not svc:
        return _local_read(), None
    try:
        return {
            "shops": _rows_to_records(_read_tab(svc, SHOPS_TAB, SHOP_HEADER), SHOP_HEADER),
            "log": _rows_to_records(_read_tab(svc, LOG_TAB, LOG_HEADER), LOG_HEADER),
        }, svc
    except Exception as e:
        _service_error = _readable(e)
        return _local_read(), None


def _save(data, svc, what="both"):
    global _service_error
    if not svc:
        _local_write(data)
        return
    try:
        if what in ("both", "shops"):
            _write_tab(svc, SHOPS_TAB, SHOP_HEADER, data["shops"])
        if what in ("both", "log"):
            _write_tab(svc, LOG_TAB, LOG_HEADER, data["log"])
    except Exception as e:
        _service_error = _readable(e)
        raise StorageError(_readable(e)) from e


def _new_id():
    return uuid.uuid4().hex[:12]


def _today():
    return str(date.today())


def _days_since(stamp):
    """Скільки днів минуло. Порожня або крива дата — None: вигадувати
    прострочення на порожньому місці гірше, ніж не показати його."""
    try:
        return (date.today() - datetime.strptime(str(stamp)[:10], "%Y-%m-%d").date()).days
    except Exception:
        return None


# ── Публічне API ──────────────────────────────────────────────────────────
def status():
    svc = _get_service()
    return {
        "storage": "sheet" if svc else "local",
        # Останню помилку показуємо навіть тоді, коли клієнт створився —
        # саме цей випадок у FAQ виглядав як «все гаразд, але нічого не
        # зберігається».
        "detail": _service_error,
        "tabs": [SHOPS_TAB, LOG_TAB],
        "sheet_url": (f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"
                      if (svc and SHEET_ID) else ""),
    }


def get_state(include_archived=False):
    """Магазини з порахованою зведенкою та вся стрічка задач і дзвінків.

    Рахуємо на сервері, а не на сторінці: ті самі «прострочено» потім
    знадобляться в нагадуваннях, і мати дві реалізації однієї арифметики —
    це гарантовано мати дві різні відповіді.
    """
    with _lock:
        data, _ = _load()
        today = _today()

        by_shop = {}
        for r in data["log"]:
            by_shop.setdefault(r.get("shop_id", ""), []).append(r)

        shops = []
        for s in data["shops"]:
            if s.get("archived") == "1" and not include_archived:
                continue
            rows = by_shop.get(s["id"], [])
            tasks = [r for r in rows if r.get("kind") == "task"]
            calls = [r for r in rows if r.get("kind") == "call"]
            open_tasks = sorted((t for t in tasks if t.get("status") != "done"),
                                key=lambda t: (t.get("due") or "9999-99-99"))
            last_call = max((c.get("created_at", "") for c in calls), default="")
            nxt = open_tasks[0] if open_tasks else None
            due = (nxt or {}).get("due", "")
            shops.append(dict(
                s,
                status_label=SHOP_STATUSES.get(s.get("status", ""), s.get("status", "")),
                tasks_open=len(open_tasks),
                calls_total=len(calls),
                last_call=last_call,
                days_since_call=_days_since(last_call),
                next_task=nxt,
                next_due=due,
                # Три стани, які й визначають колір рядка на сторінці.
                overdue=bool(due and due < today),
                due_today=bool(due and due == today),
                # «Загубився» — живий магазин без жодної відкритої задачі.
                # Закриті статуси сюди не потрапляють: там мовчання
                # нормальне, бо питання вже вирішене.
                stale=bool(not open_tasks
                           and s.get("status", "") in ("new", "work", "promised", "ignore")),
            ))

        order = {"overdue": 0, "today": 1, "stale": 2, "rest": 3}

        def key(s):
            bucket = ("overdue" if s["overdue"] else
                      "today" if s["due_today"] else
                      "stale" if s["stale"] else "rest")
            return (order[bucket], s.get("next_due") or "9999-99-99", s.get("name", ""))

        shops.sort(key=key)

        log = sorted(data["log"], key=lambda r: r.get("created_at", ""), reverse=True)
        return {
            "shops": shops,
            "log": log,
            "shop_statuses": SHOP_STATUSES,
            "call_results": CALL_RESULTS,
            "today": today,
            "storage": status(),
        }


def save_shop(shop_id="", name="", site="", person="", phone="",
              shop_status="new", note="", author=""):
    name = (name or "").strip()
    if not name:
        raise ValueError("Назва магазину порожня")
    if shop_status not in SHOP_STATUSES:
        raise ValueError(f"невідомий статус: {shop_status}")
    with _lock:
        data, svc = _load()
        fields = {"name": name, "site": (site or "").strip(),
                  "person": (person or "").strip(), "phone": (phone or "").strip(),
                  "status": shop_status, "note": (note or "").strip()}
        found = next((s for s in data["shops"] if s["id"] == shop_id), None) if shop_id else None
        if found:
            found.update(fields)
            rec = found
        else:
            rec = dict(fields, id=_new_id(), author=(author or "").strip(),
                       created_at=_today(), archived="")
            data["shops"].append(rec)
        _save(data, svc, "shops")
        return rec


def archive_shop(shop_id, archived=True):
    """Магазини не видаляємо, а ховаємо: історія дзвінків по них — єдиний
    доказ, що робота велась, і вона потрібна й через рік."""
    with _lock:
        data, svc = _load()
        rec = next((s for s in data["shops"] if s["id"] == shop_id), None)
        if not rec:
            return None
        rec["archived"] = "1" if archived else ""
        _save(data, svc, "shops")
        return rec


def add_task(shop_id, text, due="", author=""):
    text = (text or "").strip()
    if not text:
        raise ValueError("Текст задачі порожній")
    with _lock:
        data, svc = _load()
        if not any(s["id"] == shop_id for s in data["shops"]):
            raise ValueError("Магазин не знайдено")
        rec = {"id": _new_id(), "shop_id": shop_id, "kind": "task",
               "text": text, "due": (due or "").strip(), "status": "open",
               "result": "", "author": (author or "").strip(),
               "created_at": _today(), "done_at": ""}
        data["log"].append(rec)
        _save(data, svc, "log")
        return rec


def close_task(task_id, done=True):
    with _lock:
        data, svc = _load()
        rec = next((r for r in data["log"]
                    if r["id"] == task_id and r.get("kind") == "task"), None)
        if not rec:
            return None
        rec["status"] = "done" if done else "open"
        rec["done_at"] = _today() if done else ""
        _save(data, svc, "log")
        return rec


def phone_key(value):
    """Останні 9 цифр номера — те, за чим його впізнають.

    Один і той самий телефон пишуть як +380671112233, 0671112233,
    380671112233 і (067) 111-22-33. Країна і нуль спереду — єдине, чим вони
    відрізняються, тому порівнюємо хвіст. Дев'ять цифр, бо саме стільки в
    українському номері без коду країни.
    """
    digits = "".join(c for c in str(value or "") if c.isdigit())
    return digits[-9:] if len(digits) >= 9 else ""


def phone_keys(shop):
    """Усі номери магазину. У полі їх може бути кілька через кому: у
    магазину буває і міський, і мобільний власника."""
    raw = str(shop.get("phone", "") or "")
    out = []
    for part in raw.replace(";", ",").replace("/", ",").split(","):
        k = phone_key(part)
        if k and k not in out:
            out.append(k)
    return out


def find_shop_by_phone(number, data=None):
    """Якому магазину належить номер. Потрібно телефонії: Бінотел знає
    лише номер абонента, і зіставити дзвінок із магазином можна тільки так.
    """
    key = phone_key(number)
    if not key:
        return None
    if data is None:
        data, _ = _load()
    for s in data["shops"]:
        if key in phone_keys(s):
            return s
    return None


def add_call(shop_id, result="other", comment="", author="",
             next_text="", next_due="",
             source="manual", call_id="", internal="", billsec=""):
    """Записати дзвінок і, якщо попросили, одразу поставити наступну задачу.

    Дві дії одним запитом навмисно: «подзвонив і домовився передзвонити
    у вівторок» — це один момент у житті менеджера, і розбивати його на
    два кроки означає, що другий регулярно забуватимуть.
    """
    if result not in CALL_RESULTS:
        raise ValueError(f"невідомий результат: {result}")
    with _lock:
        data, svc = _load()
        if not any(s["id"] == shop_id for s in data["shops"]):
            raise ValueError("Магазин не знайдено")
        call = {"id": _new_id(), "shop_id": shop_id, "kind": "call",
                "text": (comment or "").strip(), "due": "", "status": "done",
                "result": result, "author": (author or "").strip(),
                "created_at": _today(), "done_at": _today(),
                "source": source or "manual", "call_id": str(call_id or ""),
                "internal": str(internal or ""), "billsec": str(billsec or "")}
        data["log"].append(call)
        task = None
        if (next_text or "").strip() or (next_due or "").strip():
            task = {"id": _new_id(), "shop_id": shop_id, "kind": "task",
                    "text": (next_text or "").strip() or "Передзвонити",
                    "due": (next_due or "").strip(), "status": "open",
                    "result": "", "author": (author or "").strip(),
                    "created_at": _today(), "done_at": ""}
            data["log"].append(task)
        _save(data, svc, "log")
        return {"call": call, "task": task}


def summary():
    """Цифри для плиток нагорі й для майбутніх нагадувань."""
    st = get_state()
    today = st["today"]
    week_ago = str(date.today() - timedelta(days=7))
    shops = st["shops"]
    calls_week = [r for r in st["log"]
                  if r.get("kind") == "call" and r.get("created_at", "") >= week_ago]
    return {
        "shops": len(shops),
        "overdue": sum(1 for s in shops if s["overdue"]),
        "today": sum(1 for s in shops if s["due_today"]),
        "stale": sum(1 for s in shops if s["stale"]),
        "calls_week": len(calls_week),
        "agreed": sum(1 for s in shops if s.get("status") == "agreed"),
        "date": today,
    }
