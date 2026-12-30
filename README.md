# ZMIST Control

Внутрішній Telegram-бот для редакції каналу «Ми готові. Полтава». Після входу редактор може переглянути графіки відключень на сьогодні й завтра. Розділи загроз і журналу є в меню та ще допрацьовуються.

## Запуск на Windows

Потрібні Python 3.11 або новіший і токен бота від BotFather. У файлі `.env` поруч із `bot.py` заповніть два рядки. Кілька ID можна розділити комою.

```dotenv
BOT_TOKEN=
ZMIST_ADMIN_IDS=
```

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe bot.py run
```

Якщо не знаєте свого Telegram ID, запустіть бота з токеном, надішліть йому `/id`, впишіть число в `.env` і перезапустіть. Файл `.env` містить токен і виключений із Git. У Linux використовуйте `python3 -m venv .venv` і `.venv/bin/python`.

## Доступ і графіки

- У головне меню входять лише ID з `.env`. Кнопка «Налаштування → Додати адміністратора» записує ID у той самий файл. Щоб додати за ніком, людина має спочатку надіслати боту `/start`.
- У «Налаштування → Підключені канали» показано канал графіків. Для підключення додайте бота в канал з правом публікації й редагування дописів, після чого скористайтесь кнопкою «Підключити канал».
- Модуль графіків отримує готовий блок `#spirale` зі сторінки [Electricity Schedule](https://poe-energy.pages.dev/) через Playwright. SQLite зберігає налаштування, версії графіків і прив’язки дописів. Змінна `ZMIST_DB_PATH` може задати іншу базу.

## Тести

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

Тести перевіряють доступ за ID, запис адміністратора в .env, вибір каналу, перемикачі та публікацію графіків через імітований Telegram API. Для них не потрібні токен, браузер чи підключення до Telegram.

## Джерела

Для обробників команд і діалогу входу використано документацію aiogram та приклади [echo_bot.py](https://github.com/aiogram/aiogram/blob/dev-3.x/examples/echo_bot.py) і [finite_state_machine.py](https://github.com/aiogram/aiogram/blob/dev-3.x/examples/finite_state_machine.py). Основна логіка проєкту міститься у файлах `bot.py`, `access.py`, `menu.py` та `power.py`.
