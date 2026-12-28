# ZMIST Control

Внутрішній Telegram-бот для редакції каналу «Ми готові. Полтава». Після входу редактор може переглянути графіки відключень на сьогодні й завтра. Розділи загроз і журналу є в меню та ще допрацьовуються.

## Запуск на Windows

Потрібні Python 3.11 або новіший і токен бота від BotFather.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
$env:BOT_TOKEN = Read-Host 'Токен від BotFather' -MaskInput
.\.venv\Scripts\python.exe bot.py run
```

Після першого запуску надішліть боту `/id`. Зупиніть процес, задайте `$env:ZMIST_ADMIN_ID = "ВАШ_ID"` і запустіть знову. У Linux використовуйте `python3 -m venv .venv` і `.venv/bin/python`.

## Доступ і графіки

- Редактор надсилає `/start` і запитує доступ. Адміністратор натискає «Створити код» і передає код редактору в особистому чаті. Код діє 24 години, прив’язаний до Telegram ID і погашається після входу.
- SQLite зберігає список учасників і прив’язки дописів. Файл за замовчуванням міститься в `data/access.sqlite3`. Змінна `ZMIST_DB_PATH` задає інший шлях.
- Модуль графіків знімає готовий блок `#spirale` зі сторінки [Electricity Schedule](https://poe-energy.pages.dev/) через Playwright.
- Для публікації вкажіть канал у `ZMIST_POWER_CHANNEL` та надайте боту права публікувати й редагувати дописи. Спочатку перевірте дію в окремому тестовому каналі. Дату й прив’язку допису можна перевірити в розділі графіків.

## Тести

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

Тести перевіряють одноразовий вхід, стан SQLite після повторного відкриття бази та навігацію меню. Для них не потрібні токен, браузер чи підключення до Telegram.

## Джерела

Для обробників команд і діалогу входу використано документацію aiogram та приклади [echo_bot.py](https://github.com/aiogram/aiogram/blob/dev-3.x/examples/echo_bot.py) і [finite_state_machine.py](https://github.com/aiogram/aiogram/blob/dev-3.x/examples/finite_state_machine.py). Основна логіка проєкту міститься у файлах `bot.py`, `access.py`, `menu.py` та `power.py`.
