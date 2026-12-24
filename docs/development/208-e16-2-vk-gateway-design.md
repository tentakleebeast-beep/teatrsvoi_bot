# 208. Шлюз к VK: контракт, проверка подписи, сопоставление пользователя (E16-2, дизайн)

**Дата:** 22.12.2026. **Карта:** `t_a261080d`. **Эпик:** `t_8c1930ee` (E16, VK Mini Apps).
**Основание:** факты платформы — `docs/infrastructure/118-vk-chat-bot-or-screens.md`
(прочитано 04.11.2026) плюс страницы `dev.vk.com` от 22.12.2026; действующая
идентичность и регистрация — `docs/architecture/02-access-control.md`,
`docs/development/13-registration.md`, `docs/development/182-e13-onboarding-spec.md`;
контракт ошибок — `docs/architecture/85-error-catalog.md`.

**Что это.** Дизайн единственного нового звена выхода в VK: как гость VK становится
известным человеком платформы. Три вопроса и ответа: где проверяется `sign` (на нашем
сервере, где лежит защищённый ключ), как `vk_user_id` становится `participant` (таблица
идентичностей вместо второй колонки в `participant`), как человек входит, если у него
нет и не будет Telegram-бота (персональный код приглашения внутри VK Mini App).
Плюс схема ошибок и дословные тексты отказов.

**Чего здесь нет.** Кода, миграций, правок `db/init`, регистрации приложения в VK.
Таблица `participant_identity` и таблица попыток описаны как проект миграции — файлов
`079_*.sql` эта карта не создаёт. Вопросы владельцу — §11, они же строки в
`docs/reports/74-questions.md`.

---

## 1. Снимок и что проверено

| Что | Значение |
|---|---|
| База | `c7e325c` (`origin/main`, «docs(74): ответы владельца 22.12.2026 — V-129, V-130, V-146…V-150») |
| Ветка | `wt/e16-2-vk-gateway`, worktree `$HERMES_KANBAN_WORKSPACE/wt` |
| Проверено в коде | `services/tool-api/app/webapp.py` (`MAX_AUTH_AGE` 31, `validate_init_data` 58–99, `issue_token` 111–117, `verify_token` 120–137, `check_secrets` 39–50); `app/core.py` (`actor` 347–378, `require` 391–403, `webapp_actor` 499–523, `webapp_actor_optional` 526–535); `app/api/webapp_api.py` (`/webapp/auth` 35–56, `/webapp/boot` 100–125); `app/api/people.py` (`_code_row` 491–501, `check_code` 527–571, `attach` 589–635); `app/settings.py` (поля и `from_env`); `app/static/webapp-shell.js` (ключ `svoi_token` 17, чтение 54, `relogin` 89–110, `isWebappApi` 111–118); `app/pages/layout.py` (маяк 206–215); `db/init/001_schema.sql` (13–26, 34–41), `002_migrations.sql` (5, 11), `008_rbac_capabilities.sql`, `011_archive_people.sql` (11), `070_personal_invite_code.sql` (26–28); `config/public-routes.txt`; `config/settings-allowlist.txt`; `services/tg-gateway/app/core.py` (18–19) |
| Проверено в боевой базе | `ssh svoi-prod` → `docker exec svoi-postgres psql -U svoi -d svoi`, срез 22.12.2026: `participant` — 24 строки, из них `tg_chat_id` заполнен у 8; действующих (`active`) 12, из них с Telegram 6; архивных 12, из них с Telegram 2; `invite_code` — 16 кодов, из них персональных (`participant_id is not null`) 1, живых персональных 0; `person_alias` — `name` 15, `short` 21, `role` 12, `tg_username` 0 |
| Проверено в dev-базе | `participant` — 2 строки (1 active, 1 archived), для выводов о составе не годится: числа берутся из боевой |
| Не проверено | Живое приложение VK не создавалось, `sign` настоящего запуска не проверялся: поведение `sign_keys` и срок жизни `vk_ts` — то, что обязан проверить прототип (E16 §3, вопрос V-163). Google/Drive в этом проходе не читались |

**Номера.** В ветке документ получил 206: максимум по всем веткам и `refs/remotes` был 205
(`main`, `docs/development/205-e4-2-files-roles-spec.md`), вопрос — V-158 (максимум V-157,
`docs/development/204-e4-2-files-roles-design.md` §9). При вливании в `main` 24.12.2026
номера сдвинулись: 206 на `main` занят спецификацией E17 (`206-e17-draft-promote-spec.md`),
207 взял документ E16-1 (`docs/architecture/207-vk-miniapps-knowledge.md`), поэтому этот
дизайн — **208**, а вопросы получили **V-161…V-163**: V-158…V-160 заняла карта E16-1.

