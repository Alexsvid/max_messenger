# Интеграция `max_messenger` для Home Assistant — дизайн

Статус: фазы 1–2 внедрены (30.12.2026). Фаза 3 (полировка/HACS/QR) не начата.

## Итог фазы 2

- ✅ options flow: мультиселектор «каналы для отслеживания»
- ✅ on_message → событие `max_messenger_message` (chat_id, chat_title,
  message_id, sender, text, time), семантика старого моста: skip own/service/
  textless, вырезание URL, дедуп на окне 10
- ✅ сенсор на канал (state = последнее сообщение + атрибуты)
- ✅ автоматизация озвучки (alert.yaml) переведена с MQTT-топика на событие
- Мост `max_mqtt` демонтирован: MQTT остался только для zigbee2mqtt

## Итог фазы 1

- ✅ config flow: токен → мультиселектор чатов; reauth при отзыве токена
- ✅ NotifyEntity на каждый чат + сервис `max_messenger.send_message`
  (HA 2026: `notify.send_message` принимает только message/title — платформенные
  данные передаются собственным сервисом, образец nfandroidtv)
- ✅ Фото: camera entity / URL / путь; очередь отправки с ретраем
- ✅ Автоматизации HA (репо `Alexsvid/HA`) переведены с Telegram на MAX
- ✅ tools: extract_token.py, smoke_check.py (ловит коллизии атрибутов с базовыми
  классами HA — см. историю с `_reauth_entry_id` и `OptionsFlowResult`)
- Остаётся в Telegram (осознанно): кнопки /SendPhoto и «Открыть» (/open), PDF-счёт
- Мост `max_mqtt` остановлен, его session.db послужил источником токена

## Цель

Заменить уведомления HA → Telegram о событиях (с фото) на отправку в MAX и полностью
вывести MQTT из этой цепочки. Один компонент обслуживает оба направления:

- **исходящее**: `notify.send_message` → pymax → чаты MAX (фото + текст);
- **входящее** (фаза 2): сообщения каналов MAX → события/сенсоры в HA.

Брокер MQTT из системы уходит (остаётся только тому, кому нужен независимо — Frigate и т.п.).

## Проверенные факты о pymax (maxapi-python 2.5.0)

- PyPI-дистрибуция: **`maxapi-python`**, пакет импортируется как **`pymax`**.
- Token-логин без SMS/QR: `ExtraConfig(token=...)`. Есть `interactive=False` (не лезет
  в интерактив) и `relogin` (отключаем: вместо молчащего перелогина — reauth в HA).
- Фото: `Photo(raw=bytes, name="x.jpg")` — из памяти, без временных файлов; также `url=`, `path=`.
- Отправка: `send_message(chat_id, text, attachments=[...], notify=True)`, есть `reply_to`.
- Сессия: SQLite (`session.db`, таблица `sessions`, колонка `token` = PRIMARY KEY),
  `persist_session`/`work_dir`/`store` — есть куда положить хранилище HA.
- Чат-лист: `client.chats` (id, title), `client.me.contact.id` — свой аккаунт
  (диалог «сам с собой» = «Избранное» доступен как обычный чат).

## Принятые решения

| Вопрос | Решение |
|---|---|
| Notify API | Современный **entity-based NotifyEntity** (`notify.send_message` + target), не легаси-сервис |
| Выбор чата в автоматизациях | **Отдельная notify-сущность на каждый чат** (`notify.family_chat`, ...); несколько чатов сразу = несколько entity_id в target |
| Управление списком чатов | Options flow интеграции («Настроить» → мультиселектор чатов) |
| Диалог «сам с собой» | Доступен как обычный чат в селекторе |
| Домен интеграции | `max_messenger` |

## Архитектура

```
                         ┌──────────────── HA Core ────────────────┐
                         │  config entry «MAX Messenger»           │
                         │   ├─ pymax WebClient (websocket)        │
MAX API ◄──── отправка ──┤   │   └─► NotifyEntity × N чатов        │
                         │   └─► события/сенсоры каналов (фаза 2)  │
                         └─────────────────────────────────────────┘
                                    ▲                ▲
                          automation: notify.send_message   event trigger
```

## Структура

```
custom_components/max_messenger/
├── manifest.json        # requirements: ["maxapi-python==2.5.0"], iot_class: cloud_push
├── __init__.py          # setup/unload entry, фоновая задача client.start(),
│                        # менеджер чатов, очередь отправки
├── config_flow.py       # шаг 1: токен → валидация; шаг 2: выбор чатов-получателей
├── options_flow.py      # изменение набора чатов (фаза 2: + каналы отслеживания)
├── notify.py            # NotifyEntity на каждый выбранный чат
├── sensor.py            # (фаза 2) сенсор «последнее сообщение» на канал
├── session_store.py     # расположение session-файла в <config>/max_messenger/
├── strings.json
├── translations/ru.json, en.json
└── hacs.json            # дистрибуция через HACS (custom repository)
```

