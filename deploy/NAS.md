# Запуск на Synology NAS (Docker)

Игра запускается в контейнере как **разовая задача** (прогон на несколько раундов), а данные лежат на NAS
в обычных папках. Веб-интерфейса пока нет: играть самому можно в терминале по SSH (`--play`).

Команды ниже выполняются по SSH из папки проекта. Если `docker` просит права, добавляйте `sudo`.

## 0. Что проверить заранее

```
uname -m              # x86_64 или aarch64: подойдут оба
id                    # запомните uid и gid вашего пользователя DSM (это PUID и PGID)
docker compose version
```

Нужен установленный **Container Manager** (в DSM 7.2) с Docker Compose.

## 1. Доступ к Gemini через ваш прокси

Контейнер выходит в интернет через сеть NAS, поэтому ему нужен тот же прокси, что и вашей медиатеке.

- Нужен **HTTP-прокси** (SOCKS5 игра напрямую не поддерживает).
- В `.env` адрес пишется как **адрес NAS в локальной сети** (например `http://192.168.1.10:8080`), а не `localhost`:
  из контейнера `localhost` это сам контейнер.
- Проверка с самого NAS (подставьте адрес и порт, ключ возьмите из `.env`):
  ```
  curl -x http://192.168.1.10:8080 -m 20 "https://generativelanguage.googleapis.com/v1beta/models?key=ВАШ_КЛЮЧ"
  ```
  Должен прийти список моделей. Если нет, проблема в прокси, а не в игре.
- Если прокси слушает только `127.0.0.1` на NAS, либо переключите его на все интерфейсы, либо добавьте в
  `compose.yaml` в сервис `game` строку `network_mode: host` и пишите в `.env` `http://127.0.0.1:порт`.

## 2. Папки и файлы

Например, `/volume1/docker/airoleplay`:

```
airoleplay/        проект из репозитория (Dockerfile, compose.yaml, roleplay/, ...)
  data/            базы кампаний (создайте)
  config/          roleplay.config.json (создайте)
  backups/         резервные копии (создайте)
  .env             настройки и ключ (создайте из .env.example)
```

```
mkdir -p data config backups
cp .env.example .env                                   # впишите ключ, PUID/PGID, адрес прокси
cp deploy/roleplay.config.nas.example.json config/roleplay.config.json   # впишите имена моделей
chown -R 1026:100 data backups                         # ваши PUID:PGID
```

Базу держите **на локальном томе NAS** и не открывайте её с компьютера по SMB, пока игра идёт (SQLite плохо
работает по сетевым дискам). Правки персонажей делайте командами ниже, они работают внутри контейнера.

## 3. Сборка и проверка связи

```
docker compose build
docker compose run --rm game roleplay.smoke --config /config/roleplay.config.json
```

`smoke` должен вывести `OK` для каждой модели.

## 4. Играть

Новая кампания или продолжение (одна и та же команда: если в `/data/main.db` ничего нет, начнётся новая):

```
docker compose run --rm game roleplay.live_demo --config /config/roleplay.config.json --db /data/main.db --resume --rounds 3
```

Своя кампания из файла (положите `cast.json` в `config/`, он нужен только при создании):

```
docker compose run --rm game roleplay.live_demo --config /config/roleplay.config.json --db /data/velmor.db --cast /config/cast.json --rounds 5
```

**Играть самому за персонажа:**

```
docker compose run --rm game roleplay.live_demo --config /config/roleplay.config.json --db /data/main.db --resume --play Пингвинни
```

Внутри игры команда `/help` покажет, как ходить: `talk Грим: Хозяин, что случилось?`, `examine тело`,
`use ключ: беру`, `/w Грим: шёпотом`, `end`. Терминал SSH должен быть в UTF-8, иначе кириллица искажается.

**Длинный прогон, не зависящий от SSH-сессии:**

```
docker compose run -d --name airoleplay-run game roleplay.live_demo --config /config/roleplay.config.json --db /data/main.db --resume --rounds 10
docker logs -f airoleplay-run            # смотреть ход игры (Ctrl+C выходит из просмотра, игра идёт дальше)
docker stop airoleplay-run               # остановить: игра сохранится и продолжится через --resume
docker rm airoleplay-run                 # убрать остановленный контейнер
```

**Редактор персонажей, отчёт, список:**

```
docker compose run --rm game roleplay.characters --db /data/main.db list
docker compose run --rm game roleplay.characters --db /data/main.db edit Рэн --personality "спокойный наёмник"
docker compose run --rm game roleplay.stats --db /data/main.db
```

## 5. Резервные копии

```
docker compose run --rm game roleplay.backup backup --db /data/main.db --to /backups --keep 14
docker compose run --rm game roleplay.backup list --to /backups
docker compose run --rm game roleplay.backup restore /backups/main_20261224_031500.db --db /data/main.db --force
```

Копия делается средствами SQLite (безопасно, даже если игру только что прервали). При `restore --force` прежняя
база сохраняется рядом как `main.db.before-restore-...`.

**По расписанию:** Панель управления → Планировщик задач → Создать → Запланированная задача → Пользовательский
скрипт, раз в сутки, от вашего пользователя:

```
cd /volume1/docker/airoleplay && docker compose run --rm -T game roleplay.backup backup --db /data/main.db --to /backups --keep 14
```

(`-T` отключает терминал; путь к `docker` покажет `which docker`, если планировщик его не находит.) Папку
`backups` добавьте в Hyper Backup.

## 6. Обновление

1. Сделайте резервную копию (раздел 5).
2. Обновите файлы проекта (`git pull` или замена папки) и выполните `docker compose build`.
3. Запустите игру как обычно: схема базы обновится сама, данные в `data` не затрагиваются.

## 7. Если что-то не так

| Симптом | Что делать |
|---|---|
| `Permission denied` на `/data` | `chown -R PUID:PGID data backups`, проверьте PUID и PGID в `.env` |
| `нет ответа от generativelanguage.googleapis.com` | проверка прокси из раздела 1; адрес должен быть LAN-адресом NAS, прокси HTTP |
| `переменная окружения GEMINI_API_KEY не задана` | ключ в `.env`, файл лежит рядом с `compose.yaml` |
| `database is locked` | где-то уже идёт игра на этой базе: `docker ps`, остановите лишнюю |
| Искажена кириллица | терминал SSH в UTF-8 (в PuTTY: Window → Translation → UTF-8) |
| Игра остановилась: paused | причина в той же строке (лимит вызовов, ошибка модели); исправьте и запустите с `--resume` |