---

## 2. Что действует сегодня: личность — это `chat_id`

### 2.1. Три места, где `chat_id` работает вместо человека

| Слой | Как опознаётся | Строки |
|---|---|---|
| Сервисный вход `tg-gateway → tool-api` | заголовки `Authorization: Bearer <TOOL_API_TOKEN>` + `X-Actor-Chat-Id: <chat_id>`; `actor()` ищет `select * from participant where tg_chat_id = %s` | `app/core.py` 347–378; `services/tg-gateway/app/core.py` 18–19 |
| Mini App | `POST /webapp/auth {init_data}` → `validate_init_data` → `select … where tg_chat_id = %s` → `issue_token(chat_id)`; токен = base64url(JSON `{chat_id, exp}`).<br>`HMAC-SHA256(WEBAPP_SECRET)` | `app/api/webapp_api.py` 35–56; `app/webapp.py` 58–137 |
| Каждый защищённый запрос Mini App | `webapp_actor`: `verify_token` → `chat_id` → `participant` по `tg_chat_id`, проверка `status` | `app/core.py` 499–523 |
| Папка на Drive | при привязке `drive_folder = coalesce(drive_folder, 'TG_<chat_id>')` | `app/api/people.py` 618–623 |

Вывод, на котором стоит весь документ: **`chat_id` — не транспорт, а первичный ключ
личности**. Он и в колонке `participant.tg_chat_id` (уникальный индекс `ux_participant_chat`,
`db/init/002_migrations.sql:11`), и в токене, и в заголовке сервисного вызова, и в имени
папки. Второго измерения «кто это» в системе нет.

### 2.2. Токен Mini App

- Живёт 30 минут (`DEFAULT_TTL_SECONDS = 1800`, `app/webapp.py:30`), подписан
  `WEBAPP_SECRET`; в проде `WEBAPP_SECRET` обязан отличаться от `TOOL_API_TOKEN`
  (`check_secrets`, `:39–50`), иначе утечка сервисного токена даёт выписать токен человеку.
- Лежит в `localStorage` под одним ключом `svoi_token` (`webapp-shell.js:17`), оболочка
  молча перевыпускает его при 401 (`relogin`, `:89–107`; вызов на старте — `:233`).
- Прикладывается и к `/webapp/*`, и к `/tools/*` (`isWebappApi`, `:109–114`): страницы зовут
  контракты чата напрямую.
- `initData` не хранится и не логируется: `/webapp/boot` принимает только длину
  (`app/api/webapp_api.py:100–125`).

### 2.3. Регистрация: запись существует до входа

После V-116 (персональный код, миграция `070`) порядок такой: администратор заводит
человека на экране «Приглашения» → код выписан на `participant_id`
(`invite_code.participant_id`, `db/init/070_personal_invite_code.sql:26–28`) → человек
вводит код → `attach` привязывает `tg_chat_id`, ставит `status='active'`, `activated_at`,
папку `TG_<chat_id>` → **роль не меняется**, она уже стоит в записи
(`app/api/people.py:589–635`; `docs/development/182-e13-onboarding-spec.md` §1.4).

То есть «как выдаётся роль» — уже решено и к каналу отношения не имеет: роль и
возможности принадлежат записи `participant`, а вход только доказывает, что пришёл именно
этот человек. Задача VK — не выдавать роль, а привязать канал к записи.

### 2.4. Отказы сегодня и их слова

| Ситуация | Где | Код | HTTP | Тело/текст |
|---|---|---|---|---|
| подпись не сошлась | `/webapp/auth` | `init_data_invalid` | 401 | `detail` = `bad_signature` |
| старше часа | `/webapp/auth` | `init_data_invalid` | 401 | `detail` = `expired` |
| человека нет | `/webapp/auth` | `not_registered` | 401 | «Сначала зарегистрируйтесь в боте по коду приглашения.» |
| архив | `/webapp/auth`, `webapp_actor` | `participant_archived` | 403 | «Доступ закрыт.» |
| блокировка | `webapp_actor` | `participant_blocked` | 403 | «Доступ закрыт.» |
| код не найден / истёк / исчерпан | `/tools/participants/check_code`, `/attach` | `code_not_found` / `code_expired` / `code_exhausted` | 200 `ok:false` | слова бота — §1.3 спеки `182` |
| >3 неверных кода в час | `check_code` | `rate_limited` | 200 `ok:false` | «Слишком много попыток ввода кода. Попробуйте через час.» |

Коды и конверт — `docs/architecture/85-error-catalog.md`; тексты — русские, без эмодзи
(`AGENTS.md`).

