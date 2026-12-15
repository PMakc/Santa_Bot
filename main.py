#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🎅 VK Бот Тайного Санты (адаптация под VKontakte)
Требует: pip install requests
Запуск:  python vk_santa_bot.py
"""

import json
import logging
import os
import queue
import random
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import uuid4

import requests

# ============================================================================
# КОНСТАНТЫ
# ============================================================================
VK_API_VERSION = "5.199"
VK_API_URL = "https://api.vk.com/method/"
BUDGET_OPTIONS = [500, 750, 1000, 1250, 1500, 2500]
# Bothost предоставляет постоянную папку /app/data через DATA_DIR.
# Локально по умолчанию файлы хранятся рядом со скриптом.
DATA_DIR = os.getenv("DATA_DIR", ".")
os.makedirs(DATA_DIR, exist_ok=True)
DATA_FILE = os.path.join(DATA_DIR, "vk_santa_data.json")
CONFIG_FILE = os.path.join(DATA_DIR, "vk_config.json")

# ============================================================================
# ЛОГИРОВАНИЕ
# ============================================================================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
    handlers=[
        logging.FileHandler(os.path.join(DATA_DIR, "vk_santa_bot.log"), encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)

# ============================================================================
# ЗАГРУЗКА КОНФИГА
# ============================================================================
def load_config() -> Dict[str, Any]:
    """
    На Bothost токен и ID сообщества задаются переменными окружения:
    VK_GROUP_TOKEN и VK_GROUP_ID.
    Для локального запуска поддерживается vk_config.json.
    """
    env_token = os.getenv("VK_GROUP_TOKEN") or os.getenv("VK_TOKEN")
    env_group_id = os.getenv("VK_GROUP_ID")

    if env_token and env_group_id:
        try:
            return {"token": env_token.strip(), "group_id": int(env_group_id)}
        except ValueError as exc:
            raise RuntimeError("VK_GROUP_ID должен быть числом.") from exc

    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if cfg.get("token") and cfg.get("group_id"):
                cfg["token"] = str(cfg["token"]).strip()
                cfg["group_id"] = int(cfg["group_id"])
                return cfg
        except (OSError, ValueError, TypeError) as exc:
            logger.error("Не удалось прочитать %s: %s", CONFIG_FILE, exc)

    if not sys.stdin or not sys.stdin.isatty():
        raise RuntimeError(
            "Не заданы VK_GROUP_TOKEN и VK_GROUP_ID. "
            "Добавьте их в переменные окружения Bothost."
        )

    print("=" * 60)
    print("🎅  VK БОТ ТАЙНОГО САНТЫ — НАСТРОЙКА")
    print("=" * 60)
    print("Токен сообщества: Управление → Работа с API → Создать ключ")
    print("Права: управление сообществом и сообщения.")
    print("ID сообщества: числовой ID без знака минус.")
    token = input("Токен сообщества: ").strip()
    group_id = int(input("ID сообщества: ").strip())
    if not token:
        raise RuntimeError("Токен сообщества не может быть пустым.")
    cfg = {"token": token, "group_id": group_id}
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    print(f"✅ Конфиг сохранён в {CONFIG_FILE}")
    return cfg

CONFIG = load_config()
TOKEN = CONFIG["token"]
GROUP_ID = int(CONFIG["group_id"])
BOT_SCREEN_NAME = None  # узнаем при старте

# ============================================================================
# VK API КЛИЕНТ
# ============================================================================
class VKApi:
    def __init__(self, token: str, group_id: int):
        self.token = token
        self.group_id = group_id
        self.session = requests.Session()

    def call(self, method: str, params: Optional[Dict] = None, timeout: int = 20) -> Any:
        if params is None:
            params = {}
        params["access_token"] = self.token
        params["v"] = VK_API_VERSION
        try:
            r = self.session.post(f"{VK_API_URL}{method}", data=params, timeout=timeout)
            data = r.json()
        except Exception as e:
            logger.error(f"❌ VK {method}: {e}")
            return None
        if "error" in data:
            err = data["error"]
            # Код 9 — слишком часто, надо подождать
            if err.get("error_code") == 9:
                logger.warning(f"⚠️ Flood control, пауза 3с")
                time.sleep(3)
                return self.call(method, params, timeout)
            logger.error(f"❌ VK {method}: {err.get('error_code')} {err.get('error_msg')}")
            return None
        return data.get("response")

    # ---------- Сообщения ----------
    def send_message(
        self,
        peer_id: int,
        message: str,
        keyboard: Optional[Dict] = None,
        attachment: Optional[str] = None,
        reply_to: Optional[int] = None,
        retries: int = 2,
    ) -> Optional[int]:
        params = {
            "peer_id": peer_id,
            "message": message,
            "random_id": random.randint(1, 2**31 - 1),
        }
        if keyboard is not None:
            params["keyboard"] = json.dumps(keyboard, ensure_ascii=False)
        if attachment:
            params["attachment"] = attachment
        if reply_to:
            params["reply_to"] = reply_to
        for attempt in range(retries):
            res = self.call("messages.send", params)
            if res is not None:
                # messages.send возвращает message_id (или список)
                if isinstance(res, list):
                    return res[0] if res else None
                return res
            time.sleep(0.5)
        return None

    def edit_message(
        self,
        peer_id: int,
        cmid: int,
        message: str,
        keyboard: Optional[Dict] = None,
    ) -> bool:
        params = {
            "peer_id": peer_id,
            "conversation_message_id": cmid,
            "message": message,
        }
        if keyboard is not None:
            params["keyboard"] = json.dumps(keyboard, ensure_ascii=False)
        res = self.call("messages.edit", params)
        return res == 1

    def answer_event(
        self,
        event_id: str,
        user_id: int,
        peer_id: int,
        text: Optional[str] = None,
    ) -> bool:
        params = {"event_id": event_id, "user_id": user_id, "peer_id": peer_id}
        if text:
            params["event_data"] = json.dumps(
                {"type": "show_snackbar", "text": text}, ensure_ascii=False
            )
        return self.call("messages.sendMessageEventAnswer", params) is not None

    # ---------- Пользователи / группы ----------
    def users_get(self, user_ids: List[int]) -> List[Dict]:
        return self.call(
            "users.get",
            {"user_ids": ",".join(map(str, user_ids)), "fields": "screen_name,photo_100"},
        ) or []

    def get_group_info(self) -> Optional[Dict]:
        res = self.call("groups.getById", {"group_id": self.group_id})
        if res and res.get("groups"):
            return res["groups"][0]
        return None

    # ---------- LongPoll ----------
    def get_longpoll_server(self) -> Optional[Dict]:
        return self.call("groups.getLongPollServer", {"group_id": self.group_id})


api = VKApi(TOKEN, GROUP_ID)

# ============================================================================
# КЛАВИАТУРЫ VK
# ============================================================================
def btn_text(label: str, color: str = "secondary") -> Dict:
    return {"action": {"type": "text", "label": label}, "color": color}


def btn_cb(label: str, payload: Dict, color: str = "primary") -> Dict:
    return {
        "action": {
            "type": "callback",
            "label": label,
            "payload": json.dumps(payload, ensure_ascii=False),
        },
        "color": color,
    }


def kb_regular(rows: List[List[Dict]], one_time: bool = False) -> Dict:
    return {"one_time": one_time, "buttons": rows}


def kb_inline(rows: List[List[Dict]]) -> Dict:
    return {"inline": True, "buttons": rows}


def kb_main(user_id: int) -> Dict:
    rows = [
        [btn_text("🎯 Создать комнату", "primary"), btn_text("🔍 Присоединиться", "primary")],
    ]
    auto_fix_user_data(user_id)
    room_ids = get_user_rooms(user_id)
    if room_ids:
        cur = user_rooms.get(user_id)
        if not cur or cur not in rooms:
            user_rooms[user_id] = room_ids[0]
            cur = room_ids[0]
            save_data()
        if len(room_ids) == 1:
            r = rooms.get(room_ids[0])
            if r:
                name = r.title[:20] + "…" if len(r.title) > 20 else r.title
                rows.append([btn_text(f"🏠 {name}", "secondary")])
        else:
            rows.append([btn_text("🔄 Сменить комнату", "secondary")])
        r = rooms.get(cur)
        if r and user_id in r.participants:
            if r.admin_id == user_id:
                rows.append([btn_text("🎲 Жеребьевка", "positive"), btn_text("👥 Участники", "secondary")])
                rows.append([btn_text("📨 Пригласить", "secondary"), btn_text("⚙️ Управление", "secondary")])
            rows.append([btn_text("👤 Мой профиль", "secondary")])
            if r.raffle_done:
                p = r.participants.get(user_id)
                if p and p.target_id:
                    rows.append([btn_text("🎁 Мой получатель", "positive")])
            rows.append([btn_text("🚪 Выйти", "negative")])
    return kb_regular(rows)


def kb_back() -> Dict:
    return kb_regular([[btn_text("🔙 Назад", "negative")]])


def kb_budget() -> Dict:
    rows = []
    for i in range(0, len(BUDGET_OPTIONS), 2):
        row = []
        for b in BUDGET_OPTIONS[i : i + 2]:
            row.append(btn_cb(f"{b} руб.", {"cmd": f"budget_{b}"}))
        rows.append(row)
    return kb_inline(rows)


def kb_confirm_create() -> Dict:
    return kb_inline([
        [btn_cb("✅ Создать", {"cmd": "create_confirm"}, "positive")],
        [btn_cb("🔙 Назад", {"cmd": "create_back"}, "negative")],
    ])


def kb_join_decision(room_id: Optional[str] = None) -> Dict:
    return kb_inline([
        [btn_cb("✅ Присоединиться", {"cmd": "join_yes", "room_id": room_id or ""}, "positive")],
        [btn_cb("❌ Отказаться", {"cmd": "join_no"}, "negative")],
    ])


def kb_profile_confirm() -> Dict:
    return kb_inline([
        [btn_cb("✅ Подтвердить", {"cmd": "profile_confirm"}, "positive")],
        [btn_cb("✏️ Редактировать", {"cmd": "profile_edit"}, "secondary")],
        [btn_cb("🔙 Назад", {"cmd": "profile_back"}, "negative")],
    ])


def kb_edit_profile() -> Dict:
    return kb_inline([
        [btn_cb("👤 ФИО", {"cmd": "edit_name"})],
        [btn_cb("🎁 Пожелания", {"cmd": "edit_wish"})],
        [btn_cb("🚫 Анти-пожелания", {"cmd": "edit_anti_wish"})],
        [btn_cb("🔙 Назад", {"cmd": "edit_back"}, "negative")],
    ])


def kb_manage() -> Dict:
    return kb_inline([
        [btn_cb("🗑️ Удалить комнату", {"cmd": "delete_room"}, "negative")],
        [btn_cb("📊 Статистика", {"cmd": "room_stats"})],
        [btn_cb("🔙 Назад", {"cmd": "manage_back"}, "negative")],
    ])


def kb_switch_rooms(user_id: int) -> Dict:
    rows = []
    for rid in get_user_rooms(user_id):
        r = rooms.get(rid)
        if not r:
            continue
        role = "👑" if r.admin_id == user_id else "👤"
        name = r.title[:20] + "…" if len(r.title) > 20 else r.title
        rows.append([btn_cb(f"{role} {name}", {"cmd": "switch", "room_id": rid})])
    rows.append([btn_cb("🔙 Назад", {"cmd": "switch_back"}, "negative")])
    return kb_inline(rows)


# ============================================================================
# ДАННЫЕ
# ============================================================================
class Participant:
    def __init__(self, user_id: int, full_name: str, username: str = ""):
        self.user_id = user_id
        self.full_name = full_name
        self.username = username
        self.wishlist = ""
        self.anti_wishlist = ""
        self.target_id: Optional[int] = None

    def to_dict(self) -> Dict:
        return {
            "user_id": self.user_id,
            "full_name": self.full_name,
            "username": self.username,
            "wishlist": self.wishlist,
            "anti_wishlist": self.anti_wishlist,
            "target_id": self.target_id,
        }

    @classmethod
    def from_dict(cls, d: Dict) -> "Participant":
        p = cls(d["user_id"], d["full_name"], d.get("username", ""))
        p.wishlist = d.get("wishlist", "")
        p.anti_wishlist = d.get("anti_wishlist", "")
        p.target_id = d.get("target_id")
        return p


class Room:
    def __init__(self, room_id: str, title: str, admin_id: int, budget: int, gift_date: str):
        self.room_id = room_id
        self.title = title
        self.admin_id = admin_id
        self.budget = budget
        self.gift_date = gift_date
        self.participants: Dict[int, Participant] = {}
        self.raffle_done = False
        self.is_active = True
        self.join_code = str(uuid4())[:6].upper()

    def to_dict(self) -> Dict:
        return {
            "room_id": self.room_id,
            "title": self.title,
            "admin_id": self.admin_id,
            "budget": self.budget,
            "gift_date": self.gift_date,
            "raffle_done": self.raffle_done,
            "is_active": self.is_active,
            "join_code": self.join_code,
            "participants": {str(k): v.to_dict() for k, v in self.participants.items()},
        }

    @classmethod
    def from_dict(cls, d: Dict) -> "Room":
        r = cls(d["room_id"], d["title"], d["admin_id"], d["budget"], d["gift_date"])
        r.raffle_done = d.get("raffle_done", False)
        r.is_active = d.get("is_active", True)
        r.join_code = d.get("join_code", str(uuid4())[:6].upper())
        r.participants = {
            int(k): Participant.from_dict(v) for k, v in d.get("participants", {}).items()
        }
        return r


# ============================================================================
# ХРАНИЛИЩА
# ============================================================================
rooms: Dict[str, Room] = {}
user_rooms: Dict[int, str] = {}
user_states: Dict[int, Dict] = {}
join_codes: Dict[str, str] = {}
lock = threading.Lock()
update_queue: "queue.Queue[Dict]" = queue.Queue(maxsize=2000)
executor = ThreadPoolExecutor(max_workers=20)

# ============================================================================
# СИГНАЛ ОСТАНОВКИ
# ============================================================================
def on_sigint(sig, frame):
    print("\n🛑 Остановка...")
    save_data()
    print("💾 Данные сохранены")
    os._exit(0)


signal.signal(signal.SIGINT, on_sigint)
signal.signal(signal.SIGTERM, on_sigint)

# ============================================================================
# ПЕРСИСТЕНТНОСТЬ
# ============================================================================
def save_data() -> None:
    with lock:
        try:
            data = {
                "rooms": {k: v.to_dict() for k, v in rooms.items()},
                "user_rooms": {str(k): v for k, v in user_rooms.items()},
            }
            with open(DATA_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"❌ save_data: {e}")


def load_data() -> None:
    global rooms, user_rooms, join_codes
    if not os.path.exists(DATA_FILE):
        return
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        rooms = {k: Room.from_dict(v) for k, v in data.get("rooms", {}).items()}
        user_rooms = {int(k): v for k, v in data.get("user_rooms", {}).items()}
        for rid, r in rooms.items():
            join_codes[r.join_code] = rid
        logger.info(f"✅ Загружено: {len(rooms)} комнат, {len(user_rooms)} пользователей")
    except Exception as e:
        logger.error(f"❌ load_data: {e}")


# ============================================================================
# ВСПОМОГАТЕЛЬНЫЕ
# ============================================================================
def fmt_mention(uid: int, name: str, username: Optional[str] = None) -> str:
    # В VK упоминание в формате [id123|Имя]
    safe = (name or f"id{uid}").replace("[", "(").replace("]", ")")
    return f"[id{uid}|{safe}]"


def is_date_passed(date_str: str) -> bool:
    try:
        d = datetime.strptime(date_str, "%d.%m.%Y").date()
        return datetime.now().date() >= d
    except ValueError:
        return False


def get_user_rooms(uid: int) -> List[str]:
    return [rid for rid, r in rooms.items() if uid in r.participants]


def set_active_room(uid: int, rid: str) -> None:
    user_rooms[uid] = rid
    save_data()


def update_participant_info(uid: int, full_name: str, username: str) -> None:
    for r in rooms.values():
        if uid in r.participants:
            p = r.participants[uid]
            p.full_name = full_name or p.full_name
            if username:
                p.username = username


def user_display_name(uid: int) -> str:
    try:
        users = api.users_get([uid])
        if users:
            u = users[0]
            return f"{u.get('first_name', '')} {u.get('last_name', '')}".strip() or f"id{uid}"
    except Exception:
        pass
    return f"id{uid}"


def auto_fix_user_data(uid: int) -> bool:
    room_ids = get_user_rooms(uid)
    if not room_ids:
        if uid in user_rooms:
            del user_rooms[uid]
            return True
        return False
    cur = user_rooms.get(uid)
    if not cur or cur not in rooms or uid not in rooms[cur].participants:
        user_rooms[uid] = room_ids[0]
        user_states.setdefault(uid, {"state": "main_menu"})
        save_data()
        return True
    return False


def check_and_fix_data() -> int:
    logger.info("🔍 Проверка целостности данных...")
    fixed = 0
    # user_rooms на несуществующие комнаты
    for uid, rid in list(user_rooms.items()):
        if rid not in rooms:
            del user_rooms[uid]
            fixed += 1
    # восстановить активные комнаты
    for rid, r in rooms.items():
        for uid in r.participants:
            if uid not in user_rooms:
                user_rooms[uid] = rid
                fixed += 1
    # join_codes
    for code, rid in list(join_codes.items()):
        if rid not in rooms:
            del join_codes[code]
            fixed += 1
    for rid, r in rooms.items():
        if r.join_code not in join_codes:
            join_codes[r.join_code] = rid
            fixed += 1
    if fixed:
        save_data()
    logger.info(f"✅ Исправлено: {fixed}" if fixed else "✅ Данные в порядке")
    return fixed


# ============================================================================
# ОТПРАВКА / РЕДАКТИРОВАНИЕ С ФОЛЛБЭКОМ
# ============================================================================
def send(peer_id: int, text: str, keyboard: Optional[Dict] = None) -> Optional[int]:
    return api.send_message(peer_id, text, keyboard=keyboard)


def edit_or_send(peer_id: int, cmid: Optional[int], text: str, keyboard: Optional[Dict] = None) -> None:
    if cmid:
        try:
            if api.edit_message(peer_id, cmid, text, keyboard=keyboard):
                return
        except Exception as e:
            logger.debug(f"edit fallback: {e}")
    send(peer_id, text, keyboard=keyboard)


# ============================================================================
# ОБРАБОТЧИКИ СОСТОЯНИЙ
# ============================================================================
def handle_start(peer_id: int, user_id: int, text: str = "") -> None:
    auto_fix_user_data(user_id)
    user_states[user_id] = {"state": "main_menu"}
    send(
        peer_id,
        "🎅 Привет! Я бот для организации Тайного Санты!\n"
        "Создайте комнату или присоединитесь к существующей.",
        keyboard=kb_main(user_id),
    )


def show_room_info(peer_id: int, user_id: int, room: Room) -> None:
    role = "👑 Организатор" if room.admin_id == user_id else "👤 Участник"
    admin = room.participants.get(room.admin_id)
    admin_mention = fmt_mention(
        room.admin_id,
        admin.full_name if admin else "Неизвестно",
        admin.username if admin else None,
    )
    send(
        peer_id,
        f"🏠 Информация о комнате:\n\n"
        f"Название: {room.title}\n"
        f"Роль: {role}\n"
        f"💰 Бюджет: {room.budget} руб.\n"
        f"📅 Дата: {room.gift_date}\n"
        f"👥 Участников: {len(room.participants)}\n"
        f"🎲 Жеребьевка: {'✅' if room.raffle_done else '❌'}\n"
        f"🔑 Код для друзей: {room.join_code}\n\n"
        f"Организатор: {admin_mention}",
    )


def show_profile_confirmation(peer_id: int, user_id: int, name: str, wish: str, anti_wish: str) -> None:
    user_states[user_id] = {
        "state": "joining_profile_confirm",
        "name": name,
        "wish": wish,
        "anti_wish": anti_wish,
        "room_id": user_states.get(user_id, {}).get("room_id"),
        "is_admin": user_states.get(user_id, {}).get("is_admin", False),
    }
    send(
        peer_id,
        f"👤 Ваш профиль:\n\n"
        f"ФИО: {name}\n"
        f"🎁 Хочу: {wish or 'Не указано'}\n"
        f"🚫 Не хочу: {anti_wish or 'Не указано'}\n\n"
        f"Всё верно?",
        keyboard=kb_profile_confirm(),
    )


def show_room_confirmation(peer_id: int, user_id: int) -> None:
    st = user_states.get(user_id, {})
    send(
        peer_id,
        f"🔍 Проверьте настройки комнаты:\n\n"
        f"🏠 Название: {st.get('title', '—')}\n"
        f"💰 Бюджет: {st.get('budget', 0)} руб.\n"
        f"📅 Дата: {st.get('date', '—')}\n\n"
        f"Всё верно?",
        keyboard=kb_confirm_create(),
    )


# ============================================================================
# ОСНОВНОЙ ОБРАБОТЧИК ТЕКСТА
# ============================================================================
def handle_text(peer_id: int, user_id: int, text: str, cmid: Optional[int] = None) -> None:
    text = (text or "").strip()

    # авто-фикс
    if auto_fix_user_data(user_id):
        logger.info(f"🔧 Восстановлены данные пользователя {user_id}")

    if text.lower() in ("/start", "начать", "start", "/fixme", "🔄 восстановить мои данные"):
        if text.lower() == "/fixme":
            auto_fix_user_data(user_id)
            send(peer_id, "✅ Данные проверены/восстановлены.", keyboard=kb_main(user_id))
        else:
            handle_start(peer_id, user_id, text)
        return

    state = user_states.get(user_id, {}).get("state", "main_menu")
    st = user_states.get(user_id, {})

    # ---------- Главное меню ----------
    if state == "main_menu":
        if text == "🎯 Создать комнату":
            user_states[user_id] = {"state": "creating_room", "step": "title"}
            send(peer_id, "🏠 Как назовем комнату?", keyboard=kb_back())
        elif text == "🔍 Присоединиться":
            user_states[user_id] = {"state": "joining_by_code", "step": "enter_code"}
            send(peer_id, "🔢 Введите код комнаты для присоединения:", keyboard=kb_back())
        elif text == "🔙 Назад":
            send(peer_id, "Главное меню:", keyboard=kb_main(user_id))
        elif text.startswith("🏠 "):
            rid = user_rooms.get(user_id)
            r = rooms.get(rid)
            if r:
                show_room_info(peer_id, user_id, r)
            else:
                send(peer_id, "❌ Вы не состоите в комнате")
        elif text == "🔄 Сменить комнату":
            handle_switch_room(peer_id, user_id)
        elif text == "🎲 Жеребьевка":
            handle_raffle(peer_id, user_id)
        elif text == "👥 Участники":
            handle_show_participants(peer_id, user_id)
        elif text == "📨 Пригласить":
            handle_invite(peer_id, user_id)
        elif text == "⚙️ Управление":
            handle_manage(peer_id, user_id)
        elif text == "👤 Мой профиль":
            handle_show_profile(peer_id, user_id)
        elif text == "🎁 Мой получатель":
            handle_show_recipient(peer_id, user_id)
        elif text == "🚪 Выйти":
            handle_leave(peer_id, user_id)
        else:
            send(peer_id, "Используйте кнопки меню.", keyboard=kb_main(user_id))

    # ---------- Создание комнаты ----------
    elif state == "creating_room":
        if text == "🔙 Назад":
            user_states[user_id] = {"state": "main_menu"}
            send(peer_id, "✅ Создание отменено", keyboard=kb_main(user_id))
            return
        step = st.get("step")
        if step == "title":
            if text:
                user_states[user_id] = {"state": "creating_room", "step": "budget", "title": text}
                send(peer_id, "💰 Выберите бюджет:", keyboard=kb_budget())
            else:
                send(peer_id, "❌ Название не может быть пустым.")
        elif step == "date":
            try:
                datetime.strptime(text, "%d.%m.%Y")
                user_states[user_id]["date"] = text
                show_room_confirmation(peer_id, user_id)
            except ValueError:
                send(peer_id, "❌ Формат: ДД.ММ.ГГГГ")

    # ---------- Присоединение по коду ----------
    elif state == "joining_by_code":
        if text == "🔙 Назад":
            user_states[user_id] = {"state": "main_menu"}
            send(peer_id, "✅ Присоединение отменено", keyboard=kb_main(user_id))
            return
        step = st.get("step")
        if step == "enter_code":
            code = text.upper()
            rid = join_codes.get(code)
            if not rid or rid not in rooms:
                send(peer_id, "❌ Неверный код комнаты.")
                return
            r = rooms[rid]
            if is_date_passed(r.gift_date):
                send(peer_id, f"❌ Дата обмена ({r.gift_date}) уже наступила.")
                return
            if user_id in r.participants:
                send(peer_id, f"🎅 Вы уже участник комнаты «{r.title}»!")
                set_active_room(user_id, rid)
                send(peer_id, "Главное меню:", keyboard=kb_main(user_id))
                return
            user_states[user_id] = {"state": "joining_room", "room_id": rid}
            send(
                peer_id,
                f"🎅 Найдена комната!\n\n"
                f"Название: {r.title}\n"
                f"Бюджет: {r.budget} руб.\n"
                f"Дата: {r.gift_date}\n"
                f"Участников: {len(r.participants)}\n\n"
                f"Хотите присоединиться?",
                keyboard=kb_join_decision(rid),
            )

    # ---------- Заполнение профиля при вступлении ----------
    elif state == "joining_profile":
        if text == "🔙 Назад":
            if st.get("is_admin") and st.get("room_id") in rooms:
                rid = st["room_id"]
                room = rooms.get(rid)
                if room and room.admin_id == user_id and not room.participants:
                    rooms.pop(rid, None)
                    join_codes.pop(room.join_code, None)
                    save_data()
            user_states[user_id] = {"state": "main_menu"}
            send(peer_id, "✅ Регистрация отменена", keyboard=kb_main(user_id))
            return
        step = st.get("step")
        if step == "name":
            if not text:
                send(peer_id, "❌ ФИО не может быть пустым.")
                return
            user_states[user_id] = {
                "state": "joining_profile",
                "step": "wish",
                "name": text,
                "room_id": st.get("room_id"),
                "is_admin": st.get("is_admin", False),
            }
            send(peer_id, "🎁 Что хотите получить? (можно пропустить)", keyboard=kb_back())
        elif step == "wish":
            user_states[user_id] = {
                "state": "joining_profile",
                "step": "anti_wish",
                "name": st.get("name"),
                "wish": text,
                "room_id": st.get("room_id"),
                "is_admin": st.get("is_admin", False),
            }
            send(peer_id, "🚫 Что точно НЕ хотите? (можно пропустить)", keyboard=kb_back())
        elif step == "anti_wish":
            show_profile_confirmation(
                peer_id, user_id, st.get("name", ""), st.get("wish", ""), text
            )

    # ---------- Редактирование профиля ----------
    elif state == "editing_profile":
        if text == "🔙 Назад":
            user_states[user_id] = {"state": "main_menu"}
            send(peer_id, "✅ Редактирование отменено", keyboard=kb_main(user_id))
            return
        field = st.get("editing_field")
        rid = user_rooms.get(user_id)
        r = rooms.get(rid) if rid else None
        if not r:
            send(peer_id, "❌ Комната не найдена")
            user_states[user_id] = {"state": "main_menu"}
            return
        p = r.participants.get(user_id)
        if not p or r.raffle_done:
            send(peer_id, "❌ Редактирование недоступно.")
            user_states[user_id] = {"state": "main_menu"}
            return
        if field == "name":
            p.full_name = text
        elif field == "wish":
            p.wishlist = text
        elif field == "anti_wish":
            p.anti_wishlist = text
        save_data()
        send(peer_id, "✅ Обновлено!")
        user_states[user_id] = {"state": "main_menu"}
        handle_show_profile(peer_id, user_id)


# ============================================================================
# ОБРАБОТЧИК CALLBACK (message_event)
# ============================================================================
def handle_callback(peer_id: int, user_id: int, cmid: Optional[int], payload: Dict, event_id: str) -> None:
    cmd = payload.get("cmd", "")

    # отвечаем на callback сразу
    api.answer_event(event_id, user_id, peer_id)

    auto_fix_user_data(user_id)
    st = user_states.get(user_id, {})

    try:
        # ---- бюджет ----
        if cmd.startswith("budget_"):
            try:
                budget = int(cmd.split("_")[1])
            except (ValueError, IndexError):
                return
            user_states[user_id] = {
                "state": "creating_room",
                "step": "date",
                "title": st.get("title", ""),
                "budget": budget,
            }
            edit_or_send(
                peer_id, cmid,
                f"💰 Бюджет: {budget} руб.\n\n📅 Введите дату (ДД.ММ.ГГГГ):",
                keyboard=kb_back(),
            )

        # ---- подтверждение создания ----
        elif cmd == "create_back":
            user_states[user_id] = {"state": "creating_room", "step": "title"}
            edit_or_send(peer_id, cmid, "🏠 Как назовем комнату?", keyboard=kb_back())

        elif cmd == "create_confirm":
            create_room_final(peer_id, user_id, cmid)

        # ---- решение о вступлении ----
        elif cmd == "join_no":
            user_states[user_id] = {"state": "main_menu"}
            edit_or_send(peer_id, cmid, "✅ Присоединение отменено.")
            send(peer_id, "Главное меню:", keyboard=kb_main(user_id))

        elif cmd == "join_yes":
            rid = payload.get("room_id") or st.get("room_id")
            r = rooms.get(rid) if rid else None
            if not r:
                edit_or_send(peer_id, cmid, "❌ Комната не найдена")
                user_states[user_id] = {"state": "main_menu"}
                return
            if is_date_passed(r.gift_date):
                edit_or_send(peer_id, cmid, f"❌ Дата обмена ({r.gift_date}) наступила.")
                user_states[user_id] = {"state": "main_menu"}
                return
            if user_id in r.participants:
                edit_or_send(peer_id, cmid, "❌ Вы уже участник.")
                user_states[user_id] = {"state": "main_menu"}
                return
            user_states[user_id] = {
                "state": "joining_profile",
                "step": "name",
                "room_id": rid,
                "is_admin": False,
            }
            send(peer_id, f"👤 Регистрация в комнате «{r.title}».\nВведите ваше ФИО:", keyboard=kb_back())

        # ---- подтверждение профиля ----
        elif cmd == "profile_confirm":
            join_room_final(peer_id, user_id, cmid)

        elif cmd == "profile_back":
            if st.get("is_admin") and st.get("room_id") in rooms:
                rid = st["room_id"]
                room = rooms.get(rid)
                if room and room.admin_id == user_id and not room.participants:
                    rooms.pop(rid, None)
                    join_codes.pop(room.join_code, None)
                    save_data()
            user_states[user_id] = {"state": "main_menu"}
            send(peer_id, "✅ Регистрация отменена", keyboard=kb_main(user_id))

        elif cmd == "profile_edit":
            user_states[user_id] = {
                "state": "joining_profile",
                "step": "name",
                "room_id": st.get("room_id"),
                "is_admin": st.get("is_admin", False),
            }
            send(peer_id, "👤 Введите ФИО заново:", keyboard=kb_back())

        # ---- редактирование полей ----
        elif cmd.startswith("edit_"):
            if cmd == "edit_back":
                user_states[user_id] = {"state": "main_menu"}
                send(peer_id, "Главное меню:", keyboard=kb_main(user_id))
            else:
                field = cmd[5:]
                user_states[user_id] = {"state": "editing_profile", "editing_field": field}
                names = {"name": "ФИО", "wish": "пожелания", "anti_wish": "анти-пожелания"}
                send(
                    peer_id,
                    f"✏️ Отправьте новое значение ({names.get(field, field)}):",
                    keyboard=kb_back(),
                )

        # ---- смена комнаты ----
        elif cmd == "switch":
            rid = payload.get("room_id")
            if rid in rooms:
                set_active_room(user_id, rid)
                edit_or_send(peer_id, cmid, f"✅ Активная комната: {rooms[rid].title}")
                send(peer_id, "Главное меню:", keyboard=kb_main(user_id))
            else:
                edit_or_send(peer_id, cmid, "❌ Комната не найдена")

        elif cmd == "switch_back":
            edit_or_send(peer_id, cmid, "Главное меню:")
            send(peer_id, "Выберите действие:", keyboard=kb_main(user_id))

        # ---- управление ----
        elif cmd == "delete_room":
            handle_delete_room(peer_id, user_id, cmid)
        elif cmd == "room_stats":
            handle_room_stats(peer_id, user_id, cmid)
        elif cmd == "manage_back":
            edit_or_send(peer_id, cmid, "Главное меню:")
            send(peer_id, "Выберите действие:", keyboard=kb_main(user_id))

    except Exception as e:
        logger.error(f"❌ handle_callback: {e}", exc_info=True)


# ============================================================================
# ФИНАЛИЗАЦИЯ КОМНАТ
# ============================================================================
def create_room_final(peer_id: int, user_id: int, cmid: Optional[int]) -> None:
    st = user_states.get(user_id, {})
    title, budget, date = st.get("title"), st.get("budget"), st.get("date")
    if not all([title, budget, date]):
        edit_or_send(peer_id, cmid, "❌ Не все данные заполнены.")
        user_states[user_id] = {"state": "main_menu"}
        return
    rid = str(uuid4())[:8]
    r = Room(rid, title, user_id, budget, date)
    rooms[rid] = r
    join_codes[r.join_code] = rid
    user_states[user_id] = {
        "state": "joining_profile",
        "step": "name",
        "room_id": rid,
        "is_admin": True,
    }
    save_data()
    edit_or_send(
        peer_id, cmid,
        f"🎉 Комната создана!\n\n"
        f"🏠 {title}\n💰 {budget} руб.\n📅 {date}\n\n"
        f"Заполните свой профиль:",
    )
    send(peer_id, "👤 Введите ваше ФИО:", keyboard=kb_back())


def join_room_final(peer_id: int, user_id: int, cmid: Optional[int]) -> None:
    st = user_states.get(user_id, {})
    rid = st.get("room_id")
    if not rid or rid not in rooms:
        edit_or_send(peer_id, cmid, "❌ Комната не найдена")
        user_states[user_id] = {"state": "main_menu"}
        return
    r = rooms[rid]
    name = st.get("name")
    if not name:
        edit_or_send(peer_id, cmid, "❌ ФИО не указано")
        user_states[user_id] = {"state": "main_menu"}
        return
    p = Participant(user_id, name)
    p.wishlist = st.get("wish", "")
    p.anti_wishlist = st.get("anti_wish", "")
    r.participants[user_id] = p
    user_rooms[user_id] = rid
    user_states[user_id] = {"state": "main_menu"}
    save_data()
    is_admin = st.get("is_admin", False)
    edit_or_send(
        peer_id, cmid,
        "✅ Профиль сохранён! Комната готова." if is_admin
        else f'🎄 Вы присоединились к комнате "{r.title}"!',
    )
    if not is_admin and r.admin_id != user_id:
        try:
            mention = fmt_mention(user_id, name)
            send(
                r.admin_id,
                f"🎉 Новый участник!\n{mention} присоединился к «{r.title}».\n"
                f"Всего: {len(r.participants)}",
            )
        except Exception as e:
            logger.error(f"❌ уведомление админа: {e}")
    send(peer_id, "Главное меню:", keyboard=kb_main(user_id))


# ============================================================================
# ПРОЧИЕ КОМАНДЫ
# ============================================================================
def handle_show_profile(peer_id: int, user_id: int) -> None:
    rid = user_rooms.get(user_id)
    if not rid or rid not in rooms:
        send(peer_id, "❌ Вы не в комнате.")
        return
    r = rooms[rid]
    p = r.participants.get(user_id)
    if not p:
        send(peer_id, "❌ Профиль не найден.")
        return
    txt = (
        f"👤 Ваш профиль:\n\n"
        f"ФИО: {p.full_name}\n"
        f"🎁 Хочу: {p.wishlist or '—'}\n"
        f"🚫 Не хочу: {p.anti_wishlist or '—'}\n\n"
        f"Комната: {r.title}"
    )
    if not r.raffle_done:
        send(peer_id, txt, keyboard=kb_edit_profile())
    else:
        send(peer_id, txt + "\n\n❌ Редактирование после жеребьёвки недоступно")


def handle_manage(peer_id: int, user_id: int) -> None:
    rid = user_rooms.get(user_id)
    if not rid or rid not in rooms:
        send(peer_id, "❌ Вы не в комнате.")
        return
    r = rooms[rid]
    if r.admin_id != user_id:
        send(peer_id, "❌ Только организатор.")
        return
    send(
        peer_id,
        f"⚙️ Управление: {r.title}\n\n"
        f"Участников: {len(r.participants)}\n"
        f"Жеребьёвка: {'✅' if r.raffle_done else '❌'}",
        keyboard=kb_manage(),
    )


def handle_delete_room(peer_id: int, user_id: int, cmid: Optional[int]) -> None:
    rid = user_rooms.get(user_id)
    if not rid or rid not in rooms:
        edit_or_send(peer_id, cmid, "❌ Комната не найдена")
        return
    r = rooms[rid]
    if r.admin_id != user_id:
        edit_or_send(peer_id, cmid, "❌ Только организатор.")
        return
    for p in list(r.participants.keys()):
        if p != user_id:
            try:
                send(p, f'❌ Комната "{r.title}" удалена.')
            except Exception:
                pass
    del rooms[rid]
    join_codes.pop(r.join_code, None)
    for uid in [u for u, x in user_rooms.items() if x == rid]:
        del user_rooms[uid]
    save_data()
    edit_or_send(peer_id, cmid, f'🗑️ Комната "{r.title}" удалена.')
    send(peer_id, "Главное меню:", keyboard=kb_main(user_id))


def handle_room_stats(peer_id: int, user_id: int, cmid: Optional[int]) -> None:
    rid = user_rooms.get(user_id)
    if not rid or rid not in rooms:
        edit_or_send(peer_id, cmid, "❌ Комната не найдена")
        return
    r = rooms[rid]
    admin = r.participants.get(r.admin_id)
    admin_mention = fmt_mention(
        r.admin_id, admin.full_name if admin else "?", admin.username if admin else None
    )
    edit_or_send(
        peer_id, cmid,
        f"📊 {r.title}\n\n"
        f"👥 Участников: {len(r.participants)}\n"
        f"💰 Бюджет: {r.budget} руб.\n"
        f"📅 Дата: {r.gift_date}\n"
        f"🎲 Жеребьёвка: {'✅' if r.raffle_done else '❌'}\n"
        f"🔑 Код: {r.join_code}\n\n"
        f"Организатор: {admin_mention}",
    )


def handle_switch_room(peer_id: int, user_id: int) -> None:
    rids = get_user_rooms(user_id)
    if len(rids) <= 1:
        send(peer_id, "❌ Вы состоите только в одной комнате.")
        return
    send(peer_id, "🔄 Выберите комнату:", keyboard=kb_switch_rooms(user_id))


def handle_invite(peer_id: int, user_id: int) -> None:
    rid = user_rooms.get(user_id)
    if not rid or rid not in rooms:
        send(peer_id, "❌ Вы не в комнате.")
        return
    r = rooms[rid]
    link = f"https://vk.me/{BOT_SCREEN_NAME}" if BOT_SCREEN_NAME else "https://vk.com/your_community"
    send(
        peer_id,
        f'📨 Приглашение в комнату "{r.title}":\n\n'
        f"🔗 Напишите боту: {link}\n"
        f"🔑 Код комнаты: {r.join_code}\n\n"
        f"👥 Участников: {len(r.participants)}",
    )


def handle_raffle(peer_id: int, user_id: int) -> None:
    rid = user_rooms.get(user_id)
    if not rid or rid not in rooms:
        send(peer_id, "❌ Вы не в комнате.")
        return
    r = rooms[rid]
    if r.admin_id != user_id:
        send(peer_id, "❌ Только организатор.")
        return
    if r.raffle_done:
        send(peer_id, "❌ Жеребьёвка уже проведена.")
        return
    if len(r.participants) < 2:
        send(peer_id, "❌ Нужно минимум 2 участника.")
        return

    pids = list(r.participants.keys())
    targets = pids.copy()
    random.shuffle(targets)
    # исключить самоподарки
    for i in range(len(pids)):
        if pids[i] == targets[i]:
            j = (i + 1) % len(pids)
            targets[i], targets[j] = targets[j], targets[i]
    for i, pid in enumerate(pids):
        r.participants[pid].target_id = targets[i]
    r.raffle_done = True
    save_data()
    logger.info(f"🎲 Жеребьёвка: {r.title} / {len(pids)} участников")

    def notify(pid: int) -> bool:
        try:
            p = r.participants[pid]
            if not p.target_id:
                return False
            t = r.participants[p.target_id]
            mention = fmt_mention(t.user_id, t.full_name, t.username)
            text = (
                f"🎉 Жеребьёвка проведена!\n\n"
                f"🎁 Ваш получатель: {mention}\n\n"
                f"🎁 Пожелания: {t.wishlist or '—'}\n"
                f"🚫 Не дарить: {t.anti_wishlist or '—'}\n\n"
                f"💰 Бюджет: {r.budget} руб.\nУдачи! 🎄"
            )
            return send(pid, text, keyboard=kb_main(pid)) is not None
        except Exception as e:
            logger.error(f"❌ notify {pid}: {e}")
            return False

    futures = [executor.submit(notify, pid) for pid in pids]
    ok = sum(1 for f in futures if f.result(timeout=15))
    send(peer_id, f"✅ Жеребьёвка проведена! Уведомления: {ok}/{len(pids)}")
    # обновим клавиатуры (на случай, если кто-то был в другом меню)
    time.sleep(0.5)
    for pid in pids:
        try:
            send(pid, "Меню обновлено — жеребьёвка завершена.", keyboard=kb_main(pid))
        except Exception:
            pass


def handle_show_participants(peer_id: int, user_id: int) -> None:
    rid = user_rooms.get(user_id)
    if not rid or rid not in rooms:
        send(peer_id, "❌ Вы не в комнате.")
        return
    r = rooms[rid]
    lines = []
    for p in r.participants.values():
        role = "👑" if p.user_id == r.admin_id else "👤"
        lines.append(f"{role} {fmt_mention(p.user_id, p.full_name, p.username)}")
    send(peer_id, f'👥 Участники "{r.title}":\n\n' + "\n".join(lines) + f"\n\nВсего: {len(r.participants)}")


def handle_show_recipient(peer_id: int, user_id: int) -> None:
    rid = user_rooms.get(user_id)
    if not rid or rid not in rooms:
        send(peer_id, "❌ Вы не в комнате.")
        return
    r = rooms[rid]
    if not r.raffle_done:
        send(peer_id, "❌ Жеребьёвка ещё не проводилась.")
        return
    p = r.participants.get(user_id)
    if not p or not p.target_id:
        send(peer_id, "❌ Информация о получателе не найдена.")
        return
    t = r.participants[p.target_id]
    mention = fmt_mention(t.user_id, t.full_name, t.username)
    send(
        peer_id,
        f"🎁 Ваш получатель: {mention}\n\n"
        f"🎁 Пожелания: {t.wishlist or '—'}\n"
        f"🚫 Не дарить: {t.anti_wishlist or '—'}\n\n"
        f"💰 Бюджет: {r.budget} руб.\nУдачи! 🎄",
    )


def handle_leave(peer_id: int, user_id: int) -> None:
    rid = user_rooms.get(user_id)
    if not rid or rid not in rooms:
        send(peer_id, "❌ Вы не в комнате.")
        return
    r = rooms[rid]
    if r.raffle_done:
        send(peer_id, "❌ После жеребьёвки выйти из комнаты нельзя: это нарушит распределение подарков.")
        return
    if r.admin_id == user_id:
        send(peer_id, "❌ Организатор не может выйти. Используйте удаление комнаты.")
        return
    del r.participants[user_id]
    del user_rooms[user_id]
    user_states[user_id] = {"state": "main_menu"}
    save_data()
    send(peer_id, "👋 Вы вышли из комнаты.", keyboard=kb_main(user_id))


# ============================================================================
# РАЗБОР ВХОДЯЩИХ СОБЫТИЙ
# ============================================================================
def process_update(update: Dict) -> None:
    utype = update.get("type")
    obj = update.get("object", {})

    if utype == "message_new":
        msg = obj.get("message", {})
        user_id = msg.get("from_id")
        peer_id = msg.get("peer_id")
        text = msg.get("text", "").strip()
        cmid = msg.get("conversation_message_id")

        if not user_id or not peer_id:
            return

        # работаем только в ЛС
        if peer_id != user_id:
            send(
                peer_id,
                f"Пожалуйста, напишите мне в личные сообщения: https://vk.me/{BOT_SCREEN_NAME}"
                if BOT_SCREEN_NAME else "Пожалуйста, напишите мне в личные сообщения.",
            )
            return

        handle_text(peer_id, user_id, text, cmid)

    elif utype == "message_event":
        user_id = obj.get("user_id")
        peer_id = obj.get("peer_id")
        event_id = obj.get("event_id")
        cmid = obj.get("conversation_message_id")
        raw = obj.get("payload", "{}")
        if isinstance(raw, dict):
            payload = raw
        else:
            try:
                payload = json.loads(raw)
            except (ValueError, TypeError):
                payload = {}

        if peer_id != user_id:
            api.answer_event(event_id, user_id, peer_id, "Работаю только в ЛС")
            return

        handle_callback(peer_id, user_id, cmid, payload, event_id)

    elif utype == "message_allow":
        # пользователь разрешил сообщения — покажем меню
        uid = obj.get("user_id")
        if uid:
            send(uid, "🎅 Добро пожаловать! Отправьте /start или напишите любое сообщение.")


def worker() -> None:
    while True:
        try:
            upd = update_queue.get(timeout=1)
            if upd is None:
                return
            try:
                process_update(upd)
            except Exception as e:
                logger.error(f"❌ process_update: {e}", exc_info=True)
            update_queue.task_done()
        except queue.Empty:
            continue
        except Exception as e:
            logger.error(f"❌ worker: {e}")


# ============================================================================
# LONGPOLL
# ============================================================================
def longpoll_loop(api: VKApi, q: "queue.Queue[Dict]") -> None:
    lp: Optional[Dict] = None
    while True:
        try:
            if lp is None:
                lp = api.get_longpoll_server()
                if not lp:
                    logger.error("❌ Не удалось получить LongPoll сервер, жду 5с")
                    time.sleep(5)
                    continue

            url = lp["server"]
            params = {
                "act": "a_check",
                "key": lp["key"],
                "ts": lp["ts"],
                "wait": 25,
                "mode": 2,        # получать события с payload (callback-кнопки)
                "version": 3,
            }
            r = requests.get(url, params=params, timeout=40)
            data = r.json()

            if "failed" in data:
                lp = None
                logger.warning(f"⚠️ LongPoll failed: {data['failed']}, переподключаюсь")
                continue

            lp["ts"] = data["ts"]
            for upd in data.get("updates", []):
                try:
                    q.put(upd, timeout=1)
                except queue.Full:
                    logger.warning("⚠️ Очередь обновлений переполнена")
        except requests.exceptions.Timeout:
            continue
        except Exception as e:
            logger.error(f"❌ longpoll: {e}")
            time.sleep(3)
            lp = None


# ============================================================================
# MAIN
# ============================================================================
def main() -> None:
    global BOT_SCREEN_NAME

    print("=" * 60)
    print("🎅 VK БОТ ТАЙНОГО САНТЫ")
    print("=" * 60)

    # проверка токена
    info = api.get_group_info()
    if not info:
        logger.error("❌ Неверный токен или ID сообщества!")
        logger.error("Убедитесь, что:")
        logger.error("  1. Токен получен в Управление → Работа с API")
        logger.error("  2. Права: 'Управление сообществом' + 'Сообщения'")
        logger.error("  3. Включён LongPoll API и подписки (message_new, message_event)")
        sys.exit(1)

    BOT_SCREEN_NAME = info.get("screen_name") or f"club{GROUP_ID}"
    logger.info(f"✅ Бот: «{info.get('name', '?')}» (@{BOT_SCREEN_NAME})")

    load_data()
    check_and_fix_data()

    print(f"📊 Комнат: {len(rooms)}  |  Пользователей: {len(user_rooms)}")
    print("📝 Логи: vk_santa_bot.log")
    print("🛑 Ctrl+C — остановка")
    print("⏳ LongPoll запущен...")

    # Один последовательный обработчик: состояния диалога и комнаты
    # хранятся в памяти, поэтому параллельная обработка сообщений может
    # нарушить порядок шагов регистрации/создания комнаты.
    threading.Thread(target=worker, daemon=True).start()

    # LongPoll
    longpoll_loop(api, update_queue)


if __name__ == "__main__":
    main()