#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Вивантаження замовлень із кабінетів продавця Rozetka у rozetka_data.json.

Чотири кабінети, один файл. Сторінка rozetka.html показує і кожен окремо,
і всі разом.

ЧОМУ ТУТ СТІЛЬКИ ЗАХИСТУ ВІД НЕВІДОМОГО. Офіційна документація Розетки
(api-seller.rozetka.com.ua/apidoc/) віддається порожньою оболонкою, яку
домальовує JavaScript, тому точних назв полів, кодів статусів і параметра
фільтра по датах зі сторінки не дістати. Вигадувати назви полів — найгірше,
що можна зробити: збір мовчки поверне нулі, а дашборд їх покаже як правду.
Тому замість здогадок:
  * кожне поле шукається серед кількох імовірних імен (CAND);
  * фільтр по даті перебирається варіантами, і береться той, який API
    прийняв (perga: сервер може просто проігнорувати невідомий параметр,
    тому результат звіряється з кількістю рядків);
  * усе, чого не впізнали, лишається в полі raw_status / unknown, і
    сторінка показує це окремим рядком, а не ховає;
  * є режим --probe, який нічого не пише, а друкує структуру відповіді.

ПЕРШИЙ ЗАПУСК робіть саме з --probe і надішліть вивід — після цього
таблицю CAND і STATUS_GROUP можна замінити на точні значення, і здогадки
зникнуть зовсім.

ДОСТУПИ. Для кожного кабінету — свій токен (Налаштування → Безпека API →
«Генерувати API-токен») або пара логін/пароль кабінету:

    ROZETKA_TOKEN_1 / ROZETKA_USER_1 + ROZETKA_PASS_1 / ROZETKA_NAME_1
    ROZETKA_TOKEN_2 ...  і так до 4

Назва кабінету (ROZETKA_NAME_N) — те, що буде підписано на вкладці.
Кабінет без токена й без пари логін-пароль просто пропускається.

ЗАПУСК:
    python3 fetch_rozetka.py            # звичайний збір
    python3 fetch_rozetka.py --probe    # розвідка, нічого не пише
