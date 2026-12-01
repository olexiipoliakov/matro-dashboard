"""
Хорошоп -> Битрикс24: новые заказы с сайта становятся лидами.

Запускается по расписанию (GitHub Actions, каждые ~5 минут).
Берёт заказы за последние LOOKBACK_HOURS часов и создаёт лид по каждому,
которого ещё нет в Битриксе. Дубли отсекаются по полю лида ORIGIN_ID
(= номер заказа Хорошопа), поэтому хранить состояние не нужно.

Переменные окружения (секреты GitHub):
  HOROSHOP_DOMAIN     домен сайта на Хорошопе, напр. matroluxe.ua (без https://)
  HOROSHOP_LOGIN      логин API-пользователя Хорошопа
  HOROSHOP_PASSWORD   пароль API-пользователя
  BITRIX_WEBHOOK      ссылка входящего вебхука, напр. https://xxx.bitrix24.eu/rest/122/abc/
Необязательные:
  BITRIX_ASSIGNED_ID  ID ответственного (по умолчанию 122)
  LOOKBACK_HOURS      за сколько часов назад смотреть заказы (по умолчанию 3)
  DRY_RUN             "1" — только показать, что было бы создано, ничего не создавать
"""

import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

DOMAIN = os.environ["HOROSHOP_DOMAIN"].strip().replace("https://", "").replace("http://", "").strip("/")
LOGIN = os.environ["HOROSHOP_LOGIN"]
PASSWORD = os.environ["HOROSHOP_PASSWORD"]
WEBHOOK = os.environ["BITRIX_WEBHOOK"].strip().rstrip("/") + "/"
ASSIGNED_ID = int(os.environ.get("BITRIX_ASSIGNED_ID") or 122)
LOOKBACK_HOURS = float(os.environ.get("LOOKBACK_HOURS") or 3)
DRY_RUN = os.environ.get("DRY_RUN", "").strip() in ("1", "true", "yes")
# заказы моложе N минут пропускаем: их мгновенно передаёт Cloudflare Worker,
# а этот скрипт — страховка для пропущенных (так они не создадут дубль одновременно)
MIN_AGE_MINUTES = float(os.environ.get("MIN_AGE_MINUTES") or 0)

ORIGINATOR = "horoshop"
TZ = ZoneInfo("Europe/Kyiv")
HS = f"https://{DOMAIN}/api/"


# ---------- Хорошоп ----------

def hs_call(func, payload):
    r = requests.post(HS + func + "/", json=payload, timeout=60)
    r.raise_for_status()
    return r.json()


def hs_token():
    data = hs_call("auth", {"login": LOGIN, "password": PASSWORD})
    if data.get("status") != "OK":
        sys.exit(f"Хорошоп: авторизация не прошла: {data}")
    return data["response"]["token"]