### 2.5. Почему это не «ещё один канал по желанию»

На проде **6 действующих человек из 12 не имеют `tg_chat_id`** (§1). Это не «пользователи
без Telegram» в абстракции: это половина труппы, для которой сегодня нет входа в Mini App
вообще — ни бота, ни токена, ни данных. VK нужен не как дубль Telegram, а как первый вход
для тех, кого в Telegram нет.

---

## 3. Факты VK, которые задают конструкцию

### 3.1. Что приходит при запуске

VK открывает адрес приложения с параметрами в query string: `vk_user_id`, `vk_app_id`,
`vk_is_app_user`, `vk_platform`, `vk_language`, `vk_ts`, `vk_ref`,
`vk_access_token_settings`, `vk_are_notifications_enabled`, `vk_viewer_group_role`,
`vk_group_id`, `vk_is_favorite`, `sign` и, в текущей редакции документации, `sign_keys`
(`dev.vk.com/mini-apps/development/launch-params`, прочитано 22.12.2026; тот же набор —
`docs/infrastructure/118` §4). Значения — только после проверки подписи: до неё
`vk_user_id` — такое же заявление клиента, как `chat_id` в теле запроса.

### 3.2. Подпись: две редакции алгоритма, и это влияет на контракт

| Редакция | Что подписывается | Где зафиксировано |
|---|---|---|
| 04.11.2026 (её описывает `118` §4) | все параметры с префиксом `vk_`, отсортированные по имени, склеенные `ключ=значение` через `&`, значения URL-кодированы | `docs/infrastructure/118-vk-chat-bot-or-screens.md` |
| 22.12.2026 | параметры из списка `sign_keys` в том порядке, в котором они там перечислены; значения URL-кодированы, разделитель `&` | `dev.vk.com/mini-apps/development/launch-params-sign` |

Обе дают HMAC-SHA256 с **защищённым ключом** приложения (не сервисным ключом доступа!),
результат — base64url без `=`; `sign` в подписываемую строку не входит.

**Следствие для контракта (правило, а не деталь).** Клиент присылает **сырую строку
запроса** (`location.search`), а не разобранный объект: объект из события
`VKWebAppGetLaunchParams` в примере `dev.vk.com/bridge/VKWebAppGetLaunchParams` содержит
`sign` и `vk_ts`, но не содержит `sign_keys`, и порядок ключей в объекте — не тот, что
в подписи. Сервер разбирает строку сам и выбирает ветку: `sign_keys` есть — порядок из
него; нет — сортировка `vk_*`. Проверка обеих веток — в прототипе (V-163).

### 3.3. Чего у VK нет

- **Нет аналога `auth_date` внутри подписи.** Есть `vk_ts` — время генерации подписи;
  «не старше N» платформа не требует, окно задаём мы (`app/webapp.py:31`, `MAX_AUTH_AGE`,
  аналог для VK — §5.2).
- **Подпись нельзя отозвать** — как и `initData`. Отсюда то же решение, что у Telegram:
  обменивать её на наш короткий токен, а не носить с собой.
- **Нет события «обнови подпись»**. Параметры запуска не меняются, пока приложение
  открыто; повторное открытие из меню VK даёт свежие параметры.
- **Прямой адрес домена параметров запуска не несёт** (118 §4). Значит вход из браузера
  по ссылке — не наша задача: канал VK — это только Mini App.

---

## 4. Где живёт проверка подписи

Решение: **в `tool-api`, рядом с проверкой Telegram**, а не отдельным сервисом.

```
VK клиент ──(query: vk_*, sign)──▶ страница tool-api (/webapp/*)
                                        │ shell.js: POST /vk/auth {launch}
                                        ▼
                              tool-api: app/vk.py  (чистая проверка HMAC)
                                        │  participant_identity(provider='vk')
                                        ▼
                              токен v2 (prov=vk, sub=vk_user_id, exp)
                                        │
        далее как у Telegram: Bearer → webapp_actor → participant → caps
```

Почему не отдельный `services/vk-gateway`, зеркальный `tg-gateway`:

1. `tg-gateway` — бот: он держит транспорт (Long Poll), состояния FSM и тексты чата. У VK
   Mini App транспорта нет: браузер сам зовёт HTTP.
2. Новому сервису пришлось бы звать `tool-api` с `X-Actor-Chat-Id`, а это измерение
   Telegram-идентичности — ровно то, что мы убираем. Сервис-прослойка вернула бы `chat_id`
   как посредника.
3. Защищённый ключ и без того должен жить там, где выдаётся токен (`WEBAPP_SECRET` уже
   там, `app/core.py:64`), иначе токен подписывается в одном месте, а личность
   доказывается в другом.