"""

import base64
import json
import os
import sys
import time
import datetime as dt
from pathlib import Path

import requests

BASE = "https://api-seller.rozetka.com.ua"
OUT = Path(__file__).parent / "rozetka_data.json"
ARCHIVE = Path(__file__).parent / "rozetka_history.json"

# Скільки днів тягнемо у «живий» зріз. Уся історія живе в архіві
# (rozetka_history.json), який збирає окремий воркфлоу: так само, як у
# Бітрикса. Браузер завантажує живий файл при кожному відкритті сторінки,
# тому він має лишатись маленьким.
# Порожній рядок, а не відсутня змінна — саме так GitHub Actions підставляє
# незаданий секрет, і int("") падає з ValueError. Тому перевіряємо вміст.
DAYS_BACK = int((os.environ.get("ROZETKA_DAYS") or "").strip() or 400)
PAGE_LIMIT = 60          # сторінок максимум на кабінет, щоб не крутитись вічно
TIMEOUT = 45
PAUSE = 0.35             # пауза між запитами: ліміти Розетки не опубліковані


def env(*names, default=""):
    """Перше непорожнє значення. GitHub Actions підставляє неіснуючий секрет
    як порожній рядок, а не як відсутню змінну, тому os.environ.get із
    default тут не працює — це вже ламало збір Meta."""
    for n in names:
        v = (os.environ.get(n) or "").strip()
        if v:
            return v
    return default


# ── пошук полів у відповіді ──────────────────────────────────────────────
# Ключ — наша назва, значення — імена, під якими це може прийти від Розетки.
# Порядок має значення: перше знайдене виграє.
CAND = {
    "id":       ("id", "order_id", "number", "orderNumber"),
    "date":     ("created", "created_at", "date_created", "order_date",
                 "date", "datetime"),
    "status":   ("status_name", "statusName", "status_title"),
    "status_id": ("status", "status_id", "statusId"),
    "amount":   ("amount_with_discount", "cost", "total", "amount",
                 "full_amount", "sum", "total_amount"),
    "reason":   ("cancellation_reason", "reason", "cancel_reason",
                 "reason_name", "status_comment"),
    "shipped":  ("delivery_date", "shipped_at", "date_shipped",
                 "sent_at", "ttn_created"),
    "items":    ("purchases", "items", "products", "goods"),
}
ITEM_CAND = {
    "name":  ("item_name", "name", "title", "goods_name"),
    "qty":   ("quantity", "qty", "count", "amount"),
    "price": ("price", "cost", "item_price", "sum"),
}


# Поля, вміст яких не друкуємо ніколи: вивід розвідки йде в переписку, і
# телефонів із адресами покупців там бути не повинно. Нам потрібні НАЗВИ
# полів і службові значення, а не чиїсь персональні дані.
# Голого "name" тут немає навмисно: під ним у замовленні лежить НАЗВА
# ТОВАРУ, а її якраз і треба побачити. Імена покупців Розетка кладе в
# поля з client/buyer/recipient/fio — їх і ховаємо.
SECRET_HINTS = ("phone", "mail", "address", "recipient", "client",
                "buyer", "customer", "ttn", "comment", "fio",
                "surname", "patronymic", "first_name", "last_name",
                "full_name", "user_name")


def mask(obj, depth=0):
    """Та сама структура, але без персональних даних."""
    if depth > 6:
        return "…"
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if any(h in str(k).lower() for h in SECRET_HINTS) and not isinstance(v, (dict, list)):
                out[k] = "‹приховано›" if v not in (None, "", 0) else v
            else:
                out[k] = mask(v, depth + 1)
        return out
    if isinstance(obj, list):
        return [mask(x, depth + 1) for x in obj[:2]] + (
            ["…ще %d" % (len(obj) - 2)] if len(obj) > 2 else [])
    if isinstance(obj, str) and len(obj) > 160:
        return obj[:160] + "…"
    return obj


def pick(d, keys, default=None):
    """Перше поле з keys, яке є в словнику й не порожнє."""
    if not isinstance(d, dict):
        return default
    for k in keys:
        if k in d and d[k] not in (None, "", []):
            return d[k]
    return default


def as_float(v):
    try:
        return float(str(v).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return 0.0


def as_date(v):
    """Повертає YYYY-MM-DD або порожній рядок. Розетка може віддати і
    '2026-12-01 14:33:05', і ISO з часовим поясом, і timestamp."""
    if v in (None, ""):
        return ""
    s = str(v)
    if s.isdigit() and len(s) >= 10:
        try:
            return dt.datetime.utcfromtimestamp(int(s[:10])).strftime("%Y-%m-%d")
        except (ValueError, OSError):
            return ""
    s = s.replace("T", " ")
    return s[:10] if len(s) >= 10 and s[4] == "-" else ""


# ── групи статусів ───────────────────────────────────────────────────────
# Три групи, як у кабінеті: виконано / в обробці / скасовано.
#
# Кодів статусів у відкритій довідці немає, тому зіставляємо за назвою —
# вона приходить у відповіді. Усе, чого немає в списках, рахуємо «в обробці»
# і ОКРЕМО складаємо в statuses_seen, щоб на сторінці було видно: ось такий
# статус ми не впізнали. Краще показати невпізнане, ніж тихо порахувати його
# не туди.
DONE_WORDS = ("виконан", "выполнен", "completed", "отриман", "получен",
              "доставлено", "успіш", "успеш")
CANCEL_WORDS = ("скасован", "отменен", "відмінен", "canceled", "cancelled",
                "відмова", "отказ", "повернен", "возврат", "returned")


def status_group(name, sid=None):
    s = str(name or "").strip().lower()
    for w in CANCEL_WORDS:
        if w in s:
            return "cancel"
    for w in DONE_WORDS:
        if w in s:
            return "done"
    return "work"


# ── мережа ───────────────────────────────────────────────────────────────
def call(method, path, token=None, body=None, label=""):
    url = BASE + path
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        r = requests.request(method, url, headers=headers, json=body, timeout=TIMEOUT)
    except requests.RequestException as e:
        return 0, {"_error": str(e)}
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {"_raw": r.text[:600]}


def login(user, password):
    """Токен за логіном і паролем. Довідка Розетки каже передавати пароль у
    Base64; шлях — той, на який указує якір #api-Authorization-PostSites."""
    enc = base64.b64encode(password.encode()).decode()
    code, body = call("POST", "/sites", body={"username": user, "password": enc})
    tok = ""
    if isinstance(body, dict):
        tok = (body.get("content") or {}).get("access_token") or body.get("access_token") or ""
    return tok, code, body