def hs_orders(token):
    now = datetime.now(TZ)
    frm = (now - timedelta(hours=LOOKBACK_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    to = now.strftime("%Y-%m-%d %H:%M:%S")
    orders, offset, limit = [], 0, 100
    while True:
        data = hs_call("orders/get", {
            "token": token, "from": frm, "to": to,
            "limit": limit, "offset": offset,
        })
        if data.get("status") == "EMPTY":
            break
        if data.get("status") != "OK":
            sys.exit(f"Хорошоп: ошибка orders/get: {data}")
        batch = data["response"].get("orders") or []
        orders += batch
        if len(batch) < limit:
            break
        offset += limit
    print(f"Хорошоп: заказов с {frm} по {to}: {len(orders)}")
    return orders


# ---------- Битрикс24 ----------

def bx(method, payload):
    r = requests.post(WEBHOOK + method + ".json", json=payload, timeout=60)
    data = r.json()
    if "error" in data:
        raise RuntimeError(f"Битрикс {method}: {data.get('error')} {data.get('error_description')}")
    return data["result"]


def bx_existing_ids(order_ids):
    """Номера заказов, по которым лид уже создан."""
    if not order_ids:
        return set()
    res = bx("crm.lead.list", {
        "filter": {"ORIGINATOR_ID": ORIGINATOR, "ORIGIN_ID": [str(i) for i in order_ids]},
        "select": ["ID", "ORIGIN_ID"],
    })
    return {str(x["ORIGIN_ID"]) for x in res}


def money(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def get_city_address(o):
    """Город и адрес: из основных полей заказа, а если пусто — из блока доставки (Нова Пошта/Укрпошта)."""
    city = (o.get("delivery_city") or "").strip()
    addr = (o.get("delivery_address") or "").replace("@", ", ").strip(", ").strip()
    dest = ((o.get("delivery_data") or {}).get("destination") or {}).get("address") or {}
    if not city:
        city = ((dest.get("geoObject") or {}).get("name") or "").strip()
    if not addr:
        if dest.get("type") == "doors":
            street = (dest.get("street") or {}).get("name") or ""
            addr = ", ".join(x for x in [street, dest.get("buildingNumber"), dest.get("flatNumber")] if x)
        else:
            addr = ((dest.get("warehouse") or {}).get("name") or "").strip()
    if not addr:
        ra = (o.get("additional_data") or {}).get("recipient_address") or {}
        addr = ", ".join(str(x) for x in [ra.get("street_name"), ra.get("building_number"), ra.get("flat")] if x)
    return city, addr


def build_comment(o):
    lines = []
    if o.get("order_without_callback"):
        lines.append("⚠️ КЛИЕНТ ПРОСИЛ НЕ ПЕРЕЗВАНИВАТЬ")
    lines.append("Товары:")
    for p in o.get("products") or []:
        art = f" [{p.get('article')}]" if p.get("article") else ""
        lines.append(f"• {p.get('title')}{art} × {p.get('quantity')} = {p.get('total_price')}")
    lines.append(f"Итого: {o.get('total_sum')} {o.get('currency') or ''}".strip())
    dt = (o.get("delivery_type") or {}).get("title")
    if dt:
        lines.append(f"Доставка: {dt}")
    addr = ", ".join(x for x in get_city_address(o) if x)
    if addr:
        lines.append(f"Адрес: {addr}")
    pt = (o.get("payment_type") or {}).get("title")
    if pt:
        lines.append(f"Оплата: {pt}{' (оплачено)' if str(o.get('payed')) == '1' else ''}")
    if o.get("coupon_code"):
        lines.append(f"Купон: {o['coupon_code']}")
    if o.get("comment"):
        lines.append(f"Комментарий клиента: {o['comment']}")
    lines.append(f"Заказ на сайте №{o.get('order_id')} от {o.get('stat_created')}")
    return "\n".join(lines)


def build_lead(o):
    name = (o.get("delivery_name") or "").strip()
    a = o.get("analytics") or {}
    fields = {
        "TITLE": f"Заказ с сайта №{o['order_id']}" + (f" — {name}" if name else ""),
        "NAME": name,
        "STATUS_ID": "NEW",
        "SOURCE_ID": "UC_8AMYMZ",
        "SOURCE_DESCRIPTION": f"Хорошоп ({DOMAIN})",
        "ASSIGNED_BY_ID": ASSIGNED_ID,
        "OPPORTUNITY": money(o.get("total_sum")),
        "CURRENCY_ID": o.get("currency") or "UAH",
        "COMMENTS": build_comment(o).replace("\n", "<br>"),
        "ORIGINATOR_ID": ORIGINATOR,
        "ORIGIN_ID": str(o["order_id"]),
        "UTM_SOURCE": a.get("utm_source") or "",
        "UTM_MEDIUM": a.get("utm_medium") or "",
        "UTM_CAMPAIGN": a.get("utm_campaign") or "",
        "UTM_TERM": a.get("utm_term") or "",
        "UTM_CONTENT": a.get("utm_content") or "",
    }
    city, addr = get_city_address(o)
    if city:
        fields["ADDRESS_CITY"] = city
    if addr:
        fields["ADDRESS"] = addr
    full = ", ".join(x for x in (city, addr) if x)
    # ваши поля в Битриксе
    fields.update({
        "UF_CRM_1589198083363": f"№{o['order_id']}",                      # Заказ с сайта
        "UF_CRM_ORDER_ID": str(o["order_id"]),                             # Номер замовлення
        "UF_CRM_1610984423953": 472,                                       # Способ коммуникации = Интернет заказ
        "UF_CRM_1738242149144": 556,                                       # Матролюкс/Сімплер = Симплер
        "UF_CRM_1775736260855": (o.get("delivery_type") or {}).get("title") or "",  # Спосіб доставки
        "UF_CRM_1775736272757": full,                                      # Адреси доставки
        "UF_CRM_1775736286137": (o.get("payment_type") or {}).get("title") or "",   # Спосіб оплати
        "UF_CRM_1701771662725": o.get("comment") or "",                    # Коментарий
        "UF_CRM_1790576290": o.get("coupon_code") or "",                   # Промокод
        "UF_CRM_1722244760390": DOMAIN,                                    # Сайт джерело дзвінка
    })
    if full:
        fields["UF_CRM_1607613038020"] = full                              # Адрес (поле-карта)
    if o.get("delivery_phone"):
        fields["PHONE"] = [{"VALUE": o["delivery_phone"], "VALUE_TYPE": "WORK"}]
    if o.get("delivery_email"):
        fields["EMAIL"] = [{"VALUE": o["delivery_email"], "VALUE_TYPE": "WORK"}]
    return fields


def build_rows(o):
    rows = []
    for p in o.get("products") or []:
        if p.get("type") == "set_item":  # позиции внутри комплекта — цена уже в основном товаре
            continue
        title = p.get("title") or "Товар"
        if p.get("article"):
            title += f" [{p['article']}]"
        rows.append({
            "PRODUCT_NAME": title,
            "PRICE": money(p.get("price")),
            "QUANTITY": money(p.get("quantity")) or 1,
        })
    return rows


# ---------- main ----------

def main():
    token = hs_token()
    orders = hs_orders(token)
    if not orders:
        return
    done = bx_existing_ids([o["order_id"] for o in orders])
    new = [o for o in orders if str(o["order_id"]) not in done]
    if MIN_AGE_MINUTES:
        edge = datetime.now(TZ) - timedelta(minutes=MIN_AGE_MINUTES)
        def old_enough(o):
            try:
                return datetime.strptime(str(o.get("stat_created")), "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ) <= edge
            except ValueError:
                return True
        young = [o for o in new if not old_enough(o)]
        new = [o for o in new if old_enough(o)]
        if young:
            print(f"Пропущено свежих (моложе {MIN_AGE_MINUTES:g} мин, их передаёт Worker): {len(young)}")
    print(f"Уже в Битриксе: {len(done)}, новых: {len(new)}")

    errors = 0
    for o in sorted(new, key=lambda x: str(x.get("stat_created"))):
        fields = build_lead(o)
        rows = build_rows(o)
        if DRY_RUN:
            print(f"[DRY RUN] создал бы лид: {fields['TITLE']} | {fields.get('PHONE')} | {fields['OPPORTUNITY']}")
            continue
        try:
            lead_id = bx("crm.lead.add", {"fields": fields, "params": {"REGISTER_SONET_EVENT": "Y"}})
            if rows:
                bx("crm.lead.productrows.set", {"id": lead_id, "rows": rows})
            print(f"Создан лид {lead_id} по заказу №{o['order_id']}")
        except Exception as e:
            errors += 1
            print(f"ОШИБКА по заказу №{o.get('order_id')}: {e}")
    if errors:
        sys.exit(1)  # чтобы GitHub прислал письмо о сбое


if __name__ == "__main__":
    main()
