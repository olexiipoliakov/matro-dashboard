# -*- coding: utf-8 -*-
"""
users_store.py — люди, їхні паролі й те, які сторінки їм відкриті.

Навіщо. Доступ до дашборду був один на всіх: або повний пароль, або нічого
(плюс два вузькі входи — озвучка й демпінг — зашиті у змінні середовища).
Щоб дати людині одну сторінку, доводилось правити код і передеплоювати.
Тепер люди живуть у таблиці, і права змінюються з адмінки.

ЧОГО ТУТ НЕМАЄ НАВМИСНО

    Паролів. У таблиці лежить лише хеш (PBKDF2-HMAC-SHA256, 200 000
    ітерацій, власна сіль на кожного). Прочитати пароль назад неможливо —
    ні адміну, ні тому, хто отримав доступ до таблиці. Забув пароль —
    адмін задає новий, а не «нагадує» старий.

    Адміністратора. Власник дашборду лишається у змінних середовища
    (DASHBOARD_USER / DASHBOARD_PASSWORD) і в цьому файлі не існує. Це
    захист від найприкрішого сценарію: помилка в адмінці або зіпсована
    таблиця не можуть замкнути господаря зовні. Що б тут не сталось,
    вхід власника працює.

ПРАВА ЧИТАЮТЬСЯ НА КОЖЕН ЗАПИТ, а не кладуться в cookie. Інакше забрати в
людини сторінку означало б чекати, поки протухне її cookie, — тридцять
днів. Ціна — зайве читання таблиці; воно кешується на кілька секунд.

Змінні середовища:
    FAQ_SHEET_ID               id таблиці (та сама, що в FAQ, аудиту, демпінгу)
    USERS_SHEET_TAB            вкладка, за замовчуванням "USERS"
    GSC_SERVICE_ACCOUNT_JSON   ключ сервісного акаунта
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).parent
LOCAL_FILE = BASE_DIR / "users_local.json"

SHEET_ID = os.environ.get("FAQ_SHEET_ID", "").strip()
SHEET_TAB = os.environ.get("USERS_SHEET_TAB", "USERS").strip() or "USERS"
KEY_ENV = os.environ.get("GSC_SERVICE_ACCOUNT_JSON", "")
KEY_FILE = BASE_DIR / "gsc_key.json"

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
HEADER = ["login", "name", "hash", "pages", "active", "created_at", "last_login", "note"]

# Скільки секунд тримаємо прочитане. Google Sheets не любить запит на
# кожну картинку, а права, які оновлюються за п'ять секунд, — це все одно
# «миттєво» для людини, яка когось щойно відключила.
CACHE_TTL = 5

PBKDF2_ROUNDS = 200_000
MIN_PASSWORD = 8
LOGIN_RE = re.compile(r"^[A-Za-z0-9._-]{2,40}$")


class StorageError(Exception):
    """Не вдалося записати в таблицю."""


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
_tab_ready = False
_cache = {"at": 0.0, "rows": None}


# ── паролі ────────────────────────────────────────────────────────────────
def hash_password(password):
    """PBKDF2-HMAC-SHA256 із власною сіллю. Формат рядка:
    pbkdf2$<ітерацій>$<сіль>$<хеш>, усе в base64 без набивки."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    b64 = lambda b: base64.b64encode(b).decode().rstrip("=")
    return f"pbkdf2${PBKDF2_ROUNDS}${b64(salt)}${b64(dk)}"


def verify_password(password, stored):
    """Чи підходить пароль. Будь-який збій формату — це «не підходить»,
    а не виняток: зіпсований рядок у таблиці не має валити вхід усім."""
    try:
        algo, rounds, salt_b64, hash_b64 = str(stored).split("$")
        if algo != "pbkdf2":
            return False
        pad = lambda s: s + "=" * (-len(s) % 4)
        salt = base64.b64decode(pad(salt_b64))
        want = base64.b64decode(pad(hash_b64))
        got = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"),
                                  salt, int(rounds))
        return hmac.compare_digest(got, want)
    except Exception:
        return False


