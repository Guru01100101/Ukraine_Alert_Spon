import logging
import os
import sys
import json
import asyncio
import aiohttp
from datetime import datetime
from typing import Dict, Optional, Set
from dotenv import load_dotenv
from pathlib import Path
from logging.handlers import RotatingFileHandler


# Завантаження змінних оточення з .env файлу
# Папка програми: поруч зі скриптом, а для зібраного .exe (PyInstaller) — поруч з .exe
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
env_path = BASE_DIR / ".env"
if env_path.exists():
    load_dotenv(dotenv_path=env_path)
else:
    logging.warning("⚠️ .env файл не знайдено, використовуються значення за замовчуванням.")
    print("Щоб створити .env файл, скопіюйте .env.example і налаштуйте змінні.")

ALERT_TOKEN = os.getenv("ALERT_TOKEN")
REGION_IDS = json.loads(os.getenv("REGION_ID", "[23]"))
SPON_IP = os.getenv("SPON_IP")
SPON_USER = os.getenv("SPON_USER", "admin")
SPON_PASSWORD = os.getenv("SPON_PASSWORD", "admin")  # Наразі не використовується
FILE_YELLOW = os.getenv("FILE_YELLOW", "YELLOW_ALARM.mp3")
FILE_RED = os.getenv("FILE_RED", "RED_ALARM.mp3")
FILE_OFF = os.getenv("FILE_OFF", "END_ALARM.mp3")
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "30"))
LOG_MAX_LINES = int(os.getenv("LOG_MAX_LINES") or "1000")
LOG_BACKUP_COUNT = 2

# Тривалість (сек), яка використовується, якщо SPON не повернув тривалість файлу
FALLBACK_AUDIO_DURATION = 15

# Рівні тривоги (від нижчого до вищого)
LEVEL_NONE, LEVEL_YELLOW, LEVEL_RED = "none", "yellow", "red"
LEVEL_RANK = {LEVEL_NONE: 0, LEVEL_YELLOW: 1, LEVEL_RED: 2}
LEVEL_TEXT = {LEVEL_NONE: "✅ Спокійно", LEVEL_YELLOW: "🟡 ЖОВТА тривога", LEVEL_RED: "🔴 ЧЕРВОНА тривога"}
# Що програвати при переході на рівень: (файл, назва для задачі/логів)
ANNOUNCEMENTS = {
    LEVEL_YELLOW: (FILE_YELLOW, "Жовта тривога"),
    LEVEL_RED: (FILE_RED, "Червона тривога"),
    LEVEL_NONE: (FILE_OFF, "Відбій"),
}

ALERT_API_URL = "https://api.ukrainealarm.com/api/v3"
SPON_BASE_URL = f"http://{SPON_IP}"


def _resolve_path(value: Optional[str], default: str) -> Path:
    """Порожнє значення -> default. Відносний шлях рахується від папки скрипта, ~ розгортається."""
    p = Path(value or default).expanduser()
    return p if p.is_absolute() else BASE_DIR / p


DATA_DIR = _resolve_path(os.getenv("DATA_DIR"), "data")
LOG_DIR = _resolve_path(os.getenv("LOG_DIR"), "log")
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)

STATE_FILE = DATA_DIR / "alert_state.json"
LOG_FILE_INFO = LOG_DIR / "alert_info.log"
LOG_FILE_ERROR = LOG_DIR / "alert_error.log"


class LineRotatingFileHandler(RotatingFileHandler):
    """Ротація лог-файлу після досягнення max_lines рядків (max_lines <= 0 — без ротації)."""

    def __init__(self, filename, max_lines: int, backupCount: int = 0, encoding: Optional[str] = None):
        super().__init__(filename, maxBytes=0, backupCount=backupCount, encoding=encoding)
        self.max_lines = max_lines
        self._lines = self._count_existing_lines()

    def _count_existing_lines(self) -> int:
        try:
            with open(self.baseFilename, "rb") as f:
                return sum(1 for _ in f)
        except FileNotFoundError:
            return 0

    def shouldRollover(self, record) -> bool:
        return self.max_lines > 0 and self._lines >= self.max_lines

    def doRollover(self):
        super().doRollover()
        self._lines = 0

    def emit(self, record):
        super().emit(record)
        self._lines += self.format(record).count("\n") + 1


# --- Налаштування логування ---
logger = logging.getLogger()
logger.setLevel(logging.INFO)
log_formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%d.%m.%Y %H:%M:%S")

