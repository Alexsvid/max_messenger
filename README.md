# MAX Messenger для Home Assistant

Кастомная интеграция: уведомления Home Assistant напрямую в мессенджер MAX —
текст и фото, **без MQTT**. Обратное направление (сообщения каналов MAX → события
в HA) планируется в фазе 2.

## Как это работает

Интеграция держит внутри HA постоянное подключение к MAX (библиотека
[pymax](https://pypi.org/project/maxapi-python/), неофициальная). Для каждого
выбранного при настройке чата создаётся своя notify-сущность:

```yaml
action: notify.send_message
target:
  entity_id: notify.family_chat
data:
  title: "Движение во дворе"
  message: "Кто-то у ворот"
  data:
    image: camera.yard
```

## Установка

### HACS (рекомендуется)

1. HACS → ⋮ → «Custom repositories» → `https://github.com/alexsviridov/max_messenger`,
   категория **Integration**.
2. Установить «MAX Messenger», перезапустить HA.

### Вручную

Скопировать `custom_components/max_messenger/` в `<config>/custom_components/`,
перезапустить HA.

## Первая настройка

Токен берётся из готовой pymax-сессии старого моста (важно: **остановите мост** —
два клиента на одном аккаунте MAX конфликтуют):

```bash
python tools/extract_token.py /путь/к/session.db
```

Затем: Настройки → Устройства и службы → «Добавить интеграцию» → **MAX Messenger**
→ вставить токен → выбрать чаты. Для каждого чата появится `notify.*`-сущность.

Токен отозвался? Интеграция сама попросит повторную авторизацию — вставьте свежий
токен тем же скриптом.

## Источники фото

| Ключ `data` | Пример | Откуда берётся |
|---|---|---|
| `image` | `camera.yard` | Снимок с камеры HA (entity_id), байты прямо в памяти |
| `image` | `/config/www/snap/x.jpg` | Локальный файл (путь должен быть в `allowlist_external_dirs`) |
| `image` или `image_url` | `https://...` | Скачивание по HTTP(S) (Frigate, `camera_proxy` с `?token=`) |

```yaml
# Снимок камеры
data: { image: camera.yard }

# Кадр от Frigate
data: { image_url: "http://192.168.1.50:5000/api/events/xxx/snapshot.jpg" }

# Локальный файл (плюс добавить в configuration.yaml:
#   homeassistant:
#     allowlist_external_dirs: ["/config/www"])
data: { image: /config/www/snapshots/yard.jpg }
```

## Отправка в несколько чатов

```yaml
target:
  entity_id:
    - notify.family_chat
    - notify.saved_messages
```

## Отличия от Telegram-уведомлений

- `data.image` вместо Telegram-специфичных ключей; `title`/`message` без изменений.
- Ограничение длины текста — 4000 символов (обрезается).
- Очередь отправки: пачка уведомлений уходит по одному с паузой ~1 с,
  повтор при сбое сети, при отозванном токене — автоматический reauth.
- Сущности помечаются «недоступна», пока нет связи с MAX.

## Ограничения фазы 1

- Только исходящие уведомления. Приём сообщений из каналов MAX — фаза 2.
- «Избранное» (диалог с самим собой) появится в списке, только если MAX отдаёт
  его в handshake; в остальном — обычный чат.
- pymax неофициален: при изменении API MAX интеграция может потребовать обновления.

## Диагностика

Логи: `Настройки → Система → Журналы`, фильтр `pymax` / `max_messenger`.
Сессия хранится в `<config>/max_messenger/<entry_id>.db` и попадает в бэкапы HA.