**Правила для ключа** (то же семейство, что `check_secrets`, `app/webapp.py:39–50`):

- `VK_SECURE_KEY` читается только `app/settings.py` (`Settings.from_env`), в код страниц,
  в `static/` и в клиент не попадает никогда;
- в проде пустой `VK_SECURE_KEY` или `VK_SECURE_KEY == TOOL_API_TOKEN` — отказ старта
  (как у `WEBAPP_SECRET`), потому что иначе утечка сервисного токена даёт право выписать
  вход любому;
- в лог и в аудит ключ не пишется; `sign` и `vk_user_id` из query тоже — см. §10.1.

---

## 5. Контракт «VK → платформа → tool-api»

### 5.1. Два новых маршрута, оба публичные по определению

| Метод | Путь | Зачем | Почему публичный |
|---|---|---|---|
| POST | `/vk/auth` | обмен параметров запуска на токен v2 | токена ещё нет — это его выдача (как `/webapp/auth`) |
| POST | `/vk/attach` | первый вход: привязка `vk_user_id` к записи по персональному коду | человек ещё не опознан; код и есть доказательство |

Оба обязаны попасть в `config/public-routes.txt` с причиной, иначе `scripts/arch_drift.py`
назовёт их «публичный маршрут без пометки». Открытие публичного маршрута — решение
владельца; здесь оно вынесено вопросом V-161 (§11).

### 5.2. `POST /vk/auth`

```json
{ "launch": "vk_user_id=82156740&vk_app_id=8142709&vk_ts=1766000000&sign=Hb67a…WL4&sign_keys=vk_user_id,vk_app_id,…",
  "route": "/webapp/home" }
```

`launch` — сырая строка запроса без ведущего `?`; `route` — необязательный, только для
аудита и маяка (какой экран просили).

Проверки по порядку (каждая с своим кодом, §9):

1. `launch` не пуст, в нём есть `sign` → иначе `vk_sign_missing` (400).
2. Подпись сходится по §3.2 (`hmac.compare_digest`) → иначе `vk_sign_invalid` (401).
3. `vk_app_id` равен ожидаемому `VK_APP_ID` → иначе `vk_app_mismatch` (401).
4. `vk_ts` не старше окна → иначе `vk_launch_expired` (401). **Окно — `VK_AUTH_MAX_AGE`,
   предлагается 3600 с**, как у Telegram (`MAX_AUTH_AGE`): человек может открыть
   приложение, отвлечься и вернуться к перезагрузке страницы, а параметры в адресе живут
   дольше одного запроса. Проверка «не старше» — наша, платформа её не делает (118 §4).
5. `vk_user_id` есть и положителен → иначе `vk_user_missing` (400).
6. Поиск `participant_identity(provider='vk', external_id=vk_user_id)`.
   - нет строки → `not_registered` (401) с текстом «Вы пока не зарегистрированы. Введите
     код приглашения, который дал администратор студии.»;
   - есть, `participant.status='archived'` → `participant_archived` (403), «Доступ закрыт.»;
   - есть, `status='blocked'` → `participant_blocked` (403), «Доступ закрыт.».

Ответ 200:

```json
{ "ok": true,
  "token": "<base64url payload>.<base64url signature>",
  "expires_in": 1800,
  "provider": "vk",
  "participant": { "id": 12, "name": "Смирнова Дарья", "status": "active" } }
```

Форма `participant` — как у `/webapp/auth` (`app/api/webapp_api.py:54–56`), чтобы оболочка
и страницы не заводили второй разбор ответа.

Заголовки ответа: `Cache-Control: no-store`, `Pragma: no-cache` — токен не должен лечь
в кэш прокси или WebView.

### 5.3. `POST /vk/attach`

```json
{ "launch": "vk_user_id=82156740&…&sign=…",
  "code": "K7M4QP2X",
  "discipline_code": "acting",
  "correlation_id": "…" }
```

Семантика зеркалит `attach` (`app/api/people.py:589–635`) один в один, отличаются только
вид идентичности и запись в аудит:

1. подпись и `vk_user_id` проверяются как в §5.2 (шаги 1–5);
2. `_code_row(code)` → `code_not_found` / `code_expired` / `code_exhausted`;
3. у кода нет `participant_id` → `code_not_personal` (старые ролевые коды не работают —
   те же правила, что у бота с V-116);
4. у записи уже есть идентичность провайдера `vk` (`participant_identity` уникальна
   по `(participant_id, provider)`) → `already_bound_other` (409);
5. `participant.status in ('blocked','archived')` → `participant_blocked` (403);
6. `role='master'` без дисциплины и без `discipline_code` → `need_discipline` (200
   `ok:false`), как у бота;