def unwrap(body):
    """Повертає список замовлень із відповіді, якої б форми вона не була."""
    if isinstance(body, list):
        return body
    if not isinstance(body, dict):
        return []
    c = body.get("content")
    if isinstance(c, list):
        return c
    if isinstance(c, dict):
        for k in ("orders", "items", "data", "list"):
            if isinstance(c.get(k), list):
                return c[k]
    for k in ("orders", "items", "data", "list", "results"):
        if isinstance(body.get(k), list):
            return body[k]
    return []


# Варіанти фільтра по даті. Беремо той, який реально звузив вибірку.
DATE_PARAMS = (
    "date_from={a}&date_to={b}",
    "created_from={a}&created_to={b}",
    "filter[created_from]={a}&filter[created_to]={b}",
    "period={a}:{b}",
)


def detect_date_param(token, a, b, base_n):
    """Шукає робочий фільтр по датах. Якщо жоден не звужує вибірку —
    повертає None, і тоді фільтруємо вже в себе, після завантаження."""
    for tpl in DATE_PARAMS:
        q = tpl.format(a=a, b=b)
        code, body = call("GET", "/orders/search?page=1&" + q, token)
        if code != 200:
            continue
        n = len(unwrap(body))
        if n and n != base_n:
            return tpl
        time.sleep(PAUSE)
    return None