def suggest_password(n=10):
    """Пароль, який можна продиктувати голосом: без схожих символів."""
    alphabet = "abcdefghijkmnpqrstuvwxyz23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    return "".join(secrets.choice(alphabet) for _ in range(n))


# ── Google Sheets ─────────────────────────────────────────────────────────
def _credentials_info():
    if KEY_ENV:
        return json.loads(KEY_ENV)
    if KEY_FILE.exists():
        return json.loads(KEY_FILE.read_text(encoding="utf-8"))
    return None


def _get_service():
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


def _ensure_tab(svc):
    global _tab_ready
    if _tab_ready:
        return
    meta = svc.spreadsheets().get(spreadsheetId=SHEET_ID).execute()
    titles = [sh["properties"]["title"] for sh in meta.get("sheets", [])]
    if SHEET_TAB not in titles:
        svc.spreadsheets().batchUpdate(
            spreadsheetId=SHEET_ID,
            body={"requests": [{"addSheet": {"properties": {"title": SHEET_TAB}}}]}).execute()
        svc.spreadsheets().values().update(
            spreadsheetId=SHEET_ID, range=f"{SHEET_TAB}!A1:H1",
            valueInputOption="RAW", body={"values": [HEADER]}).execute()
    _tab_ready = True


def _read_rows(svc):
    _ensure_tab(svc)
    resp = svc.spreadsheets().values().get(
        spreadsheetId=SHEET_ID, range=f"{SHEET_TAB}!A1:H5000").execute()
    return resp.get("values", [])


def _write_all(svc, users):
    _ensure_tab(svc)
    rows = [HEADER] + [[str(u.get(k, "")) for k in HEADER] for u in users]
    svc.spreadsheets().values().clear(
        spreadsheetId=SHEET_ID, range=f"{SHEET_TAB}!A1:H5000", body={}).execute()
    svc.spreadsheets().values().update(
        spreadsheetId=SHEET_ID, range=f"{SHEET_TAB}!A1",
        valueInputOption="RAW", body={"values": rows}).execute()


def _rows_to_users(rows):
    if not rows:
        return []
    first = [str(c).strip() for c in rows[0]] if rows[0] else []
    body = rows[1:] if first[:1] == ["login"] else rows
    out = []
    for r in body:
        r = list(r) + [""] * (len(HEADER) - len(r))
        rec = {k: str(r[i]).strip() for i, k in enumerate(HEADER)}
        if not rec["login"]:
            continue
        out.append(rec)
    return out


# ── локальний запасний файл ───────────────────────────────────────────────
def _local_read():
    if not LOCAL_FILE.exists():
        return []
    try:
        d = json.loads(LOCAL_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, list) else []
    except Exception:
        return []