7. запись обновляется: `status='active'`, `activated_at=now()`, `drive_folder`
   `coalesce(drive_folder, 'VK_<vk_user_id>')`, в `participant_identity` вставляется
   строка `('vk', vk_user_id, participant_id)`, `invite_code.uses += 1`, `used_by`;
8. аудит: `participant.attach` с `after={"provider":"vk","external_id":…,"participant_id":…}`
   (тот же код события, что у Telegram: разбор события не должен зависеть от канала).

Ответ 200: `{"ok": true, "status": "attached", "provider": "vk", "participant": {…}}`.
Ошибки кода — 200 `{"ok": false, "error": "<код>"}`, как у существующего `attach`;
ошибки подписи — конверт `problem+json` 4xx. Это разные семейства намеренно: код
приглашения — пользовательский ввод, подпись — отказ платформы.

### 5.4. Токен: v2 рядом с v1

Сегодня payload — `{"chat_id": int, "exp": int}` (`app/webapp.py:111–117`). Для VK
добавляется вторая форма:

```json
{ "v": 2, "prov": "vk", "sub": "82156740", "exp": 1766001800 }
```

- `sub` — строка, потому что внешние id разных провайдеров не обязаны быть числами и
  не должны сравниваться между собой;
- `verify_token` возвращает пару `(provider, external_id)`: форма без `v` читается как
  `("tg", chat_id)` — старые токены в `localStorage` продолжают работать, деплой не
  выкидывает людей;
- `webapp_actor` (`app/core.py:499–523`) ищет личность: `tg` → `participant.tg_chat_id`
  (как сейчас), `vk` → `participant_identity`; возвращает `participant_id` и `provider`,
  а поле `chat_id` остаётся только у `tg` (у `vk` — `None`). Проверено: `chat_id` из
  токена читают только `/webapp/auth` и `verify_token` (`grep` по `services/tool-api/app`
  даёт три совпадения, все в пути выдачи), поэтому сужение безопасно;
- `WEBAPP_SECRET` остаётся один на оба канала: токен — наш, а не платформенный.

### 5.5. Клиентская сторона: что обязан сделать E16-3

Контракт для третьей карты эпика (здесь только требования, не реализация):

1. На старте, если `window.Telegram.WebApp.initData` пуст, брать `location.search`
   и звать `/vk/auth`; на `not_registered` — показать первый вход (§8).
2. Хранить токен **под ключом канала** (`svoi_token:vk`), а не в общем `svoi_token`:
   на планшете студии в одном браузере могут открываться два разных человека, и общий
   ключ отдаст одному токен другого (`webapp-shell.js:17`).
3. При запуске из VK **всегда** обменивать параметры запуска, даже если в `localStorage`
   лежит живой токен: параметры и есть свежее доказательство, а старый токен мог остаться
   от предыдущего человека.
4. Не отправлять `launch` ни в аналитику, ни в маяк, ни в текст ошибки — это §10.1.

---

## 6. Сопоставление `vk_user_id` ↔ `participant`

### 6.1. Таблица идентичностей (проект миграции `079`, файл не создаётся)

```sql
create table if not exists participant_identity (
  participant_id bigint not null references participant(id) on delete cascade,
  provider       text   not null check (provider in ('tg','vk')),
  external_id    text   not null,              -- tg chat_id и vk_user_id как текст
  created_at     timestamptz not null default now(),
  last_seen_at   timestamptz,
  primary key (provider, external_id),         -- один внешний id — одна запись
  unique (participant_id, provider)            -- один канал одного провайдера на запись
);

insert into participant_identity (participant_id, provider, external_id)
select id, 'tg', tg_chat_id::text from participant where tg_chat_id is not null
on conflict do nothing;
```

Миграция обратима (`drop table`), кроме бэкфилла — его повторяют после откатов.
`participant.tg_chat_id` в первой поставке **остаётся**: бот и 80+ мест читают его,
а `core.actor` строит на нём сервисный вход. Двойная запись живёт в одном месте — в
`attach` и в `webapp_actor`; когда бот перестанет быть единственным каналом, колонку
снимут отдельной картой.

### 6.2. Почему не колонка `participant.vk_user_id`

1. **Второй провайдер — третья колонка.** Завтра мессенджер, послезавтра «вход по
   телефону»; таблица отвечает на вопрос «какие каналы у человека» один раз, колонки
   плодятся на каждый канал.
2. **`participant` и без того широкий.** `001_schema.sql` 13–26 плюс десяток миграций;
   `tg_chat_id` тут — исторический долг, а не образец.
