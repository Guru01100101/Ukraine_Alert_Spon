# Ukraine_Alert_Spon

Сервіс для автоматичного оповіщення про повітряні тривоги через систему **SPON XC-9000**.
Програма опитує [Ukraine Alert API](https://api.ukrainealarm.com/) і, коли змінюється стан тривоги
у вибраних регіонах, програє відповідний аудіофайл на всіх онлайн-терміналах SPON.

## Як це працює

1. Кожні `CHECK_INTERVAL` секунд (за замовчуванням 30) програма запитує `GET /api/v3/alerts/status`
   і порівнює `lastActionIndex` з попереднім значенням. Якщо нічого не змінилось, регіони не опитуються.
2. Якщо індекс змінився, програма по черзі опитує кожен регіон з `REGION_ID` (`GET /api/v3/alerts/{id}`)
   і визначає його рівень тривоги.
3. **Загальний рівень** — найвищий серед відстежуваних регіонів. Звук програється тільки тоді,
   коли загальний рівень змінюється:

   | Новий рівень | Що програється | Коли |
   |---|---|---|
   | 🟡 Жовта | `FILE_YELLOW` | усі активні тривоги мають рівень `Yellow` |
   | 🔴 Червона | `FILE_RED` | є хоч одна тривога `Red`, або тривога без рівня чи з невідомим рівнем |
   | ✅ Відбій | `FILE_OFF` | активних тривог немає |

4. Для програвання на SPON створюється тимчасова задача (`addtaskinfo.php`) на всіх онлайн-терміналах.
   Програма запускає її, чекає, поки файл дограє, і видаляє задачу.
5. **Червона тривога перебиває** все, що зараз грає і не є червоною (жовту тривогу або відбій):
   задача, що грає, видаляється, і одразу запускається червона. Інші зміни стану ставляться в чергу
   і прозвучать після поточного оголошення. Якщо під час програвання стан змінився кілька разів,
   прозвучить тільки останній.
6. Стан зберігається у `data/alert_state.json`. Після перезапуску програма продовжує з того самого стану
   і повторно нічого не оголошує. Під час **першого** запуску (файлу стану ще немає) одразу
   оголошується поточний рівень.

> Тривоги вищого рівня входять у відповідь для нижчого: якщо відстежувати громаду,
> програма реагуватиме і на тривоги її району та області.

## Вимоги

- Python **3.13+** (або [uv](https://docs.astral.sh/uv/), який сам встановить потрібну версію)
- Доступ в інтернет до `api.ukrainealarm.com` і доступ по HTTP до сервера SPON у локальній мережі
- Токен Ukraine Alert API (видається на [api.ukrainealarm.com](https://api.ukrainealarm.com/))
- Три аудіофайли, **вже завантажені в медіатеку SPON** (див. нижче)

## Встановлення

```bash
git clone https://github.com/Guru01100101/Ukraine_Alert_Spon.git
cd Ukraine_Alert_Spon

# варіант 1: uv
uv sync

# варіант 2: звичайний venv
python3 -m venv .venv
.venv/bin/pip install aiohttp python-dotenv        # Windows: .venv\Scripts\pip install ...
```

## Налаштування

Скопіюйте `.env.example` у `.env` (поруч з `main.py` або з `.exe`) і заповніть:

| Змінна | За замовчуванням | Опис |
|---|---|---|
| `ALERT_TOKEN` | — | **Обов'язково.** Токен Ukraine Alert API |
| `REGION_ID` | `[23]` | JSON-список ID регіонів, напр. `[23,132,1370]`. ID — з `GET /api/v3/regions` |
| `SPON_IP` | — | IP-адреса сервера SPON XC-9000 |
| `SPON_USER` | `admin` | Користувач SPON (від його імені створюються задачі) |
| `FILE_YELLOW` | `YELLOW_ALARM.mp3` | Файл жовтої тривоги |
| `FILE_RED` | `RED_ALARM.mp3` | Файл червоної тривоги |
| `FILE_OFF` | `END_ALARM.mp3` | Файл відбою |
| `CHECK_INTERVAL` | `30` | Інтервал опитування API, секунд |
| `DATA_DIR` | `data` | Папка для файлу стану |
| `LOG_DIR` | `log` | Папка для логів |
| `LOG_MAX_LINES` | `1000` | Після скількох рядків ротувати лог (зберігаються 2 попередні файли) |

Відносні шляхи в `DATA_DIR` і `LOG_DIR` рахуються від папки програми, а не від поточної директорії.
Підтримується `~`.

### Аудіофайли на SPON

Програма **не завантажує** файли на сервер. Завантажте їх вручну через вебінтерфейс SPON
у медіатеку. У `FILE_*` вказується шлях **усередині медіатеки SPON**, наприклад
`Оповіщення/Повітряна_тривога.mp3`. Під час старту програма перевіряє, що всі три файли є на сервері,
і пише в лог помилку, якщо якогось немає.

Якщо SPON не повідомить тривалість файлу, програма чекатиме 15 секунд і лише тоді видалить задачу.

## Перевірка перед запуском

```bash
uv run test_api.py                     # чи працює токен Ukraine Alert API
uv run test_spon.py                    # інтерактивне меню: жовта / червона / відбій / переривання жовтої червоною
```

> `test_spon.py` **справді програє** звук на всіх онлайн-терміналах.

Пункт 4 у `test_spon.py` («жовта → червона») показує, чи замовкає звук на терміналах одразу після
видалення задачі. Від цього залежить, чи працює переривання жовтої тривоги червоною.

## Запуск вручну

```bash
uv run main.py
# або
.venv/bin/python main.py
```

Зупинка — `Ctrl+C`. Поточне оголошення переривається, а задача на SPON видаляється.

## Linux: запуск як служби (systemd)

1. Розмістіть програму, наприклад в `/opt/ukraine-alert-spon`, і створіть для неї окремого користувача:

   ```bash
   sudo useradd --system --home /opt/ukraine-alert-spon --shell /usr/sbin/nologin alertspon
   sudo git clone https://github.com/Guru01100101/Ukraine_Alert_Spon.git /opt/ukraine-alert-spon
   cd /opt/ukraine-alert-spon
   sudo cp .env.example .env && sudo nano .env
   ```

2. Створіть віртуальне середовище, **доступне користувачу служби**.

   Якщо в системі є Python 3.13+:

   ```bash
   sudo python3 -m venv .venv
   sudo .venv/bin/pip install aiohttp python-dotenv
   ```

   Якщо системний Python старіший, скористайтеся uv. Python тоді має лежати не в домашній папці
   адміністратора, інакше служба його не побачить:

   ```bash
   sudo UV_PYTHON_INSTALL_DIR=/opt/uv-python uv sync
   ```

   Наприкінці віддайте папку користувачу служби. Він має право писати в `data/` і `log/`.
   `.env` містить токен, тому закрийте його від інших:

   ```bash
   sudo chown -R alertspon:alertspon /opt/ukraine-alert-spon
   sudo chmod 600 /opt/ukraine-alert-spon/.env
   ```

3. Створіть файл `/etc/systemd/system/ukraine-alert-spon.service`:

   ```ini
   [Unit]
   Description=Ukraine Alert -> SPON XC-9000
   Wants=network-online.target
   After=network-online.target

   [Service]
   Type=simple
   User=alertspon
   WorkingDirectory=/opt/ukraine-alert-spon
   ExecStart=/opt/ukraine-alert-spon/.venv/bin/python main.py
   Environment=PYTHONUNBUFFERED=1
   # SIGINT = як Ctrl+C: програма коректно видаляє поточну задачу на SPON
   KillSignal=SIGINT
   TimeoutStopSec=30
   Restart=always
   RestartSec=10

   [Install]
   WantedBy=multi-user.target
   ```

4. Увімкніть і запустіть:

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now ukraine-alert-spon
   ```

Керування службою:

```bash
systemctl status ukraine-alert-spon          # стан
journalctl -u ukraine-alert-spon -f          # лог у реальному часі
sudo systemctl restart ukraine-alert-spon    # після зміни .env
tail -f /opt/ukraine-alert-spon/log/alert_info.log
```

## Windows: виконуваний файл (.exe)

Зібрати `.exe` можна **тільки на Windows**: PyInstaller не вміє збирати під іншу ОС.

1. Встановіть Python 3.13+ (з [python.org](https://www.python.org/downloads/windows/)) або uv.
2. У папці проєкту виконайте:

   ```powershell
   uv run --with pyinstaller pyinstaller --onefile --name UkraineAlertSpon main.py
   # або без uv:
   py -3.13 -m pip install aiohttp python-dotenv pyinstaller
   py -3.13 -m PyInstaller --onefile --name UkraineAlertSpon main.py
   ```

3. Готовий файл з'явиться в `dist\UkraineAlertSpon.exe`. Скопіюйте його в окрему папку,
   наприклад `C:\UkraineAlertSpon\`, і покладіть **поруч** `.env`:

   ```
   C:\UkraineAlertSpon\
   ├── UkraineAlertSpon.exe
   ├── .env
   ├── data\        ← створиться автоматично
   └── log\         ← створиться автоматично
   ```

4. Запустіть `.exe` вручну й перевірте в консолі та в `log\alert_info.log`, що все працює.

`.exe` шукає `.env`, `data\` і `log\` у своїй папці, незалежно від того, звідки його запустили.
Python на цільовому комп'ютері не потрібен.

> Антивіруси інколи помилково блокують `.exe`, зібрані PyInstaller. Якщо так сталося,
> додайте папку програми у виключення.

### Варіант А: служба Windows (NSSM)

Служба стартує разом із системою, ще до входу користувача, і перезапускається після збою.
`.exe` — звичайна консольна програма, тому зареєструвати її службою допоможе
[NSSM](https://nssm.cc/download). Альтернатива — [WinSW](https://github.com/winsw/winsw).

У PowerShell **від адміністратора** (`nssm.exe` має бути в `PATH` або вкажіть повний шлях):

```powershell
nssm install UkraineAlertSpon "C:\UkraineAlertSpon\UkraineAlertSpon.exe"
nssm set UkraineAlertSpon AppDirectory "C:\UkraineAlertSpon"
nssm set UkraineAlertSpon DisplayName "Ukraine Alert -> SPON"
nssm set UkraineAlertSpon Start SERVICE_DELAYED_AUTO_START   # дочекатися мережі після завантаження
nssm set UkraineAlertSpon AppExit Default Restart
nssm set UkraineAlertSpon AppRestartDelay 10000
nssm set UkraineAlertSpon AppStopMethodConsole 15000         # Ctrl+C і до 15 с на видалення задачі SPON
nssm start UkraineAlertSpon
```

Керування: `nssm status|stop|restart UkraineAlertSpon`, видалення: `nssm remove UkraineAlertSpon confirm`.
Служба працює від імені `LocalSystem`. Логи пишуться в `C:\UkraineAlertSpon\log\`.

### Варіант Б: автозапуск через Планувальник завдань

Цей варіант не потребує сторонніх програм. У командному рядку **від адміністратора**:

```powershell
schtasks /Create /TN "UkraineAlertSpon" /TR "C:\UkraineAlertSpon\UkraineAlertSpon.exe" /SC ONSTART /DELAY 0001:00 /RU SYSTEM /RL HIGHEST
```

Потім відкрийте **Планувальник завдань → UkraineAlertSpon → Властивості → Параметри** і:
- **зніміть** «Зупиняти завдання, якщо воно виконується довше ніж…». За замовчуванням там 3 дні,
  і після цього програма зупиниться;
- увімкніть «У разі збою перезапускати кожні: 1 хв».

Запуск без перезавантаження: `schtasks /Run /TN "UkraineAlertSpon"`.

### Варіант В: папка «Автозавантаження»

Це найпростіший варіант, але програма стартує **лише після входу користувача** у Windows і працює
у видимому вікні консолі. Натисніть `Win+R`, введіть `shell:startup` і створіть у відкритій папці
ярлик на `C:\UkraineAlertSpon\UkraineAlertSpon.exe`. Для сервера оповіщення краще підходять варіанти А чи Б.

## Логи та стан

| Файл | Що містить |
|---|---|
| `log/alert_info.log` | Усі події рівня INFO і вище |
| `log/alert_error.log` | Лише помилки |
| `data/alert_state.json` | Останній `lastActionIndex`, рівні регіонів, загальний рівень |

Кожен лог ротується після `LOG_MAX_LINES` рядків. Попередні файли зберігаються як `.log.1` і `.log.2`.

Щоб «почати з нуля», зупиніть програму і видаліть `data/alert_state.json`.
**Під час наступного запуску одразу прозвучить оголошення поточного стану.**

Старий `alert_state.json` з папки програми автоматично переноситься в `data/`.

## Структура проєкту

| Файл | Призначення |
|---|---|
| `main.py` | Основна програма-монітор |
| `test_api.py` | Перевірка токена й доступу до Ukraine Alert API |
| `test_spon.py` | Ручна перевірка програвання на SPON |
| `ukraine_alert_monitor_tests.py` | Застаріла загальна перевірка: ще не знає про `FILE_YELLOW`/`FILE_RED` і `data/` |
| `API_DOCS/` | OpenAPI-специфікація Ukraine Alert API та приклади curl-запитів до SPON |
| `SkyAlert.py` | **Архів, лише для читання.** Перша версія скрипта; залишена, щоб пояснити, чому з'явився `main.py` |

## Ліцензія

[MIT](LICENSE)