def fetch_cabinet(key, name, token, since, until, probe=False):
    out = {"key": key, "name": name, "ok": False, "error": "", "orders": []}

    code, body = call("GET", "/orders/search?page=1", token)
    if code != 200:
        out["error"] = "HTTP %s на /orders/search: %s" % (
            code, json.dumps(body, ensure_ascii=False)[:200])
        return out, None
    first = unwrap(body)

    if probe:
        print("\n" + "=" * 70)
        print("КАБІНЕТ %s (%s) — сира відповідь /orders/search?page=1" % (key, name))
        print("=" * 70)
        print("ключі верхнього рівня:", list(body.keys()) if isinstance(body, dict) else type(body))
        if isinstance(body, dict) and isinstance(body.get("content"), dict):
            print("ключі content:", list(body["content"].keys()))
        print("замовлень на сторінці:", len(first))
        # Метадані пагінації — найцінніше: саме з них стане зрозуміло, як
        # Розетка хоче гортати. Параметр page вона ігнорує, і перший живий
        # прогін зібрав 1200 рядків із двадцяти унікальних замовлень.
        if isinstance(body, dict):
            for k, v in body.items():
                if k != "content" and not isinstance(v, (list, dict)):
                    print("   %s = %r" % (k, v))
            c = body.get("content")
            if isinstance(c, dict):
                for k, v in c.items():
                    if not isinstance(v, (list, dict)):
                        print("   content.%s = %r" % (k, v))
                    elif isinstance(v, dict):
                        print("   content.%s = %s" % (k, json.dumps(v, ensure_ascii=False)[:200]))
        if first:
            print("ПОЛЯ ЗАМОВЛЕННЯ:", sorted(first[0].keys()))
            print("зразок (без персональних даних):")
            print(json.dumps(mask(first[0]), ensure_ascii=False, indent=2)[:2500])
            # Склад замовлення, причина скасування й назва статусу в
            # /orders/search не приходять — у першому прогоні всі три були
            # порожні, а статус прийшов лише числом. Дивимось деталь.
            oid = pick(first[0], CAND["id"], "")
            for path in ("/orders/%s" % oid,
                         "/orders/%s?expand=purchases,status_available" % oid,
                         "/orders/%s?expand=items,delivery,status" % oid):
                c2, b2 = call("GET", path, token)
                print("\n--- GET %s → HTTP %s" % (path, c2))
                print(json.dumps(mask(b2), ensure_ascii=False, indent=2)[:3000])
                time.sleep(PAUSE)
            # Чи є окремий довідник статусів: без нього коди 1/2/4/26 нічого
            # не означають і всі замовлення лягають в «в обробці».
            for path in ("/orders/statuses", "/statuses", "/orders/status-list"):
                c3, b3 = call("GET", path, token)
                print("\n--- GET %s → HTTP %s" % (path, c3))
                if c3 == 200:
                    print(json.dumps(mask(b3), ensure_ascii=False, indent=2)[:1500])
        return out, first

    tpl = detect_date_param(token, since, until, len(first))

    # ПАГІНАЦІЯ. Перший живий прогін показав, що параметр page Розетка
    # просто ігнорує: на кожній сторінці приходили ТІ САМІ 20 замовлень, і
    # цикл до PAGE_LIMIT зібрав 1200 рядків із двадцяти унікальних — тобто
    # цифри на сторінці були б завищені в шістдесят разів.
    #
    # Тому тепер: ідентифікатори обовʼязково звіряються, і щойно сторінка
    # не принесла жодного НОВОГО замовлення — зупиняємось. Спершу шукаємо
    # написання параметра, яке справді гортає; якщо жодне не гортає, чесно
    # беремо одну сторінку й пишемо про це в дані, щоб сторінка показала
    # попередження, а не видавала частину за ціле.
    first_ids = {str(pick(o, CAND["id"], "")) for o in first}
    page_tpl, seen, seen_ids = None, list(first), set(first_ids)

    def ask(extra):
        q = extra + ("&" + tpl.format(a=since, b=until) if tpl else "")
        c, b = call("GET", "/orders/search?" + q, token)
        return (unwrap(b) if c == 200 else []), c

    for cand in ("page=2", "page[number]=2", "offset=%d" % len(first),
                 "page=2&per_page=%d" % max(len(first), 20)):
        rows, c = ask(cand)
        new = {str(pick(o, CAND["id"], "")) for o in rows} - seen_ids
        if rows and new:
            page_tpl = cand.replace("2", "{p}", 1) if "page" in cand else "offset={o}"
            seen.extend(rows); seen_ids |= new
            break
        time.sleep(PAUSE)

    if page_tpl:
        page = 3
        while page <= PAGE_LIMIT:
            extra = (page_tpl.format(p=page) if "{p}" in page_tpl
                     else page_tpl.format(o=len(seen)))
            rows, c = ask(extra)
            if c != 200:
                out["error"] = "HTTP %s на сторінці %d" % (c, page)
                break
            new = [o for o in rows
                   if str(pick(o, CAND["id"], "")) not in seen_ids]
            if not new:
                break               # сторінка нічого нового не принесла
            seen.extend(new)
            seen_ids |= {str(pick(o, CAND["id"], "")) for o in new}
            page += 1
            time.sleep(PAUSE)
        out["paging"] = "гортає: %s, сторінок %d" % (page_tpl, page - 1)
    else:
        out["paging"] = ""          # порожньо = гортання не працює

    # Остання сітка безпеки: навіть якщо вище щось пропустили, у даних не
    # буде двох рядків з одним ідентифікатором.
    uniq, got = [], set()
    for o in seen:
        oid = str(pick(o, CAND["id"], ""))
        if oid and oid in got:
            continue
        got.add(oid); uniq.append(o)
    seen = uniq

    for o in seen:
        d = as_date(pick(o, CAND["date"]))
        if not d or d < since or d > until:
            continue               # фільтр у себе: сервер міг проігнорувати параметр
        st = pick(o, CAND["status"]) or ""
        items = []
        for it in (pick(o, CAND["items"]) or []):
            if not isinstance(it, dict):
                continue
            items.append({
                "name": str(pick(it, ITEM_CAND["name"], ""))[:160],
                "qty": int(as_float(pick(it, ITEM_CAND["qty"], 1)) or 1),
                "price": as_float(pick(it, ITEM_CAND["price"], 0)),
            })
        shipped = as_date(pick(o, CAND["shipped"]))
        lead = None
        if shipped and d and shipped >= d:
            lead = (dt.date.fromisoformat(shipped) - dt.date.fromisoformat(d)).days
        out["orders"].append({
            "id": str(pick(o, CAND["id"], "")),
            "date": d,
            "status": str(st),
            "status_id": str(pick(o, CAND["status_id"], "")),
            "group": status_group(st, pick(o, CAND["status_id"])),
            "amount": as_float(pick(o, CAND["amount"], 0)),
            "reason": str(pick(o, CAND["reason"], "") or ""),
            "shipped": shipped,
            "lead_days": lead,
            "items": items,
        })
    out["ok"] = not out["error"] or bool(out["orders"])
    out["date_param"] = tpl or "(фільтр по даті не підтримано — відсіяли в себе)"
    # Прапорець для сторінки: якщо гортання не працює, ми бачимо лише першу
    # сторінку, і показувати це як повну картину не можна.
    out["partial"] = not out.get("paging")
    if out["partial"]:
        out["error"] = (out["error"] + " · " if out["error"] else "") + \
            ("гортання не працює — у даних лише перша сторінка (%d %s)"
             % (len(out["orders"]), "замовлення" if len(out["orders"]) == 1 else "замовлень"))
    return out, seen


