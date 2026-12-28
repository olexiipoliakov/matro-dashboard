# -*- coding: utf-8 -*-
"""
fetch_bitrix_history.py — архів усієї історії CRM у вигляді щоденних підсумків.

Навіщо окремо від основного збору. bitrix_data.json тримає 90 днів «сирими»:
кожна угода з товарними позиціями, щоб на сторінці можна було розкрити
менеджера й побачити конкретні продажі. Для історії за роки такий формат не
годиться — файл виріс би до десятків мегабайт, і сторінка качала б його при
кожному відкритті. Тому тут зберігаються не угоди, а числа по днях:

    дата · менеджер · угод · сума · забраковано · лідів · забраковано лідів

Рік такої історії важить кілька сотень кілобайт замість мегабайтів.

Які суми тут лежать. Дві, і це навмисно:

    sum       валова — поле «Сума» угоди (OPPORTUNITY), разом із доставкою,
              накладеним платежем, заносом і збіркою
    turnover  товарні рядки без усього переліченого — саме це в дашборді
              означає «оборот», і саме це порівнюють із головною сторінкою

Товарні рядки доводиться питати по кожній угоді окремо (пачками по 25), тому
раніше їх тут не було зовсім і архів показував валову суму. Через це листопад
2026 в історії виглядав на 10 049 769 ₴, а в таблиці по днях — на 9 438 582 ₴,
і сходились вони тільки в поясненні дрібним шрифтом. Тепер обидві цифри
рахуються, а які місяці вже перераховані — видно в goods_months.

Розбивки за товарами (матраци / аксесуари / ліжка) в архіві так і немає: вона
потрібна тільки на живому вікні, а файл роздула б утричі.

Як запускається. Один раз вручну — збирає все від першої угоди в порталі до
початку «живого» вікна (сьогодні мінус DAYS_BACK). Далі місяці, які вже є у
файлі, не перезбираються, тому повторний запуск лише дописує нові — це
секунди. Якщо в CRM чистили старі угоди й архів треба перебудувати, видаліть
bitrix_history.json або запустіть із --rebuild.

    python3 fetch_bitrix_history.py                    # дозібрати те, чого немає
    python3 fetch_bitrix_history.py --rebuild          # перебудувати все з нуля
    python3 fetch_bitrix_history.py --from 2024-01     # тільки з цього місяця
    python3 fetch_bitrix_history.py --refill --from 2024-01   # перерахувати вже зібране
    python3 fetch_bitrix_history.py --no-products      # швидко, без товарних сум
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from calendar import monthrange
from datetime import date, datetime, timedelta
from pathlib import Path

import fetch_bitrix as fb

OUT = Path(__file__).parent / "bitrix_history.json"

# Скільки днів лишається «живими» в основному файлі. Архів закінчується там,
# де починається вони, щоб ті самі дні не рахувались двічі.
LIVE_DAYS = fb.DAYS_BACK

HIST_DEAL_FIELDS = ["ID", "STAGE_ID", "OPPORTUNITY", "DATE_CREATE",
                    "ASSIGNED_BY_ID", "SOURCE_ID"]
HIST_LEAD_FIELDS = ["ID", "STATUS_ID", "STATUS_SEMANTIC_ID", "SOURCE_ID",
                    "DATE_CREATE", "ASSIGNED_BY_ID",
                    # Назва заявки — єдине, звідки видно, про який товар
                    # питали: категорії в ліда немає взагалі.
                    "TITLE",
                    fb.LEAD_REJECT_REASON_FIELD, fb.LEAD_REJECT_REASON_TEXT_FIELD]

# Групи лідів навмисно збігаються з товарними категоріями угод, а не з
# побутовими назвами. Інакше ліди й оборот міряли б різне: у класифікації
# товарів ліжко — це «мʼякі меблі», а топер — «матраци», і розріз «ліжка»
# окремою групою не зійшовся б із жодною сумою на дашборді.
LEAD_GROUPS = [
    ("corpus",      ["шаф", "шкаф", "стіл", "стол", "тумб", "комод", "полиц",
                     "пенал", "консол", "передпок", "прихож", "вітрин"]),
    ("soft",        ["диван", "ліжк", "кроват", "krovat", "крісл", "кресл", "пуф"]),
    ("mattresses",  ["матрас", "матрац", "matras", "топер", "топпер", "topper"]),
    ("accessories", ["подушк", "ковдр", "одеял", "наматрац", "намотрац", "чохол", "чехол"]),
]


def lead_group(title):
    t = (title or "").lower()
    for name, keys in LEAD_GROUPS:
        if any(k in t for k in keys):
            return name
    return "other"


# Категорії товарних рядків → групи лідів. Порядок важливий: якщо в заявці
# і шафа, і матрац, лід рахуємо корпусним — саме складна позиція визначає,
# про що була розмова й чому вона могла зірватись.
CAT_TO_GROUP = [("case_furniture", "corpus"), ("wardrobes", "corpus"),
                ("soft_furniture", "soft"), ("mattresses", "mattresses"),
                ("accessories", "accessories")]


# Склад даних, який уміє рахувати нинішній збирач. Місяць, де бракує
# будь-чого з цього, порахований старою версією і перебирається сам.
EXPECTED_GROUPS = {g for g, _ in LEAD_GROUPS} | {"other"}

# Скільки застарілих місяців брати за один прогін. Без обмеження перший же
# нічний запуск після зміни збирача поліз би перебирати два роки — це
# години і ризик впертись у таймаут. Кілька прогонів вилікують архів самі.
STALE_PER_RUN = 6


def is_stale(label, data):
    """Чи рахувався місяць застарілою версією збирача."""
    sales = (data.get("sales_by_month") or {}).get(label)
    if not sales or "corp_baskets" not in sales:
        return True
    if label not in (data.get("rejects_by_month") or {}):
        return True
    if label not in (data.get("rejected_items_by_month") or {}):
        return True
    leads = (data.get("leads_by_month") or {}).get(label)
    if not leads or set(leads) != EXPECTED_GROUPS:
        return True
    return False


def lead_group_of(lead, lead_cats):
    """Група ліда: спершу за вкладкою «Товари», і лише якщо її не заповнили —
    за текстом заголовка. Заголовок лишається запасним шляхом, бо товари
    проставляють не завжди, а стару історію інакше не розкласти взагалі."""
    cats = lead_cats.get(lead.get("ID")) or []
    for cat, group in CAT_TO_GROUP:
        if cat in cats:
            return group
    if cats:
        return "other"
    return lead_group(lead.get("TITLE"))


def months_between(first, last):
    """Перелік місяців як ('2024-03', початок, кінець_включно, повний?).

    Четверте поле — чи вліз місяць цілком. Без нього місяць, обрізаний
    межею збору, однаково потрапляв у months_done і більше ніколи не
    добирався: саме так у архіві назавжди застрягла половина липня
    й три дні серпня 2026, а між архівом і живим вікном зяяла діра на 35 днів.
    """
    y, m = first.year, first.month
    out = []
    while (y, m) <= (last.year, last.month):
        start = date(y, m, 1)
        end = date(y, m, monthrange(y, m)[1])
        out.append((f"{y}-{m:02d}", start, min(end, last), end <= last))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def call_first_page(method, params):
    """Один запит без перелистування.

    fb.call() завжди доходить до кінця списку — для місячних вибірок це
    правильно, але тут нам потрібен лише найперший рядок. Через fb.call()
    питання «коли почався портал» коштувало б вигрузки всіх угод за всі
    роки (сотні запитів) замість одного.

    URL із вебхуком у текст помилки не потрапляє: він містить ключ доступу,
    а лог збору видно в Actions.
    """
    q = dict(params)
    q["start"] = 0
    url = f"{fb.WEBHOOK_URL}/{method}.json?{urllib.parse.urlencode(q, doseq=True)}"
    req = urllib.request.Request(url, headers=fb.HTTP_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        raise RuntimeError(f"Bitrix API {method}: {type(e).__name__}")
    if "error" in data:
        raise RuntimeError(f"Bitrix API {method}: "
                           f"{data.get('error_description', data['error'])}")
    result = data.get("result") or []
    return result if isinstance(result, list) else []


def first_deal_date():
    """Дата найранішої угоди в порталі. Якщо порожньо — сьогодні."""
    rows = call_first_page("crm.deal.list", {
        "select[]": ["ID", "DATE_CREATE"],
        "order[DATE_CREATE]": "ASC",
    })
    for r in rows[:1]:
        d = fb.to_date(r.get("DATE_CREATE"))
        if d:
            return date.fromisoformat(d)
    return date.today()


def fetch_range(method, fields, start, end):
    return fb.call(method, {
        "filter[>=DATE_CREATE]": start.isoformat(),
        "filter[<=DATE_CREATE]": end.isoformat() + "T23:59:59",
        "select[]": fields,
        "order[DATE_CREATE]": "ASC",
    })


# Скільки угод у місяці ще має сенс розкривати по товарах.
#
# Листопад 2023 містить 38 тисяч угод — це разовий імпорт із попередньої
# системи, у якого DATE_CREATE в усіх однаковий. Питати товарні рядки для
# нього означає півтори тисячі запитів заради місяця, який усе одно ні з
# чим не порівнюють. Такі місяці лишаються тільки з валовою сумою, і
# сторінка про це каже вголос.
PRODUCT_MONTH_CAP = 3000

# Скільки останніх місяців перебирати заново при кожному прогоні.
RECHECK_MONTHS = 2


def deal_turnover(rows):
    """Сума товарних рядків угоди: без доставки, накладеного платежу,
    заносу й збірки.

    Та сама мірка, що в основному зборі (build_deal_categories): у
    дашборді «оборот» означає вартість товару й нічого більше. Рядок без
    назви, але з сумою, навмисно не додаємо — у живому зборі він
    позначається прапорцем для ручної перевірки, і мовчки зарахувати його
    тут означало б розійтися з головною сторінкою.
    """
    total = 0.0
    for r in rows or []:
        name = r.get("PRODUCT_NAME", "") or ""
        price = float(r.get("PRICE_BRUTTO") or r.get("PRICE") or 0)
        qty = float(r.get("QUANTITY") or 0)
        amount = price * qty
        if not name.strip():
            continue
        if fb.is_service_line(name):
            continue
        total += amount
    return total


CAT_KEYS = ("mattresses", "soft_furniture", "wardrobes", "case_furniture",
            "accessories", "unrecognized")


def deal_category_sums(rows):
    """Та сама розкладка по категоріях, що в build_deal_categories, але
    зведена до одного словника. Потрібна для відмов: у місячному архіві
    зберігати кожну відмовлену угоду окремо немає сенсу, а знати, у якій
    категорії місяць просів, — є."""
    out = {k: 0.0 for k in CAT_KEYS}
    for r in rows or []:
        name = r.get("PRODUCT_NAME", "") or ""
        price = float(r.get("PRICE_BRUTTO") or r.get("PRICE") or 0)
        qty = float(r.get("QUANTITY") or 0)
        amount = price * qty
        if not name.strip() or fb.is_service_line(name):
            continue
        cat = fb.classify_product_category(name)
        out[cat if cat in out else "unrecognized"] += amount
    return out


def aggregate_month(start, end, stage_names, with_products=True):
    """Підсумки одного місяця: ({(дата, менеджер): лічильники}, відмови)."""
    cells = {}

    def cell(d, mid):
        key = (d, mid)
        if key not in cells:
            cells[key] = {"deals": 0, "sum": 0.0, "deals_lost": 0, "sum_lost": 0.0,
                          "turnover": 0.0, "leads": 0, "leads_lost": 0}
        return cells[key]

    deals = fetch_range("crm.deal.list", HIST_DEAL_FIELDS, start, end)

    # Товарні рядки — одним заходом на весь місяць, пачками по 25 угод.
    # Відмовлені питаємо теж: раніше їх свідомо пропускали («товарів там
    # немає за означенням»), і це виявилось неправдою — приблизно в
    # третини відмов товари заведені. Без них на питання «чого саме в нас
    # не купили» відповіді не було взагалі.
    turn = {}
    prod_rows = {}
    if with_products and deals:
        all_ids = [d.get("ID") for d in deals]
        if len(all_ids) > PRODUCT_MONTH_CAP:
            print(f"      товари пропущено: {len(all_ids)} угод у місяці "
                  f"(поріг {PRODUCT_MONTH_CAP}) — лишається тільки валова сума")
        else:
            prod_rows = fb.fetch_deal_products(all_ids)
            turn = {did: deal_turnover(rows) for did, rows in prod_rows.items()}

    # Відмови місяця — одним зведенням, без деталізації по днях і
    # менеджерах: інакше архів за два роки роздувся б удвічі заради
    # розділу, який читають згори вниз раз на місяць.
    rejects = {"deals": 0, "amount": 0.0, "goods": 0.0, "no_rows": 0,
               "categories": {k: 0.0 for k in CAT_KEYS}, "stages": {}}

    # Продажі місяця в розрізі категорій і складу кошика. Живий зріз
    # (bitrix_data.json) тримає товарні рядки лише за 90 днів, тож без цього
    # на питання «а за весь рік?» відповіді немає взагалі. Зберігаємо
    # зведення, а не кожну угоду: рядок на місяць замість тисячі.
    sales = {"deals": 0, "turnover": 0.0, "with_rows": 0,
             "categories": {k: 0.0 for k in CAT_KEYS},
             "cat_deals": {k: 0 for k in CAT_KEYS},
             # Кошики з корпусом: скільки їх, скільки з них «чисті» (крім
             # корпусу нічого немає) і з чим саме корпус поєднують.
             "corp_baskets": 0, "corp_pure": 0, "corp_turnover": 0.0,
             "corp_basket_sum": 0.0, "other_basket_sum": 0.0,
             "corp_with": {k: 0 for k in CAT_KEYS}}

    for d in deals:
        day = fb.to_date(d.get("DATE_CREATE"))
        if not day:
            continue
        mid = str(d.get("ASSIGNED_BY_ID") or "")
        amount = float(d.get("OPPORTUNITY") or 0)
        name = stage_names.get(d.get("STAGE_ID", ""), {}).get("name", "").strip().lower()
        c = cell(day, mid)
        # Відмови й помилкові рахуємо окремо — тією самою міркою, що й на
        # сторінці CRM, інакше архів і живі дані міряли б різне.
        if name in fb.EXCLUDED_STAGE_NAMES:
            c["deals_lost"] += 1
            c["sum_lost"] += amount
            rejects["deals"] += 1
            rejects["amount"] += amount
            rows_d = prod_rows.get(d.get("ID")) or []
            if rows_d:
                rejects["goods"] += deal_turnover(rows_d)
                for k, v in deal_category_sums(rows_d).items():
                    rejects["categories"][k] += v
            else:
                rejects["no_rows"] += 1
            st = stage_names.get(d.get("STAGE_ID", ""), {}).get("name", "").strip()
            rejects["stages"][st] = rejects["stages"].get(st, 0) + 1
        else:
            c["deals"] += 1
            c["sum"] += amount
            c["turnover"] += turn.get(d.get("ID"), 0.0)

            sales["deals"] += 1
            rows_d = prod_rows.get(d.get("ID")) or []
            if rows_d:
                cs = deal_category_sums(rows_d)
                basket = sum(cs.values())
                sales["with_rows"] += 1
                sales["turnover"] += basket
                for k, v in cs.items():
                    sales["categories"][k] += v
                    if v > 0:
                        sales["cat_deals"][k] += 1
                corp = cs["wardrobes"] + cs["case_furniture"]
                if corp > 0:
                    sales["corp_baskets"] += 1
                    sales["corp_turnover"] += corp
                    sales["corp_basket_sum"] += basket
                    # «Чистий» — у кошику немає нічого, крім корпусу й шаф.
                    if abs(basket - corp) < 0.01:
                        sales["corp_pure"] += 1
                    else:
                        for k, v in cs.items():
                            if v > 0 and k not in ("wardrobes", "case_furniture"):
                                sales["corp_with"][k] += 1
                else:
                    sales["other_basket_sum"] += basket

    # Причини забракування лідів по товарних групах. У живому вікні вони є
    # лише за 90 днів і щодня безповоротно випадають із нього — тут вони
    # лишаються назавжди.
    lead_stats = {g: {"leads": 0, "converted": 0, "junk": 0, "reasons": {}}
                  for g, _ in LEAD_GROUPS}
    lead_stats["other"] = {"leads": 0, "converted": 0, "junk": 0, "reasons": {}}

    month_leads = fetch_range("crm.lead.list", HIST_LEAD_FIELDS, start, end)

    # Вкладка «Товари» ліда — те саме, що в живому зборі. Заголовок як
    # джерело категорії не годиться: у переважної більшості лідів там
    # просто імʼя клієнта.
    lead_cats = {}
    lead_names = {}
    if with_products and month_leads:
        if len(month_leads) > PRODUCT_MONTH_CAP:
            print(f"      товари лідів пропущено: {len(month_leads)} лідів "
                  f"(поріг {PRODUCT_MONTH_CAP}) — категорія лише за заголовком")
        else:
            try:
                rows = fb.fetch_deal_products([l.get("ID") for l in month_leads],
                                              method="crm.lead.productrows.get")
                lead_cats = {lid: fb.product_rows_categories(r) for lid, r in rows.items()}
                lead_names = {lid: fb.summarize_deal_products(r) for lid, r in rows.items()}
            except Exception as e:
                print(f"      ⚠ товари лідів не прийшли ({e}) — категорія за заголовком")

    # Назви товарів у забракованих заявках. Лічильника причин мало: питання
    # «чого саме не було на складі» виникає щоразу, а відповідь досі жила
    # тільки в 90-денному вікні й щодня з нього випадала. Зберігаємо лише
    # по товарних групах — 10 тисяч лідів «без товару» це сміття, і воно
    # роздуло б файл удвічі ні за чим.
    rejected_items = []

    for l in month_leads:
        day = fb.to_date(l.get("DATE_CREATE"))
        if not day:
            continue

        grp = lead_group_of(l, lead_cats)
        g = lead_stats[grp]
        g["leads"] += 1
        if str(l.get("STATUS_ID") or "") == "CONVERTED":
            g["converted"] += 1
        if str(l.get("STATUS_SEMANTIC_ID") or "").upper() == "F":
            g["junk"] += 1
            rid = fb._one(l.get(fb.LEAD_REJECT_REASON_FIELD))
            # Коли списком не скористались, лишається старе текстове поле.
            key = str(rid) if rid else (fb._one(l.get(fb.LEAD_REJECT_REASON_TEXT_FIELD))
                                        or "(не вказано)")
            g["reasons"][key] = g["reasons"].get(key, 0) + 1
            if grp != "other":
                # Назва з картки, а якщо товари не заведені — заголовок
                # заявки: менеджери часто пишуть товар саме туди.
                name = (lead_names.get(l.get("ID")) or "").strip() \
                       or (l.get("TITLE") or "").strip()
                rejected_items.append([day, grp, key, name[:70]])

        c = cell(day, str(l.get("ASSIGNED_BY_ID") or ""))
        c["leads"] += 1
        # Забракований лід — той, у якого Bitrix сам позначив статус як
        # провалений (STATUS_SEMANTIC_ID = "F"). Саме це поле читає й
        # основний збір, тому архів і живі дані рахують те саме. За назвою
        # статусу тут орієнтуватись не можна: «CONVERTED» — це лід, який
        # перетворили на угоду, тобто успіх, а не брак.
        if str(l.get("STATUS_SEMANTIC_ID") or "").upper() == "F":
            c["leads_lost"] += 1

    rejects["goods"] = round(rejects["goods"], 2)
    rejects["amount"] = round(rejects["amount"], 2)
    rejects["categories"] = {k: round(v, 2) for k, v in rejects["categories"].items()}
    for key in ("turnover", "corp_turnover", "corp_basket_sum", "other_basket_sum"):
        sales[key] = round(sales[key], 2)
    sales["categories"] = {k: round(v, 2) for k, v in sales["categories"].items()}
    return cells, rejects, sales, lead_stats, rejected_items


def main():
    if not fb.WEBHOOK_URL:
        print("⚠  Задайте BITRIX_WEBHOOK_URL.")
        sys.exit(1)

    rebuild = "--rebuild" in sys.argv
    # --refill: перезібрати місяці, які вже є у файлі. Потрібен один раз,
    # щоб дописати товарні суми в історію, зібрану до того, як вони тут
    # з'явились. Без нього такі місяці лишились би назавжди з однією
    # валовою сумою — months_done їх більше не чіпає.
    refill = "--refill" in sys.argv
    no_products = "--no-products" in sys.argv
    from_month = None
    if "--from" in sys.argv:
        from_month = sys.argv[sys.argv.index("--from") + 1]

    data = {}
    if OUT.exists() and not rebuild:
        try:
            data = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    months_done = set(data.get("months_done") or [])
    # Місяці, для яких порахована сума товарних рядків. Потрібні сторінці:
    # вона має знати, де число — це товар, а де ще стара валова сума, і
    # сказати про це, а не змішувати мовчки.
    goods_months = set(data.get("goods_months") or [])
    rejects_by_month = dict(data.get("rejects_by_month") or {})
    sales_by_month = dict(data.get("sales_by_month") or {})
    leads_by_month = dict(data.get("leads_by_month") or {})
    rejected_items_by_month = dict(data.get("rejected_items_by_month") or {})
    rows = {f'{r["date"]}|{r["manager_id"]}': r for r in (data.get("rows") or [])}

    stage_names = fb.fetch_deal_stages()
    # Довідник причин забракування тягнемо один раз на весь прогін: він
    # однаковий для всіх місяців, а в самих місяцях зберігаються лише id.
    reject_reasons = fb.fetch_reject_reasons()
    print(f"  причин забракування у довіднику: {len(reject_reasons)}")
    users = fb.fetch_users()

    # Збираємо до вчора, а не до початку живого вікна.
    #
    # Раніше архів зупинявся там, де починається живе вікно. Але вікно
    # їде вперед щодня, а архів збирається раз на місяць — між ними
    # щодня росла діра, до 30 днів перед черговим запуском. Тепер архів
    # і живі дані перекриваються, і дірки не буває взагалі.
    last = date.today() - timedelta(days=1)
    first = first_deal_date()
    print(f"=== Архів CRM: {first} … {last} ===")
    if first > last:
        print("Уся історія вкладається в живе вікно — архів не потрібен.")
        return

    todo = months_between(first, last)
    if from_month:
        todo = [m for m in todo if m[0] >= from_month]
    if not refill:
        # Останні RECHECK_MONTHS місяців перезбираємо завжди, навіть якщо
        # вони вже «зроблені».
        #
        # Угоду відхиляють не в день створення. Листопад заморозився з 54
        # відмовами, а через два тижні їх стало 75 — і 380 тисяч гривень,
        # яких насправді немає, лишились би в архіві назавжди. Два місяці
        # перебрати — це секунди, а числа перестають розходитись із живими.
        warm = {m[0] for m in todo[-RECHECK_MONTHS:]}
        # Плюс місяці, пораховані старою версією. Коли у збирача змінюється
        # склад даних, у файлі лишається мішанка: свіжі місяці в новій
        # розкладці, старі в старій, і річний підсумок бреше. Раніше це
        # лікувалось галочкою «перерахувати все», про яку треба памʼятати.
        stale = [m[0] for m in todo if is_stale(m[0], data)]
        if stale:
            print(f"  застарілих місяців: {len(stale)}; беру останні "
                  f"{min(len(stale), STALE_PER_RUN)}")
        warm |= set(stale[-STALE_PER_RUN:])
        todo = [m for m in todo if m[0] not in months_done or m[0] in warm]
    if not todo:
        print("Нових місяців немає — архів актуальний.")
        return
    print(f"  місяців до збору: {len(todo)} (вже у файлі: {len(months_done)})"
          f"{' · перезбираю все' if refill else ''}"
          f"{' · без товарних сум' if no_products else ''}")

    started = datetime.now()
    for i, (label, start, end, full) in enumerate(todo, 1):
        try:
            cells, month_rejects, month_sales, month_leads, month_items = \
                aggregate_month(start, end, stage_names,
                                with_products=not no_products)
        except Exception as e:
            # Обірвався один місяць — не втрачаємо решту: що зібрали, те
            # зберігаємо, а місяць лишається «не зробленим» і дозбереться
            # наступним запуском.
            print(f"  ✗ {label}: {type(e).__name__}: {e}")
            break
        # Перезбираючи місяць, спершу прибираємо його старі рядки. Інакше
        # день, у якому менеджера перепризначили, лишився б у файлі двічі
        # — і старим рядком, і новим.
        for k in [k for k in rows if k.startswith(label)]:
            del rows[k]
        for (day, mid), c in cells.items():
            rows[f"{day}|{mid}"] = dict(c, date=day, manager_id=mid)
        rejects_by_month[label] = month_rejects
        sales_by_month[label] = month_sales
        leads_by_month[label] = month_leads
        rejected_items_by_month[label] = month_items
        # Тільки повний місяць вважаємо зробленим. Поточний (і будь-який
        # обрізаний) лишається в черзі й перезбереться наступного разу —
        # інакше він застрягне напівпорожнім назавжди.
        if full:
            months_done.add(label)
        got_turnover = any(c.get("turnover") for c in cells.values())
        if got_turnover:
            goods_months.add(label)
        else:
            goods_months.discard(label)
        print(f"  [{i}/{len(todo)}] {label}: днів {len({d for d, _ in cells})}, "
              f"рядків {len(cells)}"
              f"{', товарні суми є' if got_turnover else ', тільки валова'}"
              f"{'' if full else '  (місяць ще не закрито — зберемо ще раз)'}")

        # Зберігаємо після кожного місяця: збір усієї історії може тривати
        # десятки хвилин, і впасти на середині — нормальна подія.
        save(data, rows, months_done, goods_months, users, first, last,
             rejects_by_month, sales_by_month, leads_by_month, reject_reasons,
             rejected_items_by_month)

    sec = (datetime.now() - started).total_seconds()
    print(f"✓ готово за {sec / 60:.1f} хв · рядків у архіві: {len(rows)} · "
          f"файл {OUT.stat().st_size / 1024:.0f} КБ")


def save(data, rows, months_done, goods_months, users, first, last,
         rejects_by_month=None, sales_by_month=None, leads_by_month=None,
         reject_reasons=None, rejected_items_by_month=None):
    out = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "from": str(first),
        "to": str(last),
        "live_days": LIVE_DAYS,
        # Сума тут — «валом» (OPPORTUNITY), без розбивки за товарами.
        # Сторінка має це підписати, щоб ніхто не порівнював її з «за
        # товарами» за останні 90 днів і не шукав неіснуючу розбіжність.
        # sum — валова (OPPORTUNITY), turnover — сума товарних рядків без
        # доставки, накладеного платежу, заносу й збірки. Друге і є «оборот»
        # у значенні дашборду; перше лишаємо, бо для старих місяців іншого
        # немає, і бо різниця між ними сама по собі корисна.
        "sum_kind": "gross",
        "turnover_kind": "goods",
        "users": users,
        "months_done": sorted(months_done),
        "goods_months": sorted(goods_months),
        # Відмови по місяцях: скільки угод і грошей не відбулось і в яких
        # категоріях. goods — за товарними рядками (те саме, що «оборот»),
        # amount — валова сума з картки, по всіх відмовах разом; no_rows —
        # скільки з них закрили, так і не завівши товар.
        "rejects_by_month": rejects_by_month or {},
        # Продажі по місяцях у розрізі категорій і складу кошика. Живий зріз
        # тримає товарні рядки лише 90 днів, тож усе, що далі назад, —
        # тільки звідси.
        "sales_by_month": sales_by_month or {},
        # Ліди по товарних групах і причини забракування. reject_reasons —
        # довідник «id варіанта → текст», інакше в місяцях лежали б самі id.
        "leads_by_month": leads_by_month or {},
        "reject_reasons": reject_reasons or {},
        # Забраковані заявки по товарних групах: [дата, група, причина, назва].
        # Саме звідси беруться відповіді на «а чого саме не було на складі».
        "rejected_items_by_month": rejected_items_by_month or {},
        "rows": sorted(rows.values(), key=lambda r: (r["date"], r["manager_id"])),
    }
    tmp = OUT.with_name(OUT.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    data.clear()
    data.update(out)


if __name__ == "__main__":
    main()