def _local_write(users):
    tmp = LOCAL_FILE.with_name(LOCAL_FILE.name + ".tmp")
    tmp.write_text(json.dumps(users, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, LOCAL_FILE)


def _load(fresh=False):
    """(список, svc). svc=None — працюємо з локальним файлом."""
    global _service_error
    now = time.time()
    if not fresh and _cache["rows"] is not None and now - _cache["at"] < CACHE_TTL:
        return _cache["rows"], _cache.get("svc")
    svc = _get_service()
    if not svc:
        users = _local_read()
    else:
        try:
            users = _rows_to_users(_read_rows(svc))
        except Exception as e:
            _service_error = _readable(e)
            users, svc = _local_read(), None
    _cache.update({"at": now, "rows": users, "svc": svc})
    return users, svc


def _save(users, svc):
    global _service_error
    try:
        if svc:
            _write_all(svc, users)
        else:
            _local_write(users)
    except Exception as e:
        _service_error = _readable(e)
        raise StorageError(_readable(e)) from e
    _cache.update({"at": time.time(), "rows": users, "svc": svc})


def _invalidate():
    _cache.update({"at": 0.0, "rows": None})


# ── публічне API ──────────────────────────────────────────────────────────
def status():
    svc = _get_service()
    return {
        "storage": "sheet" if svc else "local",
        "detail": _service_error,
        "tab": SHEET_TAB,
        "sheet_url": (f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"
                      if (svc and SHEET_ID) else ""),
    }


def _public(u):
    """Запис без хеша — те, що можна віддати в браузер."""
    return {
        "login": u["login"],
        "name": u.get("name") or u["login"],
        "pages": [p for p in (u.get("pages") or "").split(",") if p.strip()],
        "active": u.get("active", "1") != "0",
        "created_at": u.get("created_at", ""),
        "last_login": u.get("last_login", ""),
        "note": u.get("note", ""),
    }


def list_users():
    users, _ = _load()
    return [_public(u) for u in users]


def find(login):
    users, _ = _load()
    key = (login or "").strip().lower()
    for u in users:
        if u["login"].lower() == key:
            return u
    return None


def authenticate(login, password):
    """Публічний запис або None. Вимкненого не пускаємо."""
    u = find(login)
    if not u or u.get("active", "1") == "0":
        # Порожній хеш усе одно проганяємо через перевірку, щоб відповідь
        # на неіснуючий логін займала стільки ж часу, скільки на існуючий.
        verify_password(password, "pbkdf2$1$AA$AA")
        return None
    if not verify_password(password, u.get("hash", "")):
        return None
    return _public(u)


def note_login(login):
    """Відмітити вхід. Невдача запису не має валити сам вхід."""
    try:
        with _lock:
            users, svc = _load(fresh=True)
            key = (login or "").strip().lower()
            for u in users:
                if u["login"].lower() == key:
                    u["last_login"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                    _save(users, svc)
                    return True
    except Exception:
        pass
    return False


def save_user(login, name="", pages=(), password=None, active=True, note=""):
    """Створити або оновити. password=None — пароль не чіпаємо."""
    login = (login or "").strip()
    if not login:
        raise ValueError("Логін порожній")
    # Саме ASCII. str.isalnum() вважає буквою й кирилицю, тож «оля»
    # проходила перевірку «лише латиниця» — спіймано на тесті.
    if not LOGIN_RE.match(login):
        raise ValueError("Логін: лише латиниця, цифри, крапка, дефіс, підкреслення")
    if password is not None and len(password) < MIN_PASSWORD:
        raise ValueError(f"Пароль коротший за {MIN_PASSWORD} символів")
    with _lock:
        users, svc = _load(fresh=True)
        rec = next((u for u in users if u["login"].lower() == login.lower()), None)
        if rec is None:
            if password is None:
                raise ValueError("Новому користувачу потрібен пароль")
            rec = {"login": login, "hash": "", "created_at": str(datetime.now())[:10]}
            users.append(rec)
        rec["name"] = (name or "").strip() or login
        rec["pages"] = ",".join(sorted({str(p).strip() for p in pages if str(p).strip()}))
        rec["active"] = "1" if active else "0"
        rec["note"] = (note or "").strip()
        if password is not None:
            rec["hash"] = hash_password(password)
        _save(users, svc)
        return _public(rec)


def delete_user(login):
    with _lock:
        users, svc = _load(fresh=True)
        key = (login or "").strip().lower()
        left = [u for u in users if u["login"].lower() != key]
        if len(left) == len(users):
            return False
        _save(left, svc)
        return True


def allowed_pages(login):
    """Які сторінки відкриті цій людині просто зараз.

    Читаємо щоразу (з коротким кешем), а не з cookie: інакше забрати
    доступ означало б чекати тридцять днів.
    """
    u = find(login)
    if not u or u.get("active", "1") == "0":
        return set()
    return {p.strip() for p in (u.get("pages") or "").split(",") if p.strip()}