3. **Уникальность по `(provider, external_id)` — правило, а не совпадение.** Колонка
   `vk_user_id` не выражает «один id одного провайдера на запись» и не запрещает двум
   записям один и тот же vk id — составной ключ запрещает.
4. **`person_alias` не подходит.** Это справочник имён (`alias_kind in 'name','short',
   'tg_username','payee','external'`, `unique(alias)` глобально, `001_schema.sql:34–41`);
   `vk_user_id` — не имя, и его нельзя путать с ключом сопоставления `person_key`.

### 6.3. Одна запись — несколько каналов

`unique (participant_id, provider)` разрешает записи иметь и `tg`, и `vk`: человек
с Telegram входит как раньше, а VK привязывает вторым каналом, если владелец так решит
(V-161). Ключ `(provider, external_id)` не даёт одному VK-аккаунту привязаться к двум
записям и наоборот.

Архив: идентичности **не удаляются** при архивации. Сегодня `archive_participant` меняет
только `status` (`app/api/admin.py:1362–1391`); `tg_chat_id = null` встречается лишь в
разовой чистке `011_archive_people.sql:11` — это данные, а не правило. Человек из архива
возвращается тем же входом, а отказ даёт `status`, а не отсутствие идентичности. Для VK
это особенно важно: если стирать идентичность при архиве, вернувшийся человек не сможет
войти тем же VK-аккаунтом, а выпустить новый код будет некому.

### 6.4. Папка на Drive

`attach` сегодня пишет `TG_<chat_id>` (`app/api/people.py:621–623`). Для VK предлагается
`VK_<vk_user_id>` — зеркально, без правки существующих папок. Цена решения названа честно:
имя папки кодирует канал, и у человека с двумя каналами папка останется названа по тому,
которым он вошёл первым. Правильное имя — по записи (`P_<participant_id>` или `person_key`),
но это отдельная правка с переносом существующих папок и отдельным решением владельца;
в этом дизайне она не делается (V-162 вариантом (в) не является).

### 6.5. Ограничение попыток ввода кода

Счётчик живёт в `invite_attempt(chat_id bigint, ts, ok)` и ключуется Telegram-идентичностью
(`app/api/people.py:527–549`, `core.INVITE_MAX_ATTEMPTS = 3`). Для VK `chat_id` нет,
а подставлять `vk_user_id` в колонку `chat_id` нельзя: это разные пространства, и в
аудите они станут неразличимы. Проект: та же миграция `079` вводит

```sql
create table if not exists access_attempt (
  provider    text not null check (provider in ('tg','vk')),
  external_id text not null,
  ts          timestamptz not null default now(),
  ok          boolean not null
);
create index if not exists access_attempt_win on access_attempt (provider, external_id, ts);
```

`invite_attempt` остаётся до перевода бота: две таблицы описывают одно правило, но у
разных входов. Счёт и лимит (`3 в час`) берутся те же, тексты — те же (§9).

---

## 7. Роль и права: ничего нового

- Роль — свойство `participant`, а не канала. VK-вход **не выдаёт** роль, не повышает и не
  понижает: `attach` её не трогает (V-116, `182` §1.4), `participant_role` — отдельная
  ось.
- Возможности считает `resolve_caps` по `v_participant_capabilities`
  (`db/init/008_rbac_capabilities.sql`; `docs/architecture/02-access-control.md` §1.1).
  Проверка — в эндпоинтах (`require`), не в интерфейсе.
- Архивный и заблокированный не получают прав даже при живом токене: отказ стоит в
  `webapp_actor` и в `require` (`app/core.py:391–403`, `516–521`) — для VK тот же код
  переиспользуется, второй проверки не появляется.
- Второго фактора при входе нет и у Telegram: доказательство — владение аккаунтом
  платформы (подпись VK / `initData` Telegram), а персональный код — регистрация, не
  повторный вход. Вводить для VK отдельный второй фактор в этой поставке не предлагаю:
  он не решает ни одной из сегодняшних проблем, а цену имеет (второй канал доставки кода
  у человека, которого нет в Telegram).

---

## 8. Вход без Telegram-бота: пошагово

```
1. администратор заводит человека на экране «Приглашения» (E13, код персональный)
2. код передаётся любым способом: сообщением сообщества VK, лично, по телефону
3. человек открывает VK Mini App
   └─ POST /vk/auth → 401 not_registered
      «Вы пока не зарегистрированы.
       Введите код приглашения, который дал администратор студии.»
4. ввод кода → POST /vk/attach {launch, code}
   ├─ мастер без дисциплины → «Код педагога принят. Какую дисциплину вы преподаёте?»
   │                            [Актёрское мастерство] [Музыка] → повтор attach
   └─ успех → 200 {ok:true, status:"attached"}
5. POST /vk/auth → токен v2 → главная
   └─ «Код принят: <имя>.» и знакомство (E16-4, тексты онбординга)
```

