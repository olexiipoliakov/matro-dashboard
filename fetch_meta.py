#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Выгрузка из Meta Ads API в data.json для дашборда.

Особенность: у КАЖДОЙ кампании считается ЕЁ СОБСТВЕННЫЙ результат —
тот, на который кампания оптимизирована (optimization_goal). Так цифра
"обращений" совпадает с колонкой "Результат" в Ads Manager:
  - кампании на переписки  -> начатые переписки в директе
  - кампании на покупки    -> покупки на сайте (пиксель)
  - кампании на лиды        -> лиды / лид-формы
  - кампании на трафик      -> клики по ссылке

Поток:  fetch_meta.py --> data.json --> index.html

Установка:  pip install requests
Запуск:     python fetch_meta.py

Доступы (переменные окружения или впишите ниже):
    META_ACCESS_TOKEN — токен с правом ads_read
    META_ACCOUNT_ID   — act_XXXXXXXXXX из Ads Manager
"""

import os, sys, json, time, datetime as dt
from pathlib import Path
import requests

def env(name, default=""):
    """Значення змінної оточення, де порожній рядок означає «не задано».

    Чому не os.environ.get(name, default). GitHub Actions підставляє
    неіснуючий секрет як ПОРОЖНІЙ рядок, а не як відсутню змінну, тому
    os.environ.get("META_ACCOUNT_ID_2", "act_…") повертав "" замість
    запасного значення. Далі build(account_id="") не перезаписував
    глобальний ACCOUNT_ID — і збір Matro тихо збирав кабінет Plume,
    записуючи його в data2.json. На вкладці «Matro» показувались цифри
    Plume, і зовні це виглядало просто як «неправильні дані».
    """
    return (os.environ.get(name) or "").strip() or default


ACCESS_TOKEN  = env("META_ACCESS_TOKEN", "PASTE_YOUR_TOKEN_HERE")
# Окремий токен для акаунта Matro — може відрізнятись від Plume (інший Business
# Manager / інша авторизація). Якщо не задано — падає назад на META_ACCESS_TOKEN.
ACCESS_TOKEN_2 = env("META_ACCESS_TOKEN_MATRO")
ACCOUNT_ID    = env("META_ACCOUNT_ID",   "act_XXXXXXXXXX")
ACCOUNT_ID_2  = env("META_ACCOUNT_ID_2", "act_248358219946238")  # Matro
# Третій кабінет — ще один усередині Plume. Окрема вкладка, окремий файл:
# зводити два кабінети в одну цифру не можна, бо тоді не видно, який із них
# скільки з'їв, а однакові назви кампаній у двох кабінетах злиплися б в одну.
ACCOUNT_ID_3   = env("META_ACCOUNT_ID_3", "act_2264640017711817")  # Plume 2
ACCESS_TOKEN_3 = env("META_ACCESS_TOKEN_3")   # якщо порожньо — беремо основний
ACCOUNT_NAME_3 = env("META_ACCOUNT_NAME_3", "Plume 2")
API_VERSION   = "v21.0"
DATE_PRESET   = "last_90d"    # тянем широкий период; фильтр по датам — в дашборде
# Валюта за замовчуванням — якщо кабінет раптом не відповів. Справжню
# валюту питаємо в самого кабінета (fetch_account_currency): Plume
# виставляється в гривні, Matro — в доларах, а сторінка до цього підписувала
# «грн» під обома, і долари читались як гривні.
CURRENCY      = "грн"
CURRENCY_SIGNS = {"UAH": "грн", "USD": "$", "EUR": "€", "PLN": "zł", "GBP": "£"}

# ── Маппинг: цель оптимизации кампании -> какой action_type считать "результатом".
# Meta отдаёт optimization_goal у группы объявлений; для надёжности мы
# определяем результат и по нему, и по фактическим действиям.
# Ключ — optimization_goal (как шлёт Meta), значение — список action_type,
# любой из которых считается результатом этой кампании.
GOAL_TO_ACTION = {
    "CONVERSATIONS":           ["onsite_conversion.messaging_conversation_started_7d"],
    "LEAD_GENERATION":         ["lead", "onsite_conversion.lead_grouped"],
    "QUALITY_LEAD":            ["lead", "onsite_conversion.lead_grouped",
                                "offsite_conversion.fb_pixel_lead"],
    "OFFSITE_CONVERSIONS":     ["offsite_conversion.fb_pixel_purchase",
                                "offsite_conversion.fb_pixel_lead",
                                "purchase"],
    "PURCHASE":                ["offsite_conversion.fb_pixel_purchase", "purchase"],
    "LINK_CLICKS":             ["link_click"],
    "LANDING_PAGE_VIEWS":      ["landing_page_view"],
    "REACH":                   ["link_click"],
    "IMPRESSIONS":             ["link_click"],
    "THRUPLAY":                ["video_view"],
}
# Если цель кампании не нашлась в маппинге — пробуем этот универсальный
# приоритет (берём первый тип, который реально присутствует в действиях).
FALLBACK_PRIORITY = [
    "onsite_conversion.messaging_conversation_started_7d",
    "offsite_conversion.fb_pixel_purchase",
    "offsite_conversion.fb_pixel_lead",
    "lead",
    "onsite_conversion.lead_grouped",
    "purchase",
    "link_click",
]

# Человеческие подписи результата для дашборда
GOAL_LABEL = {
    "CONVERSATIONS":       "Переписки",
    "LEAD_GENERATION":     "Лиды",
    "QUALITY_LEAD":        "Лиды",
    "OFFSITE_CONVERSIONS": "Покупки",
    "PURCHASE":            "Покупки",
    "LINK_CLICKS":         "Клики",
    "LANDING_PAGE_VIEWS":  "Просмотры",
    "REACH":               "Клики",
    "IMPRESSIONS":         "Клики",
    "THRUPLAY":            "Просмотры видео",
}
ACTION_LABEL = {
    "onsite_conversion.messaging_conversation_started_7d": "Переписки",
    "offsite_conversion.fb_pixel_purchase": "Покупки",
    "purchase": "Покупки",
    "offsite_conversion.fb_pixel_lead": "Лиды",
    "lead": "Лиды",
    "onsite_conversion.lead_grouped": "Лиды",
    "link_click": "Клики",
    "landing_page_view": "Просмотры",
    "video_view": "Просмотры видео",
}

OUT = Path(__file__).parent / "data.json"
BASE = f"https://graph.facebook.com/{API_VERSION}"

# Швидкий режим: тільки цифри кампаній по днях, без оголошень і картинок.
# Повний прогон займав понад годину, і левова частка — саме банери: тисяча
# оголошень, превʼю пачками й завантаження кожної нової картинки окремим
# запитом. Цифри кампаній — два запити на кабінет.
FAST = "--fast" in sys.argv


def _get(url, params, tries=4):
    last = ""
    for i in range(tries):
        r = requests.get(url, params=params, timeout=60)
        if r.status_code == 200:
            return r.json()
        last = r.text
        text_low = r.text.lower()
        # "rate" ловить типові rate-limit тексти; "limit" — окремо, бо
        # повідомлення Meta про ліміт додатку ("Application request limit
        # reached") слова "rate" не містить взагалі, і без цього retry
        # просто не спрацьовував.
        # Крім лімітів ловимо ще code 2 / subcode 1504044 — «Service
        # temporarily unavailable» на важкому запиті insights. Meta віддає
        # його зі статусом 400 і прапорцем is_transient:false, хоча в її ж
        # документації код 2 — саме тимчасова внутрішня помилка. Старий
        # список умов його не покривав: статус не 429/500/503, слів «rate»
        # чи «limit» у тексті немає — тож повтору не було жодного, і збір
        # кабінету Matro падав з першої спроби півтора місяця поспіль.
        heavy = ('"code":2' in r.text or "error_subcode\":1504044" in r.text
                 or "temporarily unavailable" in text_low)
        if r.status_code in (429, 500, 503) or "rate" in text_low or "limit" in text_low or heavy:
            # Було 20/40/60/80 — на ліміт додатку після великого кабінета
            # цього мало. Тепер 30/90/180/300: сумарно десять хвилин, і це
            # дешевше, ніж порожня вкладка до наступної доби.
            wait = [30, 90, 180, 300][i] if i < 4 else 300
            print(f"     ⏳ Meta API ліміт/тимчасова помилка, чекаю {wait}с і пробую ще раз ({i+1}/{tries})…")
            time.sleep(wait); continue
        raise RuntimeError(f"Meta API {r.status_code}: {r.text[:300]}")
    # Текст останньої відповіді ОБОВ'ЯЗКОВО лишаємо у винятку. Раніше тут
    # був голий «rate limit, попыток не осталось», і код вище, який уміє
    # перепитати період вікнами, не впізнавав у цьому ту саму важку
    # помилку — тобто запасний шлях не вмикався жодного разу.
    raise RuntimeError(f"Meta API: вичерпано {tries} спроби. Остання відповідь: {last[:300]}")


def paged(url, params):
    out = []
    while True:
        d = _get(url, params)
        out += d.get("data", [])
        nxt = d.get("paging", {}).get("next")
        if not nxt:
            break
        url, params = nxt, {}
    return out


def fetch_account_currency():
    """Валюта кабінету: ("грн"|"$"|…, ISO-код). Запит дешевий — одне поле.

    Якщо кабінет не відповів, повертаємо гривню: краще підписати старим
    значенням, ніж зірвати весь збір через один необов'язковий запит.
    """
    try:
        d = _get(f"{BASE}/{ACCOUNT_ID}",
                 {"fields": "currency", "access_token": ACCESS_TOKEN})
        code = str(d.get("currency") or "").upper()
    except Exception as e:
        print(f"  ⚠ не вдалося прочитати валюту кабінету ({e}) — лишаю {CURRENCY}")
        return CURRENCY, ""
    if not code:
        return CURRENCY, ""
    return CURRENCY_SIGNS.get(code, code), code


def token_info():
    """Що Meta знає про наш токен: тип і коли він помре.

    Навіщо. Токен типу User живе 60 днів і вмирає мовчки: збір просто
    перестає оновлювати файл, а на сторінці лишається стара дата, яку легко
    не помітити — саме так кабінет Matro простояв пʼять тижнів. Кладемо
    строк життя прямо в дані, щоб сторінка попередила ЗАЗДАЛЕГІДЬ.

    Нічого не ламаємо, якщо не вийшло: це довідка, а не частина звіту.
    У токена системного користувача expires_at = 0 — це «не спливає
    ніколи», і саме так ми його й показуємо.
    """
    try:
        r = requests.get(f"{BASE}/debug_token",
                         params={"input_token": ACCESS_TOKEN,
                                 "access_token": ACCESS_TOKEN}, timeout=30)
        if r.status_code != 200:
            return {}
        d = (r.json() or {}).get("data") or {}
        exp = int(d.get("expires_at") or 0)
        return {
            "token_type": d.get("type") or "",
            # 0 у Meta означає «безстроковий», а не «вже протух»
            "token_expires_at": (dt.datetime.fromtimestamp(exp).strftime("%Y-%m-%d")
                                 if exp else "never"),
        }
    except Exception as e:
        print(f"     ⚠ не вдалося перевірити строк дії токена: {e}")
        return {}


def fetch_campaign_goals():
    """
    Возвращает {campaign_id: {"name":..., "goal":..., "actions":[...]}}.
    Цель берём с уровня adset (optimization_goal), агрегируем на кампанию:
    берём наиболее частую цель среди групп объявлений кампании.
    """
    # кампании: id + название
    camps = paged(f"{BASE}/{ACCOUNT_ID}/campaigns",
                  {"access_token": ACCESS_TOKEN, "fields": "id,name,effective_status,daily_budget,lifetime_budget", "limit": 300})
    cmap = {c["id"]: {"name": c.get("name", "—"), "goals": {}, "status": c.get("effective_status", "UNKNOWN"), "daily_budget": c.get("daily_budget"), "lifetime_budget": c.get("lifetime_budget")} for c in camps}

    # группы объявлений: optimization_goal + campaign_id
    adsets = paged(f"{BASE}/{ACCOUNT_ID}/adsets",
                   {"access_token": ACCESS_TOKEN,
                    "fields": "campaign_id,optimization_goal", "limit": 500})
    for a in adsets:
        cid = a.get("campaign_id")
        g = a.get("optimization_goal", "")
        if cid in cmap and g:
            cmap[cid]["goals"][g] = cmap[cid]["goals"].get(g, 0) + 1

    # выбираем доминирующую цель кампании
    result = {}
    for cid, info in cmap.items():
        goal = max(info["goals"], key=info["goals"].get) if info["goals"] else ""
        # бюджет: daily_budget в приоритете, иначе lifetime_budget
        db = info.get("daily_budget")
        lb = info.get("lifetime_budget")
        budget = int(db)//100 if db else (int(lb)//100 if lb else 0)
        budget_type = "день" if db else ("всего" if lb else "")
        result[cid] = {
            "name": info["name"],
            "goal": goal,
            "actions": GOAL_TO_ACTION.get(goal, []),
            "status": info.get("status", "UNKNOWN"),
            "daily_budget": budget,
            "budget_type": budget_type,
        }
    return result


def count_result(row, wanted, seen):
    """Считает результат строки по нужным типам действий (wanted).

    ВАЖНО: Meta часто отдаёт ОДНО и то же событие под НЕСКОЛЬКИМИ action_type
    одновременно — например для одной покупки через пиксель в actions лежат
    и "purchase", и "offsite_conversion.fb_pixel_purchase" разом (это две
    классификации одного и того же события, а не два разных заказа). Раньше
    здесь суммировались ВСЕ типы из wanted — из-за этого у кампаний, где в
    GOAL_TO_ACTION указано 2+ типа (PURCHASE, OFFSITE_CONVERSIONS,
    LEAD_GENERATION, QUALITY_LEAD), "Результатов" на дашборде выходило ровно
    в 2 (и больше) раза больше, чем показывает сам Ads Manager — притом что
    расход (spend) совпадал день-в-день. Берём ПЕРВЫЙ найденный тип из wanted
    (в порядке приоритета) — так же, как уже делает pick_fallback ниже.
    """
    by_type = {}
    for a in row.get("actions", []) or []:
        t = a.get("action_type", "")
        seen.add(t)
        by_type[t] = by_type.get(t, 0) + float(a.get("value", 0))
    for t in wanted:
        if by_type.get(t, 0) > 0:
            return by_type[t], by_type
    return 0.0, by_type


def pick_fallback(by_type):
    """Если цель неизвестна — берём первый осмысленный тип из приоритета."""
    for t in FALLBACK_PRIORITY:
        if by_type.get(t, 0) > 0:
            return t, by_type[t]
    return "", 0.0


def _preset_days(preset):
    """last_90d → 90. Невідомий формат — беремо 90, це наш типовий період."""
    digits = "".join(c for c in str(preset) if c.isdigit())
    return int(digits) if digits else 90


def _windows(days, step=30):
    """Межі вікон від найстарішого до вчорашнього. Сьогодні не включаємо —
    так само, як це робить сам date_preset у Meta."""
    until = dt.date.today() - dt.timedelta(days=1)
    since = until - dt.timedelta(days=days - 1)
    out = []
    a = since
    while a <= until:
        b = min(a + dt.timedelta(days=step - 1), until)
        out.append((a, b))
        a = b + dt.timedelta(days=1)
    return out


def insights(level, fields, extra=None):
    params = {"access_token": ACCESS_TOKEN, "level": level,
              "fields": fields, "date_preset": DATE_PRESET, "limit": 300}
    if extra:
        params.update(extra)
    url = f"{BASE}/{ACCOUNT_ID}/insights"
    try:
        return paged(url, params)
    except Exception as e:
        # Якщо навіть після повторів 90 днів подобово не віддаються —
        # просимо те саме вікнами по 30 днів. Для Meta це три легких
        # запити замість одного важкого, а на виході рівно ті самі рядки:
        # вікна не перетинаються. Краще втричі більше запитів, ніж
        # порожня вкладка.
        # Пробуємо вікна майже завжди. Виняток — помилки доступу: якщо
        # токен недійсний або немає прав на кабінет, три менші запити
        # дадуть рівно ту саму відмову, тільки втричі довше. Раніше тут
        # був перелік ознак «важкої» помилки, і будь-яке несподіване
        # формулювання Meta повз нього проходило.
        msg = str(e)
        auth = ('"code":190' in msg or '"code":10,' in msg
                or "permission" in msg.lower() or "access token" in msg.lower())
        if auth:
            raise
        days = _preset_days(DATE_PRESET)
        wins = _windows(days)
        n = len(wins)
        word = "вікно" if n % 10 == 1 and n % 100 != 11 else (
               "вікна" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "вікон")
        print(f"     ⚠ весь період одним запитом не віддається — "
              f"ділю на {n} {word} по 30 днів")
        out = []
        for a, b in wins:
            p = dict(params)
            p.pop("date_preset", None)
            p["time_range"] = json.dumps({"since": str(a), "until": str(b)})
            out += paged(url, p)
        return out


def fetch_thumbnails(ad_ids):
    """
    Возвращает {ad_id: image_url}.
    Пробуем несколько способов получить картинку — от простого к сложному.
    """
    thumbs = {}
    if not ad_ids:
        return thumbs

    CHUNK = 30
    for i in range(0, len(ad_ids), CHUNK):
        chunk = ad_ids[i:i+CHUNK]

        # Способ 1: поле picture и creative напрямую у объявления
        params = {
            "access_token": ACCESS_TOKEN,
            "ids": ",".join(chunk),
            "fields": "creative.fields(thumbnail_url,image_url,picture,effective_object_story_id)",
        }
        try:
            data = _get(f"{BASE}/", params)
        except Exception as e:
            print("  (превью способ 1: ошибка —", str(e)[:80], ")")
            data = {}

        for ad_id, obj in data.items():
            cr = obj.get("creative", {}) or {}
            url = (cr.get("picture") or cr.get("image_url") or
                   cr.get("thumbnail_url") or "")
            thumbs[ad_id] = url

        # Способ 2: для тех кто не получил — запросить adcreatives отдельно
        missing = [aid for aid in chunk if not thumbs.get(aid)]
        if missing:
            params2 = {
                "access_token": ACCESS_TOKEN,
                "ids": ",".join(missing),
                "fields": "adcreatives{thumbnail_url,picture,image_url}",
            }
            try:
                data2 = _get(f"{BASE}/", params2)
                for ad_id, obj in data2.items():
                    acs = obj.get("adcreatives", {}).get("data", []) or []
                    for ac in acs:
                        url = (ac.get("picture") or ac.get("image_url") or
                               ac.get("thumbnail_url") or "")
                        if url:
                            thumbs[ad_id] = url
                            break
            except Exception as e:
                print("  (превью способ 2: ошибка —", str(e)[:80], ")")

    return thumbs


def _best_image(cr):
    """Выбирает самую крупную доступную картинку из креатива."""
    # 1) полноразмерная картинка
    if cr.get("image_url"):
        return cr["image_url"]
    # 2) картинка из object_story_spec (link_data / video_data)
    spec = cr.get("object_story_spec", {}) or {}
    for k in ("link_data", "video_data"):
        d = spec.get(k, {}) or {}
        if d.get("picture"):
            return d["picture"]
        if d.get("image_url"):
            return d["image_url"]
    # 3) миниатюра — апскейлим параметры размера в URL Meta
    t = cr.get("thumbnail_url", "")
    if t:
        # Meta-миниатюры часто содержат p64x64 / s64x64 — поднимаем
        for sm, big in (("p64x64", "p600x600"), ("s64x64", "s600x600"),
                        ("p128x128", "p600x600")):
            t = t.replace(sm, big)
    return t


def download_images(banners):
    """
    Скачивает картинки баннеров локально в папку images/.
    Заменяет внешние ссылки на локальные пути — тогда браузер
    грузит их без блокировок CDN.
    Файлы называются по хэшу URL, чтобы не скачивать повторно.
    """
    import hashlib
    img_dir = OUT.parent / "images"
    img_dir.mkdir(exist_ok=True)

    for b in banners:
        url = b.get("image", "")
        if not url or not url.startswith("http"):
            continue
        # имя файла = хэш URL (не зависит от временных параметров)
        # берём часть URL до "?" чтобы определить расширение
        base_url = url.split("?")[0]
        ext = base_url.rsplit(".", 1)[-1].lower()
        if ext not in ("jpg", "jpeg", "png", "webp", "gif"):
            ext = "jpg"
        fname = hashlib.md5(base_url.encode()).hexdigest()[:16] + "." + ext
        fpath = img_dir / fname
        if not fpath.exists():
            try:
                r = requests.get(url, timeout=15,
                                 headers={"User-Agent": "Mozilla/5.0"})
                if r.status_code == 200:
                    fpath.write_bytes(r.content)
                else:
                    b["image"] = ""
                    continue
            except Exception:
                b["image"] = ""
                continue
        b["image"] = f"images/{fname}"


def _write(out_path, account_name, daily, banners, cur_sign, cur_code, label, fast):
    """Запис файлу кабінету. Один шлях для повного й швидкого збору —
    щоб формат не розʼїхався між режимами: сторінка читає той самий файл
    і не повинна знати, яким прогоном він зроблений."""
    dates = sorted({d["date"] for d in daily if d["date"]})
    period = f"{dates[0]} — {dates[-1]}" if dates else DATE_PRESET
    out = {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source": "Meta Marketing API",
        # Підпис кабінету прямо в даних: сторінка порівнює його з назвою
        # вкладки й кричить, якщо у файлі лежить чужий кабінет. Без підпису
        # сторінка не має жодного способу відрізнити цифри Plume від Matro.
        "account": account_name,
        "account_id": ACCOUNT_ID,
        **token_info(),
        "period": period,
        "currency": cur_sign,
        "currency_code": cur_code,
        # Коли банери взято з попереднього файлу, вони старші за цифри
        # кампаній. Сторінка має про це сказати, а не видавати вчорашнє за
        # сьогоднішнє, тому позначку кладемо в сам файл.
        "banners_stale": bool(fast and banners),
        "daily": daily,
        "banners": banners,
    }
    # Запис через тимчасовий файл: сторінка не прочитає напівзаписаний JSON.
    tmp = out_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, out_path)

    print(f"\n{label}✓ {out_path.name} готов: строк день×кампания {len(daily)}, "
          f"баннеров {len(banners)}{' (з попереднього збору)' if fast else ''}")
    if not fast:
        with_img = sum(1 for b in banners if b.get("image"))
        print(f"  Баннеров с картинкой: {with_img} из {len(banners)}")
        if with_img == 0 and banners:
            print("  ⚠ Картинки не пришли. Возможно, токену не хватает прав на креативы.")
    return True


def build(account_id=None, out_path=None, account_name="", access_token=None):
    global ACCOUNT_ID, OUT, ACCESS_TOKEN
    if account_id:
        ACCOUNT_ID = account_id
    if out_path:
        OUT = out_path
    if access_token:
        ACCESS_TOKEN = access_token

    label = f"[{account_name}] " if account_name else ""
    # Кабінет у лозі — щоб у логі Actions було видно, ЯКИЙ кабінет пішов у
    # ЯКИЙ файл. Саме цього рядка бракувало, щоб підміна кабінету
    # (data2.json з цифрами Plume) не їздила місяцями непоміченою.
    print(f"{label}кабінет {ACCOUNT_ID} → {OUT.name}")
    cur_sign, cur_code = fetch_account_currency()
    print(f"{label}валюта кабінету: {cur_code or '?'} ({cur_sign})")
    seen = set()
    print(f"{label}→ Тяну цели кампаний (optimization_goal)…")
    goals = fetch_campaign_goals()

    # карта имя->цель (на случай если в insights нет campaign_id)
    name_goal = {info["name"]: info for info in goals.values()}

    # 1) по дням × кампания
    print(f"{label}→ Тяну статистику по дням…")
    daily_raw = insights("campaign",
                          "campaign_id,campaign_name,spend,actions,date_start",
                          {"time_increment": 1})
    daily = []
    goal_used = {}
    for r in daily_raw:
        cid = r.get("campaign_id")
        cname = r.get("campaign_name", "—")
        info = goals.get(cid) or name_goal.get(cname) or {"goal": "", "actions": []}
        spend = float(r.get("spend", 0) or 0)
        res, by_type = count_result(r, info["actions"], seen)
        used_goal = info["goal"]
        if res == 0 and not info["actions"]:
            # цель неизвестна — fallback
            t, res = pick_fallback(by_type)
            used_goal = used_goal or "(авто)"
        goal_used[cname] = used_goal
        daily.append({
            "date": r.get("date_start"),
            "campaign": cname,
            "goal": GOAL_LABEL.get(used_goal, "Обращения"),
            "spend": round(spend, 2),
            "leads": int(round(res)),
            "cost_per_lead": round(spend / res, 2) if res else 0,
            "status": info.get("status", "UNKNOWN"),
            "daily_budget": info.get("daily_budget", 0),
            "budget_type": info.get("budget_type", ""),
        })

    # 2) баннери (оголошення) — АГРЕГАТ за період із точними результатами.
    # Без розбивки по днях: Meta коректно віддає actions лише на агрегаті,
    # поденна розбивка по оголошеннях розсипає конверсії й дає нулі.
    #
    # ШВИДКИЙ РЕЖИМ (--fast) пропускає весь цей блок. Саме він і з'їдає
    # більшу частину часу: статистика по тисячі оголошень, потім превʼю
    # пачками по 30, потім завантаження кожної нової картинки окремим
    # запитом. Цифри кампаній по днях — це два запити на кабінет, і вони
    # оновлюються за секунди.
    #
    # Головне: у швидкому режимі банери НЕ обнуляються, а беруться з
    # попереднього файлу. Інакше збір раз на три години стирав би вкладку
    # «Банери» до наступного нічного повного прогону — і це виглядало б як
    # поломка, а не як економія часу.
    if FAST:
        banners = []
        try:
            prev = json.loads(OUT.read_text(encoding="utf-8"))
            banners = prev.get("banners") or []
        except (OSError, ValueError):
            pass
        print(f"{label}→ Швидкий режим: оголошення й картинки пропускаю, "
              f"банери лишаю з попереднього збору ({len(banners)} шт.)")
        return _write(out_path=OUT, account_name=account_name, daily=daily,
                      banners=banners, cur_sign=cur_sign, cur_code=cur_code,
                      label=label, fast=True)

    print(f"{label}→ Тяну статистику по объявлениям (за период)…")
    ads_raw = insights("ad",
                        "ad_id,ad_name,campaign_id,campaign_name,spend,actions,ctr")

    # 2b) картинки креативов
    print(f"{label}→ Тяну превью баннеров…")
    ad_ids = list({r.get("ad_id") for r in ads_raw if r.get("ad_id")})

    # диагностика: смотрим что вообще возвращает API для первого объявления
    if ad_ids:
        try:
            diag = _get(f"{BASE}/", {
                "access_token": ACCESS_TOKEN,
                "ids": ad_ids[0],
                "fields": "name,creative.fields(thumbnail_url,image_url,picture)"
            })
            print("  [диаг] поля первого объявления:", list(diag.get(ad_ids[0], {}).keys()))
            cr = diag.get(ad_ids[0], {}).get("creative", {}) or {}
            print("  [диаг] поля creative:", list(cr.keys()))
            print("  [диаг] picture:", bool(cr.get("picture")),
                  "| image_url:", bool(cr.get("image_url")),
                  "| thumbnail_url:", bool(cr.get("thumbnail_url")))
        except Exception as e:
            print("  [диаг] ошибка:", str(e)[:120])

    thumbs = fetch_thumbnails(ad_ids)

    banners = []
    for r in ads_raw:
        cid = r.get("campaign_id")
        cname = r.get("campaign_name", "—")
        info = goals.get(cid) or name_goal.get(cname) or {"goal": "", "actions": []}
        spend = float(r.get("spend", 0) or 0)
        res, by_type = count_result(r, info["actions"], seen)
        if res == 0 and not info["actions"]:
            _, res = pick_fallback(by_type)
        banners.append({
            "banner": r.get("ad_name", "—"),
            "campaign": cname,
            "goal": GOAL_LABEL.get(info["goal"], "Обращения"),
            "spend": round(spend, 2),
            "leads": int(round(res)),
            "cost_per_lead": round(spend / res, 2) if res else 0,
            "ctr": round(float(r.get("ctr", 0) or 0), 2),
            "image": thumbs.get(r.get("ad_id"), ""),
        })

    print(f"{label}→ Скачиваю картинки баннеров локально…")
    download_images(banners)

    print(f"\n  {label}Какая цель определена у каждой кампании:")
    for name, g in sorted(goal_used.items()):
        print(f"   - {name}  →  {GOAL_LABEL.get(g, g or '(авто)')}")

    return _write(out_path=OUT, account_name=account_name, daily=daily,
                  banners=banners, cur_sign=cur_sign, cur_code=cur_code,
                  label=label, fast=False)


# Кабінети, які впали з першого разу. Наприкінці прогону пробуємо ще раз:
# до того моменту мине 10–20 хвилин, і ліміт запитів Meta точно відпустить.
# Саме цього бракувало — Matro падав рівно тому, що стартував одразу після
# найважчого кабінета, а другої спроби ніхто не робив до наступної доби.
FAILED = []


def run_account(label, **kw):
    print("\n" + "=" * 50)
    print(label)
    print("=" * 50)
    try:
        build(**kw)
        return True
    except Exception as e:
        print(f"  ✗ {label}: ошибка — {e}")
        FAILED.append((label, kw))
        return False


if __name__ == "__main__":
    if "PASTE_YOUR_TOKEN" in ACCESS_TOKEN or "XXXX" in ACCOUNT_ID:
        print("⚠  Укажите META_ACCESS_TOKEN и META_ACCOUNT_ID.")
    else:
        # Аккаунт 1 — Plume (основной)
        # Обгорнуто в try/except: раніше падіння тут (наприклад, токен Meta
        # втратив ads_read) вбивало ВЕСЬ скрипт необробленим винятком — і
        # аккаунт Matro нижче взагалі ніколи не запускався, навіть якщо з
        # ним самим усе було гаразд. Тепер падіння одного акаунта більше не
        # блокує другий.
        ok = run_account("АККАУНТ 1: Plume",
                         account_id=ACCOUNT_ID,
                         out_path=Path(__file__).parent / "data.json",
                         account_name="Plume")

        # Аккаунт 2 — Matro (вкладка "Matro" в index.html, switchAccount('data2.json','Matro'))
        #
        # Перед збором перевіряємо сам ідентифікатор кабінету. Раніше цієї
        # перевірки не було, і хибне значення не ламало збір, а підміняло
        # дані: data2.json заповнювався кабінетом Plume, вкладка «Matro»
        # показувала цифри Plume, і помилка виглядала як «дані не ті».
        # Краще лишити вкладку з помилкою завантаження, ніж показати чужі
        # цифри як свої.
        if not ACCOUNT_ID_2.startswith("act_") or "XXXX" in ACCOUNT_ID_2:
            print(f"\n✗ META_ACCOUNT_ID_2 має вигляд '{ACCOUNT_ID_2}' — це не "
                  f"ідентифікатор кабінету (очікується act_…). Matro пропущено, "
                  f"data2.json не перезаписано.")
            ok = False
        elif ACCOUNT_ID_2 == ACCOUNT_ID:
            print(f"\n✗ META_ACCOUNT_ID_2 збігається з META_ACCOUNT_ID "
                  f"({ACCOUNT_ID}) — це той самий кабінет. Matro пропущено, "
                  f"data2.json не перезаписано, щоб на вкладці «Matro» не "
                  f"з'явились цифри Plume.")
            ok = False
        else:
            # Якщо окремий токен для Matro не заданий — пробуємо тим самим
            # токеном, що й Plume (нерідко один Business Manager / один токен
            # має доступ одразу до кількох рекламних кабінетів). Раніше тут
            # просто пропускали Matro, тому data2.json ніколи не з'являвся —
            # коментар обіцяв фолбек, а код його не робив.
            token_for_matro = ACCESS_TOKEN_2 or ACCESS_TOKEN
            using_fallback = not ACCESS_TOKEN_2
            if using_fallback:
                print("\nℹ  META_ACCESS_TOKEN_MATRO не задан — пробую токеном Plume "
                      "(META_ACCESS_TOKEN). Якщо цей токен не бачить кабінет Matro, "
                      "нижче буде помилка доступу — тоді потрібен окремий токен.")
            # Пауза перед другим акаунтом — лимит запитів у Meta діє на рівні
            # ДОДАТКУ (не токена), тож одразу після великого Plume-акаунта
            # другий акаунт легко впирається в "Application request limit reached".
            # 45 секунд після Plume не вистачало. Plume — це 1640 рядків і
            # близько тисячі запитів превʼю, а ліміт Meta рахується НА
            # ДОДАТОК, не на токен. Matro стартував у не відпущений ліміт і
            # отримував не чесне «rate limit», а code 2 «Service temporarily
            # unavailable» — через що півтора місяця виглядало як поламаний
            # кабінет. Діагностика з Render (/api/meta/probe) показала, що
            # той самий запит проходить без проблем, коли перед ним нічого
            # важкого не було.
            # Пауза потрібна рівно через ту тисячу запитів превʼю. У
            # швидкому режимі їх немає взагалі — два запити на кабінет у
            # ліміт не впираються, і чекати нема за чим.
            pause_s = 0 if FAST else 240
            if pause_s:
                print(f"\n⏸  Пауза {pause_s}с перед Matro (ліміт запитів Meta рахується на додаток, "
                      f"а Plume перед цим зробив їх тисячі)…")
                time.sleep(pause_s)
            if not run_account("АККАУНТ 2: Matro",
                               account_id=ACCOUNT_ID_2,
                               out_path=Path(__file__).parent / "data2.json",
                               account_name="Matro",
                               access_token=token_for_matro):
                if using_fallback:
                    print("     (можливо, токен Plume не має доступу до кабінету "
                          "Matro — тоді потрібен окремий META_ACCESS_TOKEN_MATRO)")
                ok = False

        # ── Аккаунт 3 — другий кабінет Plume (вкладка "Plume 2") ──────────
        # Ті самі граблі, що й з Matro, тому та сама перевірка: хибний
        # ідентифікатор не повинен тихо записати чужий кабінет у data3.json.
        if not ACCOUNT_ID_3.startswith("act_") or "XXXX" in ACCOUNT_ID_3:
            print(f"\n✗ META_ACCOUNT_ID_3 має вигляд '{ACCOUNT_ID_3}' — це не "
                  f"ідентифікатор кабінету (очікується act_…). {ACCOUNT_NAME_3} "
                  f"пропущено, data3.json не перезаписано.")
            ok = False
        elif ACCOUNT_ID_3 in (ACCOUNT_ID, ACCOUNT_ID_2):
            print(f"\n✗ META_ACCOUNT_ID_3 ({ACCOUNT_ID_3}) збігається з іншим "
                  f"кабінетом. {ACCOUNT_NAME_3} пропущено, data3.json не "
                  f"перезаписано.")
            ok = False
        else:
            pause_s = 0 if FAST else 120
            if pause_s:
                print(f"\n⏸  Пауза {pause_s}с перед {ACCOUNT_NAME_3} (ліміт запитів Meta)…")
                time.sleep(pause_s)
            if not run_account(f"АККАУНТ 3: {ACCOUNT_NAME_3}",
                               account_id=ACCOUNT_ID_3,
                               out_path=Path(__file__).parent / "data3.json",
                               account_name=ACCOUNT_NAME_3,
                               access_token=ACCESS_TOKEN_3 or ACCESS_TOKEN):
                ok = False

        # Друга спроба для впалих кабінетів — у самому кінці, коли всі
        # інші вже зібрані й ліміт Meta відпустив. Перший пробіг показав,
        # що Matro падає не сам по собі: той самий запит із Render
        # проходить без єдиної помилки, варто лише не стріляти ним одразу
        # після тисячі запитів Plume.
        if FAILED:
            retry = list(FAILED)
            FAILED.clear()
            cool = 60 if FAST else 420
            print(f"\n⏸  Не зібралось кабінетів: {len(retry)}. Чекаю {cool}с і "
                  f"пробую ще раз — ліміт запитів Meta до того часу відпустить…")
            time.sleep(cool)
            again = 0
            for label, kw in retry:
                if run_account(label + " (друга спроба)", **kw):
                    again += 1
            if again:
                print(f"\n✓ з другої спроби зібрано: {again} з {len(retry)}")
            ok = not FAILED

        # Явний код завершення — щоб run_script() в app.py міг чесно
        # написати в лог "ЗАВЕРШИВСЯ З ПОМИЛКОЮ", а не мовчки "завершено",
        # коли насправді один чи обидва акаунти впали.
        if not ok:
            sys.exit(1)
