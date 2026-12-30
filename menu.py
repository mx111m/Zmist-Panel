from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


HOME = "home"
MENU = "Головне меню ZMIST Control\n\nДоступ підтверджено."
MENU_PREFIX = "menu:"
ACTION_PREFIX = "action:"

# Each page specifies its title, buttons, and parent.
PAGES = {
    HOME: (MENU, (
        ("⚡ Графіки відключень світла", "menu:power"),
        ("🛡 Загрози", "menu:alerts"),
        ("📋 Журнал", "menu:log"),
        ("⚙️ Налаштування", "menu:settings"),
    ), None),
    "settings": ("⚙️ Налаштування", (
        ("Додати адміністратора", "action:access_grant"),
        ("Підключені канали", "menu:power_channels"),
        ("Налаштування графіків", "menu:power_settings"),
    ), HOME),
    "power_channels": ("Підключені канали", (
        ("Підключити канал", "action:power_channel_connect"),
    ), "settings"),
    "power": ("⚡ Графіки відключень світла", (
        ("Актуальний графік", "action:power_current"),
        ("Графік на завтра", "action:power_tomorrow"),
        ("Новий графік", "action:power_new"),
        ("Перевірити зараз", "action:power_check"),
    ), HOME),
    "power_settings": ("⚙️ Налаштування графіків", (
        ("Автооновлення постів", "menu:power_autopost"),
        ("Стан графіків", "action:power_status"),
        ("Увімкнути функцію", "action:power_monitor_on"),
        ("Вимкнути функцію", "action:power_monitor_off"),
        ("Нагадування про старий графік у закріпі", "menu:power_reminder"),
    ), "settings"),
    "power_autopost": ("⚡ Автооновлення прив’язаних постів", (
        ("Увімкнути", "action:power_autopost_on"),
        ("Вимкнути", "action:power_autopost_off"),
    ), "power_settings"),
    "power_reminder": ("🔔 Нагадування про старий графік у закріпі", (
        ("Увімкнути", "action:power_reminder_on"),
        ("Вимкнути", "action:power_reminder_off"),
    ), "power_settings"),
    "alerts": ("🛡 Загрози\n\nДжерело: Повітряні Сили ЗСУ\nРегіон: Полтава й область", (
        ("Останні повідомлення по Полтавщині", "action:alerts_latest"),
        ("Історія повідомлень", "action:alerts_history"),
        ("Перевірити зараз", "action:alerts_check"),
        ("Автопублікація в канал", "menu:alerts_autopost"),
    ), HOME),
    "alerts_autopost": ("🛡 Автопублікація повідомлень про загрози в канал", (
        ("Увімкнути", "action:alerts_autopost_on"),
        ("Вимкнути", "action:alerts_autopost_off"),
    ), "alerts"),
    "log": ("📋 Журнал", (
        ("Останні перевірки", "action:log_checks"),
        ("Помилки", "action:log_errors"),
    ), HOME),
}


def menu_content(page: str) -> tuple[str, InlineKeyboardMarkup]:
    title, buttons, parent = PAGES[page]
    rows = [
        [InlineKeyboardButton(text=label, callback_data=target)]
        for label, target in buttons
    ]
    if parent is not None:
        rows.append([InlineKeyboardButton(text="Назад", callback_data=MENU_PREFIX + parent)])
    return title, InlineKeyboardMarkup(inline_keyboard=rows)