Telegram-бот в этой цепочке не участвует ни шагом. Код выпускает экран «Приглашения»,
передаёт человеку администратор, ввод происходит внутри VK.

---

## 9. Схема ошибок и тексты

Конверт — `docs/architecture/85-error-catalog.md` §1 (`application/problem+json`,
`code` стабилен, `title`/`detail` — нет). Новые коды:

| Код | HTTP | Когда | Текст человеку |
|---|---|---|---|
| `vk_sign_missing` | 400 | в `launch` нет `sign` или строка пуста | «Не удалось подтвердить вход. Откройте приложение заново из VK.» |
| `vk_sign_invalid` | 401 | HMAC не сошёлся | то же (не различаем причину: подсказка «подпись неверна» — оракул) |
| `vk_app_mismatch` | 401 | `vk_app_id` не наш | «Это приложение не для этой студии. Откройте его из сообщества студии.» |
| `vk_launch_expired` | 401 | `vk_ts` старше `VK_AUTH_MAX_AGE` | «Вход устарел. Закройте приложение и откройте его из VK заново.» |
| `vk_user_missing` | 400 | нет или `<= 0` `vk_user_id` | «Не удалось определить пользователя VK. Откройте приложение заново.» |
| `vk_key_missing` | 503 | `VK_SECURE_KEY` не задан на сервере | «Вход через VK временно недоступен. Попробуйте позже.» |
| `not_registered` | 401 | подпись верна, идентичности нет | «Вы пока не зарегистрированы. Введите код приглашения, который дал администратор студии.» |
| `participant_archived` | 403 | `status='archived'` | «Доступ закрыт. Напишите администратору студии.» |
| `participant_blocked` | 403 | `status='blocked'` | «Доступ закрыт. Напишите администратору студии.» |
| `already_bound_other` | 409 | у записи уже есть канал `vk` | «Этот код уже привязан к другому входу. Напишите администратору студии.» |
| `code_not_found` | 200 `ok:false` | код не найден | «Код не найден. Проверьте написание.» |
| `code_expired` | 200 `ok:false` | `expires_at` прошёл | «Код устарел — попросите новый.» |
| `code_exhausted` | 200 `ok:false` | `uses >= max_uses` | «Этот код уже использован.» |
| `code_not_personal` | 200 `ok:false` | код без `participant_id` | «Этот код больше не действует — попросите администратора выпустить новый.» |
| `rate_limited` | 200 `ok:false` | >3 неверных кода в час | «Слишком много попыток ввода кода. Попробуйте через час.» |
| `need_discipline` | 200 `ok:false` | мастер без дисциплины | «Код педагога принят. Какую дисциплину вы преподаёте?» |
| `unknown_discipline` | 200 `ok:false` | `discipline_code` не из справочника | «Неизвестная дисциплина. Напишите администратору студии.» |

Три последних строки `check_code`/`attach` — те же слова, что у бота
(`docs/development/182-e13-onboarding-spec.md` §1.3): один человек на двух каналах не
должен видеть два разных объяснения одной и той же ошибки. Тексты `code_*` дословно
совпадают с ботом; `not_registered` и `participant_*` переписаны под VK (в боте жёстче —
«Доступ к боту закрыт», в приложении бота нет).

---

## 10. Что ещё придётся тронуть

### 10.1. Маяк не должен уносить подпись в журнал

`/webapp/boot` пишет в лог присланный клиентом `url` (`app/api/webapp_api.py:100–125`),
а страница отправляет `location.href.slice(0,200)` (`app/pages/layout.py:206–215`).
У Telegram в адресе нет секрета, у VK в адресе лежат `sign` и `vk_user_id`: сейчас каждый
запуск VK-приложения положит в журнал многоразовое доказательство личности **и** сам
идентификатор. Правка: маяк отправляет `location.pathname` (без query, без hash),
а `_one_line` дополнительно отрезает всё после `?`. Тест: запуск с `?sign=…` в адресе не
оставляет `sign` в журнале.

Ряд проверок, которые не выводить в интерфейс, но которые обязаны быть в поставке:

| Что | Чем проверяется |
|---|---|
| новый публичный маршрут помечен | `config/public-routes.txt` + `tests/unit/test_arch_drift.py` |
| настройки читаются только в `settings.py` | `tests/unit/test_settings_single_source.py`, `scripts/check_settings.py` |
| каталог ошибок не разошёлся | `docs/architecture/85-error-catalog.md` + `scripts/check_done.py` |
| контракт зафиксирован | `contracts/openapi.json` пересобирается снимком после появления маршрутов |
| подпись проверяется верно | юнит-тесты модуля `vk.py` на эталонном примере VK и на подменённой строке |