def main():
    probe = "--probe" in sys.argv
    until = dt.date.today()
    since = until - dt.timedelta(days=DAYS_BACK)
    result = {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source": "Rozetka Seller API",
        "period_from": since.isoformat(),
        "period_to": until.isoformat(),
        "currency": "грн",
        "cabinets": [],
        "statuses_seen": {},
    }

    any_cabinet = False
    for i in (1, 2, 3, 4):
        name = env("ROZETKA_NAME_%d" % i, default="Кабінет %d" % i)
        token = env("ROZETKA_TOKEN_%d" % i)
        if not token:
            user = env("ROZETKA_USER_%d" % i)
            pwd = os.environ.get("ROZETKA_PASS_%d" % i) or ""
            if not user or not pwd:
                continue
            token, code, body = login(user, pwd)
            if not token:
                print("✗ %s: вхід не вдався (HTTP %s) %s"
                      % (name, code, json.dumps(body, ensure_ascii=False)[:200]))
                result["cabinets"].append({"key": "c%d" % i, "name": name, "ok": False,
                                           "error": "вхід не вдався", "orders": []})
                continue
        any_cabinet = True
        print("→ %s" % name)
        cab, raw = fetch_cabinet("c%d" % i, name, token,
                                 since.isoformat(), until.isoformat(), probe)
        if probe:
            continue
        for o in cab["orders"]:
            if o["status"]:
                result["statuses_seen"].setdefault(o["status"], o["group"])
        print("   замовлень %d · помилка: %s" % (len(cab["orders"]), cab["error"] or "немає"))
        result["cabinets"].append(cab)

    if probe:
        print("\nРозвідка завершена, файл не змінювався.")
        return
    if not any_cabinet:
        print("✗ Жодного кабінету не налаштовано: немає ні ROZETKA_TOKEN_N, "
              "ні пари ROZETKA_USER_N / ROZETKA_PASS_N.")
        sys.exit(1)

    # Запис через тимчасовий файл: сторінка не має шансу прочитати
    # напівзаписаний JSON.
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, OUT)
    tot = sum(len(c["orders"]) for c in result["cabinets"])
    print("✓ %s: кабінетів %d, замовлень %d"
          % (OUT.name, len(result["cabinets"]), tot))


if __name__ == "__main__":
    main()