# Файл для INFO+ рівня
info_handler = LineRotatingFileHandler(LOG_FILE_INFO, max_lines=LOG_MAX_LINES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8")
info_handler.setLevel(logging.INFO)
info_handler.setFormatter(log_formatter)

# Файл для ERROR+ рівня
error_handler = LineRotatingFileHandler(LOG_FILE_ERROR, max_lines=LOG_MAX_LINES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8")
error_handler.setLevel(logging.ERROR)
error_handler.setFormatter(log_formatter)

# Консоль для INFO+ рівня
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(log_formatter)

logger.addHandler(info_handler)
logger.addHandler(error_handler)
logger.addHandler(console_handler)


def _migrate_legacy_state():
    """Переносить alert_state.json зі старого розташування (папка скрипта / поточна директорія) у DATA_DIR."""
    if STATE_FILE.exists():
        return
    for legacy in (BASE_DIR / "alert_state.json", Path.cwd() / "alert_state.json"):
        if legacy.exists() and legacy.resolve() != STATE_FILE.resolve():
            legacy.replace(STATE_FILE)
            logging.info(f"📦 Файл стану перенесено: {legacy} → {STATE_FILE}")
            return


_migrate_legacy_state()
# -----------------------------


class AlertMonitor:
    def __init__(self):
        if not ALERT_TOKEN or ALERT_TOKEN == "your_token_here":
            logging.critical("❌ ALERT_TOKEN не встановлено в .env файлі")
            raise ValueError("ALERT_TOKEN must be set in .env file")

        self.alert_headers = {"Authorization": ALERT_TOKEN}
        self.state = self._load_state()
        self.session: Optional[aiohttp.ClientSession] = None
        self.uploaded_files: Set[str] = set()

        # Фоновий програвач оголошень (див. announce / _player)
        self._player_task: Optional[asyncio.Task] = None
        self._pending_level: Optional[str] = None
        self._playing_level: Optional[str] = None
        self._wake = asyncio.Event()
        self._interrupt = asyncio.Event()
        self._stopping = False

    def _load_state(self) -> Dict:
        if STATE_FILE.exists():
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as f:
                    state = json.load(f)
                    # Міграція зі старого формату (main_trigger: bool) — рівень невідомий, тож вважаємо червоним
                    legacy_trigger = state.pop("main_trigger", False)
                    if state.get("alert_level") not in LEVEL_RANK:
                        state["alert_level"] = LEVEL_RED if legacy_trigger else LEVEL_NONE
                    return self._sync_regions(state)
            except Exception as e:
                logging.warning(f"⚠️ Помилка читання файлу стану: {e}. Ініціалізація нового стану.")
                # print(f"⚠️ Помилка читання файлу стану: {e}.")
        return {
            "last_action_index": 0,
            "regions": {str(region_id): self._new_region_state() for region_id in REGION_IDS},
            "first_run": True,
            "alert_level": LEVEL_NONE
        }

    @staticmethod
    def _new_region_state() -> Dict:
        return {"alert_status": False, "alert_level": LEVEL_NONE, "last_update": None, "active_task_id": None}

    def _sync_regions(self, state: Dict) -> Dict:
        """Узгоджує регіони у збереженому стані зі списком REGION_ID з .env."""
        regions = state.setdefault("regions", {})
        wanted = {str(r) for r in REGION_IDS}
        for rid in sorted(wanted - regions.keys()):
            regions[rid] = self._new_region_state()
            logging.info(f"➕ Додано новий регіон {rid} у стан")
        for rid in sorted(regions.keys() - wanted):
            del regions[rid]
            logging.info(f"➖ Регіон {rid} прибрано зі стану")
        for region in regions.values():
            if region.get("alert_level") not in LEVEL_RANK:
                # старий формат стану: рівня не було, вважаємо тривогу червоною
                region["alert_level"] = LEVEL_RED if region.get("alert_status") else LEVEL_NONE
        return state

    @staticmethod
    def _alerts_level(active_alerts: Optional[list]) -> str:
        """Рівень тривоги регіону за activeAlerts: червона, якщо є хоч одна червона;
        жовта — якщо всі тривоги жовті. Тривога без рівня або з невідомим рівнем вважається червоною."""
        level = LEVEL_NONE
        for alert in active_alerts or []:
            levels = {str(x.get("alertLevel", "")).lower() for x in (alert.get("activeAlertLevels") or [])}
            alert_level = LEVEL_YELLOW if levels == {LEVEL_YELLOW} else LEVEL_RED
            if LEVEL_RANK[alert_level] > LEVEL_RANK[level]:
                level = alert_level
        return level

    def _save_state(self):
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(self.state, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logging.error(f"❌ Помилка збереження файлу стану: {e}")

    async def _get_session(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession()
        return self.session

    def _format_spon_data(self, payload: Dict) -> Dict:
        return {f"jsondata[{k}]": str(v) for k, v in payload.items()}

    async def _spon_request(self, endpoint: str, payload: Dict) -> Optional[Dict]:
        try:
            session = await self._get_session()
            url = f"{SPON_BASE_URL}{endpoint}"
            data = self._format_spon_data(payload)
            async with session.post(url, data=data) as response:
                response.raise_for_status()
                text_response = await response.text()
                return json.loads(text_response)
        except Exception as e:
            logging.error(f"❌ Помилка запиту до {endpoint}: {e}")
            # print(f"❌ Помилка запиту до {endpoint}: {e}")
            return None

    async def check_alerts_status(self) -> Optional[int]:
        try:
            session = await self._get_session()
            url = f"{ALERT_API_URL}/alerts/status"
            async with session.get(url, headers=self.alert_headers) as response:
                if response.status == 401:
                    logging.error("❌ Помилка авторизації (401): перевірте токен ALERT_TOKEN у .env файлі")
                    # print("❌ Помилка авторизації (401): перевірте токен ALERT_TOKEN у .env файлі")
                    return None
                elif response.status == 429:
                    logging.error("⚠️ Перевищено ліміт запитів (429): зачекайте")
                    # print("⚠️ Перевищено ліміт запитів (429): зачекайте")
                    return None
                elif response.status != 200:
                    logging.error(f"❌ HTTP помилка {response.status} при перевірці статусу тривог")
                    # print(f"❌ HTTP помилка {response.status} при перевірці статусу тривог")
                    return None
                response.raise_for_status()
                result = await response.json()
                if not isinstance(result, dict):
                    logging.warning(f"❌ Очікувався об'єкт, отримано {type(result)}")
                    # print(f"❌ Очікувався об'єкт, отримано {type(result)}")
                    return None
                last_action_index = result.get("lastActionIndex")
                if last_action_index is None:
                    logging.warning("⚠️ Відсутнє поле lastActionIndex у відповіді API")
                    # print("⚠️ Відсутнє поле lastActionIndex у відповіді API")
                    return None
                # print(f"[{datetime.now():%H:%M:%S}] 🔔 lastActionIndex: {last_action_index}")
                return last_action_index
        except Exception as e:
            logging.error(f"❌ Помилка мережі при перевірці статусу тривог: {e}")
            # print(f"❌ Помилка мережі при перевірці статусу тривог: {e}")
            return None

    async def check_file_exists_on_server(self, filepath: str) -> bool:
        if filepath in self.uploaded_files:
            return True
        directory, filename = os.path.split(filepath)
        payload = {"pageIndex":0, "pageCount":100, "filter":"", "subPath":directory}
        result = await self._spon_request("/php/getmediadata.php", payload)
        if result and int(result.get("res",0)) == 1 and int(result.get("total",0)) > 0:
            for row in result.get("rows", []):
                if row.get("name") == filename:
                    self.uploaded_files.add(filepath)
                    return True
        logging.error(f"❌ Файл '{filepath}' не знайдено на сервері SPON.")
        return False

    async def ensure_file_on_server(self, filename: str) -> bool:
        if await self.check_file_exists_on_server(filename):
            logging.info(f"✓ Файл '{filename}' вже є на сервері.")
            # print(f"✓ Файл '{filename}' вже є на сервері.")
            return True
        logging.error(f"❌ Файл '{filename}' не знайдено на сервері. Завантаження файлів виконується вручну.")
        # print(f"❌ Файл '{filename}' не знайдено на сервері. Завантаження файлів виконується вручну.")
        return False

    async def get_file_duration(self, filepath: str) -> str:
        directory, filename = os.path.split(filepath)
        payload = {"pageIndex":0, "pageCount":100, "filter":"", "subPath":directory}
        result = await self._spon_request("/php/getmediadata.php", payload)
        if result and int(result.get("res",0)) == 1:
            for media in result.get("rows", []):
                if media.get("name") == filename:
                    return media.get("durations", "00:00:00")
        logging.warning(f"⚠️ Не вдалося отримати тривалість файлу '{filepath}'")
        return "00:00:00"

    def durations_to_seconds(self, duration_str: str) -> int:
        try:
            h, m, s = map(int, str(duration_str).split(":"))
            total = h*3600 + m*60 + s
        except (ValueError, TypeError):
            total = 0
        if total <= 0:
            logging.warning(f"⚠️ Невідома тривалість файлу ('{duration_str}'), використовується {FALLBACK_AUDIO_DURATION} с")
            total = FALLBACK_AUDIO_DURATION
        return total + 1

    async def get_online_terminals(self) -> list:
        payload = {
            "pageIndex":0, "pageCount":100, "groupName":"*", "showType":1,
            "user": SPON_USER, "simple": 1
        }
        result = await self._spon_request("/php/getzoneterminaldata.php", payload)
        if result and int(result.get("res",0)) == 1:
            terminals = result.get("rows", [])
            return [t["id"] for t in terminals if t.get("state","0") == "0"]
        logging.warning("⚠️ Не вдалося отримати список онлайн терміналів")
        return []

    async def run_task(self, audio_file: str, region_name: str = "",
                       interrupt: Optional[asyncio.Event] = None) -> Optional[str]:
        """Створює задачу SPON, запускає її, чекає завершення програвання і видаляє задачу.
        Якщо передано interrupt і його встановлено — очікування переривається і задача видаляється одразу."""
        if not await self.ensure_file_on_server(audio_file):
            logging.error(f"❌ Неможливо створити задачу - файл {audio_file} недоступний.")
            # print(f"❌ Неможливо створити задачу - файл {audio_file} недоступний.")
            return None

        task_name = f"AutoAlert_{region_name}_{datetime.now():%H%M%S}"
        terminals = await self.get_online_terminals()
        terminals_str = "<".join(terminals) if terminals else "1"

        if interrupt and interrupt.is_set():
            logging.info(f"⏭️ [{region_name}] скасовано ще до створення задачі")
            return None

        task_data = {
            "taskname": task_name,
            "isdisable": "0",
            "level": "15",
            "creator": SPON_USER,
            "triggers": "",
            "commands": f"3*0*0*0*{audio_file}*{terminals_str}*0*0",
            "dirname": ""
        }
        create_result = await self._spon_request("/php/addtaskinfo.php", task_data)

        if not (create_result and create_result.get("res") == '1'):
            logging.error(f"❌ Не вдалося створити задачу: {create_result}")
            # print(f"❌ Не вдалося створити задачу: {create_result}")
            return None

        task_id = create_result.get("taskId")
        if not task_id:
            logging.error(f"❌ Сервер не повернув taskId: {create_result}")
            # print(f"❌ Сервер не повернув taskId: {create_result}")
            return None

        run_payload = {"taskCommand": "runtaskinfo", "taskId": task_id}
        run_result = await self._spon_request("/php/exetaskcmd.php", run_payload)
        if run_result and (run_result.get("res") == '1' or run_result.get("res") == 1):
            logging.info(f"✅ Задача [{region_name}] створена, запущена (ID: {task_id[:8]}...)")
            # print(f"✅ Задача [{region_name}] створена, запущена (ID: {task_id[:8]}...)")
            duration_str = await self.get_file_duration(audio_file)
            duration_sec = self.durations_to_seconds(duration_str)
            logging.info(f"⏳ Очікуємо завершення задачі {duration_sec + 1} секунд")
            # print(f"⏳ Очікуємо завершення задачі {duration_sec + 1} секунд")
            if interrupt is None:
                await asyncio.sleep(duration_sec + 1)
            else:
                try:
                    await asyncio.wait_for(interrupt.wait(), timeout=duration_sec + 1)
                    logging.info(f"⏹️ [{region_name}] перервано до завершення, зупиняємо задачу")
                except asyncio.TimeoutError:
                    pass
        else:
            logging.warning(f"⚠️ Задача створена (ID: {task_id[:8]}...), але не запущена: {run_result}")
            # print(f"⚠️ Задача створена (ID: {task_id[:8]}...), але не запущена: {run_result}")

        # Видаляємо таску завжди
        del_payload = {"taskCommand": "deltaskinfo", "taskId": task_id}
        del_result = await self._spon_request("/php/exetaskcmd.php", del_payload)
        if del_result and str(del_result.get("res")) == "1":
            logging.info(f"🗑️ Задача [{region_name}] видалена (ID: {task_id[:8]}...)")
            # print(f"🗑️ Задача [{region_name}] видалена (ID: {task_id[:8]}...)")
        else:
            logging.warning(f"⚠️ Не вдалося видалити задачу: {del_result}")
            # print(f"⚠️ Не вдалося видалити задачу: {del_result}")

        return task_id

    def announce(self, level: str):
        """Ставить у чергу оголошення для рівня. Діє правило «останній стан перемагає»:
        якщо щось грає, нове оголошення прозвучить після нього. Червона тривога перебиває
        все, що грає зараз і не є червоною (жовту тривогу або відбій)."""
        self._pending_level = level
        if level == LEVEL_RED and self._playing_level not in (None, LEVEL_RED):
            logging.info(f"⚡ Червона тривога перебиває: {ANNOUNCEMENTS[self._playing_level][1]}")
            self._interrupt.set()
        self._wake.set()

    async def _player(self):
        while not self._stopping:
            await self._wake.wait()
            self._wake.clear()
            level, self._pending_level = self._pending_level, None
            if level is None or self._stopping:
                continue
            audio_file, label = ANNOUNCEMENTS[level]
            self._interrupt.clear()
            self._playing_level = level
            try:
                await self.run_task(audio_file, label, interrupt=self._interrupt)
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.exception(f"❌ Помилка під час програвання: {label}")
            finally:
                self._playing_level = None

    def _start_player(self):
        if self._player_task is None or self._player_task.done():
            self._stopping = False
            self._player_task = asyncio.create_task(self._player())

    async def _stop_player(self, timeout: float = 15):
        """Зупиняє програвач: перериває поточне оголошення і чекає, поки задачу SPON буде видалено."""
        if self._player_task is None or self._player_task.done():
            return
        self._stopping = True
        self._pending_level = None
        self._interrupt.set()
        self._wake.set()
        try:
            await asyncio.wait_for(self._player_task, timeout=timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self._player_task.cancel()

    async def handle_region_alert(self, region_data: Dict):
        region_id_str = str(region_data["region_id"])
        self.state["regions"].setdefault(region_id_str, self._new_region_state()).update({
            "alert_status": region_data["has_alert"],
            "last_update": region_data["last_update"],
            "active_task_id": None
        })

    async def check_region_status(self, region_id: int, retry_count: int = 0) -> Optional[Dict]:
        max_retries = 3
        retry_delay = 30  # seconds
        try:
            session = await self._get_session()
            url = f"{ALERT_API_URL}/alerts/{region_id}"
            async with session.get(url, headers=self.alert_headers) as response:
                if response.status == 401 or response.status == 429:
                    if retry_count < max_retries:
                        await asyncio.sleep(retry_delay)
                        return await self.check_region_status(region_id, retry_count + 1)
                    else:
                        logging.error(f"❌ Регіон {region_id}: вичерпано кількість спроб через помилку {response.status}")
                        # print(f"❌ Регіон {region_id}: вичерпано кількість спроб")
                        return None
                elif response.status == 404:
                    logging.error(f"⚠️ Регіон {region_id} не знайдено (404)")
                    # print(f"⚠️ Регіон {region_id} не знайдено (404)")
                    return None
                elif response.status != 200:
                    logging.error(f"❌ HTTP помилка {response.status} для регіону {region_id}")
                    # print(f"❌ HTTP помилка {response.status} для регіону {region_id}")
                    return None

                response.raise_for_status()
                data = await response.json()
                if not isinstance(data, list) or len(data) == 0:
                    logging.error(f"❌ Неочікуваний формат даних для регіону {region_id}")
                    # print(f"❌ Неочікуваний формат даних для регіону {region_id}")
                    return None

                region_data = data[0]
                alert_level = self._alerts_level(region_data.get("activeAlerts"))
                logging.info(f"{LEVEL_TEXT[alert_level]} — {region_data.get('regionName', 'Невідомо')}")

                return {
                    "region_id": region_id,
                    "region_name": region_data.get("regionName", "Невідомо"),
                    "has_alert": alert_level != LEVEL_NONE,
                    "alert_level": alert_level,
                    "last_update": region_data.get("lastUpdate"),
                    "active_alerts": region_data.get("activeAlerts", [])
                }

        except Exception as e:
            logging.error(f"❌ Помилка при отриманні статусу регіону {region_id}: {e}")
            # print(f"❌ Помилка при отриманні статусу регіону {region_id}: {e}")
            return None

    async def check_all_regions(self) -> bool:
        logging.info(f"🔍 Перевірка статусу регіонів ({datetime.now():%H:%M:%S}):")
        changes_detected = False

        for i, region_id in enumerate(REGION_IDS):
            if i > 0:
                await asyncio.sleep(2)
            result = await self.check_region_status(region_id)
            if result is None:
                # Регіон не відповів — лишаємо його попередній рівень у стані
                continue
            region_id_str = str(region_id)
            region_state = self.state["regions"].setdefault(region_id_str, self._new_region_state())
            old_level = region_state.get("alert_level", LEVEL_NONE)

            if self.state["first_run"] is False and old_level != result["alert_level"]:
                changes_detected = True
                logging.info(f"🔔 ЗМІНА СТАТУСУ: Region {region_id} {result['region_name']}")
                logging.info(f"   Статус: {LEVEL_TEXT[old_level]} → {LEVEL_TEXT[result['alert_level']]}")
                logging.info(f"   Оновлено: {result['last_update']}")
            elif self.state["first_run"]:
                # На першому запуску не тригерити зміни статусу
                logging.info(f"🔔 Перший запуск: оновлення статусу регіону {region_id} {result['region_name']}")

            region_state.update({
                "alert_status": result["has_alert"],
                "alert_level": result["alert_level"],
                "last_update": result["last_update"],
                "active_task_id": None
            })

        # Загальний рівень — найвищий серед відстежуваних регіонів
        previous_level = self.state.get("alert_level", LEVEL_NONE)
        new_level = max(
            (r.get("alert_level", LEVEL_NONE) for r in self.state["regions"].values()),
            key=LEVEL_RANK.__getitem__, default=LEVEL_NONE,
        )
        self.state["alert_level"] = new_level

        if previous_level != new_level:
            logging.info(f"🔄 Загальний рівень тривоги: {LEVEL_TEXT[previous_level]} → {LEVEL_TEXT[new_level]}")

        return changes_detected

    async def monitor_loop(self):
        logging.info("🚀 Запуск моніторингу повітряних тривог...")
        logging.info(f"📍 Відстежувані регіони: {REGION_IDS}")
        logging.info("ℹ️ Запити до API виконуються послідовно з затримкою для уникнення rate limiting")

        try:
            for filename in [FILE_YELLOW, FILE_RED, FILE_OFF]:
                await self.ensure_file_on_server(filename)
            logging.info("✅ Перевірка файлів завершена")

            self._start_player()
            last_level = self.state.get("alert_level", LEVEL_NONE)

            if self.state["first_run"]:
                # Перший запуск: оновлюємо статус і оголошуємо поточний рівень
                await self.check_all_regions()
                last_level = self.state.get("alert_level", LEVEL_NONE)
                logging.info(f"🚀 Перший запуск: поточний рівень — {LEVEL_TEXT[last_level]}")
                self.announce(last_level)
                self.state["first_run"] = False
                self._save_state()

            while True:
                current_action_index = await self.check_alerts_status()
                if current_action_index is None:
                    await asyncio.sleep(10)
                    continue

                if current_action_index != self.state.get("last_action_index", 0):
                    logging.info(f"🔔 Виявлено зміну статусу тривог (index: {self.state.get('last_action_index', 0)} → {current_action_index})")
                    changes = await self.check_all_regions()
                    if changes:
                        logging.info(f"✅ Зміни оброблено у {STATE_FILE}")

                    self.state["last_action_index"] = current_action_index
                    self._save_state()

                    new_level = self.state.get("alert_level", LEVEL_NONE)
                    if new_level != last_level:
                        logging.info(f"📢 Оголошення: {ANNOUNCEMENTS[new_level][1]}")
                        self.announce(new_level)
                        last_level = new_level
                else:
                    print(f"[{datetime.now():%H:%M:%S}] ⏳ Моніторинг... (без змін, index: {current_action_index})", end="\r")

                await asyncio.sleep(CHECK_INTERVAL)
        except asyncio.CancelledError:
            logging.info("⛔ Моніторинг скасовано")
        except KeyboardInterrupt:
            logging.info("⛔ Зупинка моніторингу користувачем")
        finally:
            await self._stop_player()
            if self.session and not self.session.closed:
                await self.session.close()
            logging.info("👋 Моніторинг завершено")

async def main():
    monitor = AlertMonitor()
    await monitor.monitor_loop()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("⛔ Програма завершена користувачем.")
        # print("\nПрограма завершена користувачем.")