### 10.2. `localStorage` и кэш

Один ключ `svoi_token` на два канала на общем устройстве отдаёт чужую сессию (§5.5).
Правка — в `webapp-shell.js`, цена — 3 строки; без неё VK-канал на планшете студии
показывает данные не того человека.

### 10.3. Настройки и конфиг

Новые имена в `Settings` (`app/settings.py`) и в примере `.env`
(`deploy/svoi.env.example`): `VK_APP_ID`, `VK_SECURE_KEY`, `VK_AUTH_MAX_AGE` (по умолчанию
3600). Ключ — только на сервере; в репозиторий и в клиент не попадает
(`docs/development/26-process-and-git.md` §1).

---

## 11. Открытые вопросы владельцу

Три вопроса, без которых поставка начнётся с догадки. Записаны в
`docs/reports/74-questions.md`.

1. **V-161. Один человек — два канала?** Если у человека есть Telegram-запись и он входит
   из VK — привязывать VK к той же записи (два входа, одни данные) или заводить отдельную?
   *Рекомендация:* привязывать к той же — `participant_identity` это позволяет, а
   отдельная запись разделит взносы и занятость одного человека на два счёта.
2. **V-162. Вход в VK — только по коду приглашения?** Других способов (по имени, по
   номеру телефона, по ссылке из бота) не делаем; код выпускает администратор на экране
   «Приглашения» и передаёт любым каналом.
   *Рекомендация:* да, только код: любое автосопоставление по имени рано или поздно
   отдаст данные не тому человеку.
3. **V-163. Прототип шлюза в коде — сейчас или после решения по модерации VK?** Проверка
   подписи на живом приложении VK (`sign_keys`, срок `vk_ts`, поведение при перезагрузке)
   требует зарегистрированного приложения. Варианты: (а) прототип из 150 строк сейчас, на
   dev-ключе, без публикации; (б) сначала регистрация приложения, потом код.
   *Рекомендация:* (а) — иначе контракт останется непроверенным текстом.

---

## 12. Что я не трогал и почему

- **Код и миграции** — не писал: карта просит дизайн. `db/init/079_*.sql` не создан;
  DDL в §6 — проект для исполнителя.
- **`participant.tg_chat_id`** — не предлагаю удалять в этой поставке: бот и
  `core.actor` держатся на нём, а одна карта не должна ломать рабочий канал (граница
  эпика: «Telegram-контур не ломаем»).
- **Решения V-116, V-117, V-118** (персональный код, запись заводит администратор, коды
  из чата не выпускаются) — взяты как действующие, не пересматривал.
- **UX и онбординг VK** — не проектировал: это E16-3 и E16-4, здесь только контракт,
  на который они опираются, и тексты отказов.
- **Приложение VK не регистрировал**, модерацию не проходил, `secrets/` и прод-конфиги
  не трогал.
- **Числа боевой базы** — только чтение `select count`; имена и данные людей не выгружал.

---

## 13. Источники

- `docs/infrastructure/118-vk-chat-bot-or-screens.md` — алгоритм подписи (срез 04.11.2026),
  отличия от `initData`, что не несёт прямой адрес домена.
- `dev.vk.com/mini-apps/development/launch-params`, `…/launch-params-sign`,
  `dev.vk.com/bridge/VKWebAppGetLaunchParams` — прочитано 22.12.2026: `sign_keys`,
  состав ответа bridge, `vk_ts`.
- `docs/architecture/02-access-control.md` — роли, RBAC, регистрация.
- `docs/architecture/85-error-catalog.md` — конверт ошибок и коды.
- `docs/development/13-registration.md`, `docs/development/182-e13-onboarding-spec.md` —
  персональный код, `attach`, слова входа.
- `services/tool-api/app/webapp.py`, `app/core.py`, `app/api/webapp_api.py`,
  `app/api/people.py`, `app/settings.py`, `app/static/webapp-shell.js`,
  `app/pages/layout.py` — строки указаны по тексту.
- `db/init/001_schema.sql`, `002_migrations.sql`, `008_rbac_capabilities.sql`,
  `011_archive_people.sql`, `070_personal_invite_code.sql`.
- `config/public-routes.txt`, `config/settings-allowlist.txt`,
  `services/tg-gateway/app/core.py`.
- Боевая база `svoi-prod` (`svoi-postgres`), срез 22.12.2026 — состав `participant`,
  `invite_code`, `person_alias`.