## Config flow (первый запуск)

1. **Токен** (sensitive-поле). Источник — текущий `session.db` моста:
   `sqlite3 session.db "SELECT token FROM sessions LIMIT 1"` (мини-скрипт в `tools/`).
   QR-авторизация в config flow — stretch-goal фазы 3 (в markdown-описание формы QR
   влезает плохо).
2. Валидация: подключение с `interactive=False`, чтение `client.chats`.
3. **Шаг 2**: мультиселектор чатов-получателей → для каждого создаётся notify-сущность.

## NotifyEntity — контракт

- unique_id: `{entry_id}_notify_{chat_id}`; имя — человекочитаемое название чата
  из MAX (entity_id получается `notify.family_chat` и т.п. автоматически).
- Вызов:

```yaml
action: notify.send_message
target: { entity_id: notify.family_chat }
data:
  title: "Движение во дворе"
  message: "Кто-то у ворот"
  data:
    image: camera.yard                        # entity_id камеры
    # image_url: http://...                   # или внешний URL (Frigate, camera_proxy?token=)
    # image: /config/www/snapshots/yard.jpg   # или локальный путь (is_allowed_path)
    # reply_to: 12345                         # опционально
```

- Разбор `data.image`: начинается с `camera.` / есть в states → `camera.async_get_image()`
  → `Photo(raw=...)`; существует путь → чтение файла (проверить `is_allowed_path`);
  иначе — URL → скачивание через `async_get_clientsession()`.
- `title` + `message` → текст (труncate по лимиту MAX, как сейчас [:255]).
- Один вызов с несколькими entity_id в target — HA сам разложит по сущностям,
  интеграция шлёт в каждый чат отдельно.

## Очередь отправки

Один worker на `asyncio.Queue` внутри entry: загрузка фото занимает секунды,
параллельные upload'ы не должны воевать за websocket; небольшой троттлинг между
сообщениями страхует от rate-limit MAX при шквале событий. Ошибки worker'а не
пропускаются дальше loop'а (try/except на каждую задачу).

## Входящее направление (фаза 2)

- Options flow: мультиселектор каналов для отслеживания.
- `@client.on_message()` → **event `max_messenger_message`** на шину
  (chat_id, title, text, sender, message_id) + фильтрация по выбранным каналам.
  Логика дедупа и вырезания URL из текущего `main.py` переезжает сюда.
- **Сенсор на канал** (`sensor.max_<канал>`): state = последнее сообщение,
  атрибуты: отправитель, время, message_id.

## Сессия и reauth

- Session-файл: `<config>/max_messenger/session.db` (в бэкапах HA).
- `relogin=False`, `interactive=False`: при отзыве токена бросаем
  `ConfigEntryAuthFailed` → HA показывает «Требуется повторная авторизация» →
  reauth flow (повторный ввод токена). Без фоновых интерактивов.

## Риски и обход

| Риск | Обход |
|---|---|
| pymax живёт в процессе HA | Тонкая обёртка (login/send/upload); `interactive=False`; исключения ловятся в worker'е |
| Обновления HA | Классика custom component; pymax пинится точной версией |
| Двойная сессия при миграции | На время перехода **остановить текущий MQTT-мост** — два клиента на один аккаунт конфликтуют |
| Долгий текст | Truncate |
| HAOS-контейнер | pymax — чистый Python (wheels не нужны); исходящий websocket api2.oneme.ru:443 |

## Фазы

1. **MVP** (~300–400 строк, вечер-два): `tools/extract_token.py` → config flow
   (токен + чаты) → NotifyEntity (текст + фото: entity/URL/путь) → очередь.
   Перевести 2–3 ключевые автоматизации, жить параллельно с Telegram.
2. **Входящее**: options flow с каналами, события + сенсоры, демонтаж MQTT-моста.
3. **Полировка**: reauth flow, diagnostics, переводы ru/en, HACS-репозиторий;
   stretch: QR-авторизация в config flow, видео (`Video`).

## Миграция (чек-лист на будущее)

1. Остановить текущий мост (`max_mqtt`).
2. Извлечь токен из `session.db`, вставить в config flow интеграции.
3. Выбрать чаты-получатели → появились notify-сущности.
4. Заменить в автоматизациях `notify.telegram_*` → `notify.send_message` + target.
5. Проверить фото по всем трём источникам (камера/URL/файл).
6. (Фаза 2) Настроить каналы → перенести автоматизации, читавшие
   `homeassistant/messages` → демонтаж MQTT-моста и брокерских топиков.
