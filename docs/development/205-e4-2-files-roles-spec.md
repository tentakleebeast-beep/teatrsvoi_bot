# 205. Файлы E4-2: ролевой доступ — спецификация

**Дата:** 22.12.2026. **Карта:** `t_1688715c` (спецификация). **Основание:** дизайн
`docs/development/204-e4-2-files-roles-design.md`, ответы владельца `V-152`…`V-157`
(`docs/reports/74-questions.md`, 21.12.2026), модель файлов `docs/development/192`,
требования `docs/development/86`, `db/init/054`, `061`, `062`, `073`.
**Исполнители:** `t_bb1f1881` (backend), `t_1f4d62d1` (интерфейс).

**Что это.** Документ, по которому можно реализовать и проверить ролевой доступ к файлам:
право `files.write`, выдача `files.access` роли `troupe`, точные предикаты «папка
спектакля», чтения, записи и правки чужого файла, контракт API, изменения экранов, судьба
старых данных, список тестов и границы.

**Чего здесь нет.** Кода, миграции (это карта backend), правок `rbac_role_capability`
в базе, изменения ролей, арендаторов, полнотекста, внешних провайдеров.

---

## 1. Снимок и что проверено

| Что | Значение |
|---|---|
| База спецификации | `main` = `1727926` («Merge branch 'merge/e4-2'»), в нём дизайн `204` и ответы `V-152`…`V-157` |
| Ветка работы | `wt/t_1688715c`, worktree `.worktrees/t_1688715c` |
| Дата замера | 22.12.2026 |
| Проверено в коде | `services/tool-api/app/folders.py` (`SHARED_ROLES` 18, `can_manage` 60–64, `tree` 81–92, `create` 95–135, `rename` 139–172, `set_order` 175–185, `remove` 188–215), `app/files_store.py` (`file_for_viewer` 410–431, `file_for_reader` 434–480, `remove` 509–535, `list_files` 541–560, `search_files` 1091–1164, `link_drive` 1320–1383, `update_meta` 1385–1458, `save_committed` 827–934), `app/api/files.py` (`_upload_folder` 26–41, `/webapp/files/*` 340–558, `/folders/*` 221–275 и 561–705, `/webapp/folders` 793–800, `/webapp/folder/{id}/files` 667–686), `app/agently/file_tools.py` (59, 120), `app/agent.py` (81), `app/webapp.py` (`SECTIONS` 328–330, `SCREEN_CAPS` 382–383), `app/core.py` (`resolve_caps` 177–182, `_webapp_viewer` 817–823, `_webapp_require` 831–850), `services/tg-gateway/app/texts.py` (`CAP_TITLES` 153–160), `db/init/054_folder_roots.sql`, `062_files_studio_access.sql`, `008_rbac_capabilities.sql`, `060_participant_role_revoked.sql`, `046_files_folders.sql` |
| Проверено в тестах | `tests/integration/test_files_studio_roles.py` (утверждает «`files.access` ровно у трёх ролей» и 403 у `troupe`), `tests/integration/test_webapp_files_link_api.py:94` («`folder_id` необязателен»), `tests/integration/test_files_delete.py::test_роль_без_files_access_не_удаляет`, `tests/webapp/test_miniapp_files_rights.py`, стенд `tests/webapp/server.py` (`NO_FILES_ACCESS_ROLES` 163, `_files_guard` 168–176, `stand_folders` 2098–2106, `stand_files_link` 1950–1973) |
| Номера | Следующий свободный документ — **205** (максимум по всем ветвям и `refs/remotes` — 204). Следующая миграция — **078** (максимум в `db/init` по всем ветвям — `077_event_participant`). Новых вопросов `V-…` нет; максимум — `V-157` |

---

## 2. Решения владельца (21.12.2026)

| ID | Ответ владельца (дословно) | Что из этого следует |
|---|---|---|
| **V-152** | «труппа видит «Файлы студии», но только общие папки спектаклей: тексты, партитуры, заметки, музыка, шумы» | роли `troupe` возвращается `files.access`; в дереве общих папок она видит только корень спектаклей и поддеревья папок спектаклей; «Соцсети», «Хозяйство», «Документы» ей не видны; `files.write` ей не выдаётся |
| **V-153** | «педагог пишет в общие папки спектаклей (заметки, музыка, шумы, тексты, партитуры)» | `master` получает `files.write` и может писать внутрь папки спектакля; вне папок спектаклей запись в общие папки ему закрыта; управление структурой общих папок (создать/переименовать/удалить) остаётся у `admin`/`org` (FR-K10) |
| **V-154** | «организатор в общей папке правит имя и описание и удаляет любой файл, не только свой» | `org` с `files.write` может `update_meta` и `remove` любого файла, лежащего в активной общей папке; личные файлы других людей не трогает |
| **V-155** | «арендаторам файлы студии не показываем: доступ наружу — отдельное решение» | роли арендатора не появляется, новых прав арендатору нет, поведение не меняется |
| **V-156** | «вводим право `files.write` на запись в общие папки: admin и org, master — по V-153» | новая строка `files.write` в `rbac_capability`; выдача `admin`, `org`, `master`; `files.access` остаётся правом входа и чтения |
| **V-157** | «ссылка на Drive при регистрации обязана лежать в папке — личной или общей» | `POST /webapp/files/link` без `folder_id` — 400 `folder_required`; старые ссылки без папки не трогаем |

**Что НЕ следует из ответов** (важно не додумать):

- Арендаторы (V-155) — не эта карта; их нет в ролях и прав им не добавляем.
- `admin` не получает права править/удалять чужой файл: V-154 сказал про организатора;
  для администратора остаётся `192` §6.10 (только свой файл, чужой личный — через
  `access_grant` с причиной). Если владелец захочет «админ — любое», это отдельное
  решение и отдельная карта.
- Мастер не получает управления структурой общих папок: FR-K10 («общие папки создают
  `admin` и `org`») ответом V-153 не пересматривался.

---

## 3. Права и миграция `078_files_roles.sql`

### 3.1. Что делает миграция

Новый файл `db/init/078_files_roles.sql` и ревизия Alembic
`services/tool-api/migrations/versions/078_files_roles.py` (генерируется
`scripts/gen_alembic_revisions.py`, `down_revision` = `077_event_participant`).
Миграция аддитивная, идемпотентная (`on conflict do nothing`), откат описан в §3.3.

```sql
-- 078: ролевой доступ к файлам E4-2 (V-152, V-153, V-156, docs/development/205).
begin;

insert into rbac_capability (code, title, grp, description)
values ('files.write', 'Писать в общие папки файлов', 'content',
        'Загрузка, ссылка, порядок и перемещение в общих папках; правка и удаление '
        || 'чужого файла в общей папке — организатор (V-154, V-156)')
on conflict (code) do nothing;

insert into rbac_role_capability (role, capability) values
  ('admin',  'files.write'),
  ('org',    'files.write'),
  ('master', 'files.write'),
  ('troupe', 'files.access')
on conflict do nothing;

commit;
```

### 3.2. Что обязано быть верно после миграции

| Проверка | Ожидание |
|---|---|
| `select role from rbac_role_capability where capability='files.write'` | ровно `{admin, org, master}` |
| `select role from rbac_role_capability where capability='files.access'` | ровно `{admin, org, master, troupe}` |
| `rbac_capability` | строка `files.write` с `grp='content'` есть |
| Повторный `alembic upgrade head` / повторный прогон SQL | те же строки, ошибок нет |
| `env -u PYTHONPATH .venv/bin/python scripts/gen_alembic_revisions.py --check` | код 0, ревизия `078_files_roles` совпадает с SQL |
| `alembic heads` | одна голова `078_files_roles` |

`062_files_studio_access.sql` не переписываем (историческая миграция). Её комментарий
остаётся фактом на 08.11.2026; новая строка `troupe → files.access` — следствие V-152.

### 3.3. Откат

```sql
delete from rbac_role_capability
 where capability = 'files.write'
    or (role = 'troupe' and capability = 'files.access');
delete from rbac_capability where code = 'files.write';
```

Точечные выдачи `participant_capability_override` для `files.write` исчезнут по
`on delete cascade` вместе с кодом права. Откат допустим до того, как люди начали
пользоваться записью в общие папки; после — это уже отзыв права, а не откат схемы.

---

## 4. Предикаты — единственный источник правил

Все проверки ниже живут в домене (`folders.py`, `files_store.py`), а не в ручках и не
в экране. Ручек два входа: чат (`/files/*`, `/folders/*`) и Mini App (`/webapp/...`);
правило одно.

### 4.1. Возможности человека

`who` из `core.current` и `core._webapp_require` уже содержит `roles` (список ролей) и
`caps` (список возможностей из `v_participant_capabilities`, с учётом
`participant_capability_override`). Проверять право — только по `caps`:

```python
def has_cap(who: dict, code: str) -> bool:
    caps = who.get("caps") or []
    return "*" in caps or code in caps
```

Роли — только там, где ответ владельца различает роли по существу: `admin`/`org`
управляют структурой общих папок, `org` правит чужой файл в общей папке. В остальном
(чтение, запись, видимость) действует возможность.

### 4.2. «Папка спектакля» и её поддерево

Признак — колонка `folder.project_id`, а не строка пути:

- **папка спектакля** — `folder` с `scope='shared'`, `deleted_at is null`,
  `project_id is not null`. Такие строки создаёт триггер `054_folder_roots.sql`
  (`ensure_project_folder`) для проекта `kind='show'` и `status <> 'archive'`;
  `project_id` стоит только на узле «Спектакли/<спектакль>», у его детей он `null`;
- **поддерево спектакля** — сама папка спектакля и все её потомки по `parent_id`
  (`deleted_at is null`);
- **контейнер спектаклей** — все предки папок спектаклей до корня (в заводском дереве
  это узел «Спектакли»).

Почему `project_id`, а не `path`: корень общих папок `admin` может переименовать
(`054` говорит об этом прямо), путь изменится у всего поддерева; `project_id` — ссылка
на проект и от переименования не зависит. Обратная сторона: при удалении строки
`project` ссылка обнуляется (`on delete set null`, `046:48`) — поддерево перестаёт быть
папкой спектакля и труппе становится не видно. Это безопасное поведение по умолчанию;
backend-карта его не «чинит».

Один SQL-предикат (имя функции — рекомендация, важно поведение):

```sql
-- все папки, видимые труппе в общих папках: контейнеры + поддеревья спектаклей
with recursive shows as (
  select id, parent_id from folder
   where scope = 'shared' and deleted_at is null and project_id is not null
), up as (                                   -- предки папок спектаклей = контейнеры
  select id, parent_id from shows
  union all
  select p.id, p.parent_id from folder p join up u on p.id = u.parent_id
   where p.deleted_at is null and p.scope = 'shared'
), down as (                                 -- сами папки спектаклей и их потомки
  select id from shows
  union all
  select f.id from folder f join down d on f.parent_id = d.id
   where f.deleted_at is null and f.scope = 'shared'
)
select id from up union select id from down;
```

Папка `«Спектакли/Прочее»`, созданная `admin` вручную (без `project_id` и не предок
спектакля), в этот набор **не** попадает.

### 4.3. Управление папкой и запись в папку — разные предикаты

Сегодня `folders.can_manage` одновременно значит «управлять папкой» и «класть в неё
файл» (`_upload_folder`, `file_to_folder`, `set_order`, `agent`). После V-153 этого
недостаточно: мастеру нужно класть, но не управлять структурой. Поэтому два предиката:

```python
# структура папки: создать/переименовать/удалить общую папку и сменить её порядок
def can_manage(who: dict, folder: dict) -> bool:
    if folder.get("scope") == "shared":
        return bool(roles_of(who) & {"admin", "org"})     # FR-K10, без изменений
    return int(folder.get("participant_id") or 0) == int(who.get("id") or 0)

# содержимое папки: загрузка, ссылка, перемещение файла в папку, порядок треков
def can_write(conn, who: dict, folder: dict) -> bool:
    if folder.get("scope") != "shared":
        return int(folder.get("participant_id") or 0) == int(who.get("id") or 0)
    if not has_cap(who, "files.write"):
        return False
    if roles_of(who) & {"admin", "org"}:
        return True
    # master и любой другой держатель files.write: строго внутри папки спектакля,
    # то есть у папки есть предок с project_id is not null (сама папка спектакля —
    # не место записи: V-153 называет её подпапки «заметки, музыка, шумы, тексты,
    # партитуры»)
    return exists_ancestor_with_project(conn, folder["id"])
```

| Кто | `can_manage` (структура) | `can_write` (содержимое) |
|---|---|---|
| `admin` | любая общая папка: да | любая общая папка: да (`files.write` из 078) |
| `org` | любая общая папка: да | любая общая папка: да |
| `master` | общая папка: **нет всегда** (даже внутри спектакля); своя личная: да | только строго внутри папки спектакля какого-либо проекта (подпапки «тексты», «партитуры», «заметки», «музыка», «шумы» и их потомки); вне спектаклей и на самом узле «Спектакли/<спектакль>» — **нет**; своя личная: да |
| `troupe` | нет | общая папка: нет (нет `files.write`); своя личная: да (по `files.access`, как у всех) |
| арендатор / роль без `files.access` | нет | нет |

Где меняется использование:

- `folders.create` (общая папка) и `folders.rename`, `folders.remove` — остаются на
  `can_manage`; `master` получает `403 folder_forbidden`;
- `_upload_folder` (`POST /webapp/files/presign`, `/commit`, `/webapp/files/link`) —
  переходит на `can_write`; текст отказа прежний «В эту папку класть нельзя.»,
  код `folder_forbidden`, 403;
- `POST /files/{file_id}/folder` (`file_to_folder`) — `can_write` вместо `can_manage`
  на **целевую** папку; файл по-прежнему обязан быть свой;
- `folders.set_order` (`/folders/{id}/order`, `/webapp/folder/{id}/order`) — `can_write`
  (мастер в папке спектакля может упорядочивать треки; вне — 403 `folder_forbidden`);
- `agently/file_tools.py:120` (`run_propose_move`) и `agent.py:81` (`apply_action`) —
  `can_write` вместо `can_manage`; иначе мастеру через агента запись в папку спектакля
  была бы закрыта, хотя через экран открыта.

> **Важно для исполнителя:** карта backend `t_bb1f1881` называет пункт 2 «`folders.can_manage`:
> педагог получает управление папками спектаклей». Спецификация уточняет: мастеру
> открыта **запись в содержимое** (`can_write`), а `can_manage` для него остаётся
> `False`. Переименование/удаление папки «тексты» мастером было бы удалением раздела
> спектакля — FR-K10 и ответ V-153 такого не давали.

### 4.4. Видимость общих папок и файлов

```python
def can_read_shared(conn, who: dict, folder: dict) -> bool:
    """Общую папку читает тот, у кого есть files.write (admin, org, master),
    а без него — только если папка из набора §4.2 (контейнеры + поддеревья спектаклей)."""
    if folder.get("scope") != "shared":
        return int(folder.get("participant_id") or 0) == int(who.get("id") or 0)
    if has_cap(who, "files.write"):
        return True
    return int(folder["id"]) in shared_show_visible_ids(conn)
```

- `GET /webapp/folders?scope=shared` и `GET /folders?scope=shared`:
  если у человека нет `files.write`, из выдачи выпадают все общие папки вне
  `shared_show_visible_ids`. Личные папки (`scope=personal`) — как раньше: только свои.
  Ошибки нет: это фильтр списка, а не отказ.
- Прямой адрес закрытой общей папки (`GET /webapp/folder/{id}/files`,
  `GET /folders/{id}/files`, `GET /folders/{id}/zip`, `POST .../order`): если папка
  общая и `can_read_shared` = False, API отвечает **403 `folder_forbidden`**
  («Эта папка закрыта.»). Чужая личная папка, как и раньше, — **404 `folder_not_found`**
  (FR-K8, не подтверждаем существование).
- Файл считается **общим**, если у него есть связь `file_folder` с активной папкой
  `scope='shared'` (`folder.deleted_at is null`). Колонка `file_object.scope` для
  этого не годится: после удаления папки она остаётся `'shared'`, хотя связи больше
  нет (это уже отмечено в докстринге `file_for_reader`).
- `file_for_reader(conn, file_id, who)` и `file_for_viewer(conn, file_id, who)`:
  - свой файл — виден (как сейчас);
  - файл в общей папке — виден, только если хотя бы одна его активная общая папка
    проходит `can_read_shared`; иначе — не виден;
  - вложение обращения (`feedback.triage`) — как сейчас;
  - админ с активным `access_grant` — как сейчас;
  - чужая личная папка без гранта — не виден (404).
- Руки `/webapp/files/{id}/view`, `/webapp/files/{id}/link`, `GET /files/{id}`,
  `/content`: если файл существует, лежит в общей папке, но она закрыта для этого
  человека — **403 `file_forbidden`** («Этот файл закрыт.»), а не 404. Чужой личный и
  несуществующий по-прежнему 404 `file_not_found` (FR-K8).
- `search_files(conn, who, ...)`: в ветке «чужие файлы общей папки» условие
  `vfo.scope='shared'` заменяется на «`files.write` есть **или** `vfo.id` в
  `shared_show_visible_ids`». Свои файлы (`f.participant_id = me`) остаются всегда;
  `only_mine=True` (чат) не меняется; скриншоты обращений не попадают.
- `agently/file_tools.py:folder_by_path`: найденную общую папку пропускать только через
  `can_read_shared`; иначе `run_list_files` вернёт `folder_not_found`, а не содержимое
  «Соцсетей». `run_read_file` уже ходит через `file_for_viewer` — заработает после
  правки §4.4.

### 4.5. Правка и удаление файла

```python
def can_edit_file(conn, who: dict, row: dict) -> bool:
    if int(row["participant_id"] or 0) == int(who.get("id") or 0):
        return True                                   # «своё можно всегда»
    if "org" in roles_of(who) and has_cap(who, "files.write"):
        return file_in_active_shared_folder(conn, row["id"])   # V-154
    return False
```

Правило одно на `files_store.remove` и `files_store.update_meta`:

| Кто и что | `update_meta` | `remove` |
|---|---|---|
| владелец файла | 200 | 200 |
| `org` с `files.write`, файл в активной общей папке (чужой) | 200 | 200 |
| `org` с `files.write`, файл чужой личный или без активной общей папки | 404 `file_not_found` | 404 `file_not_found` |
| `admin` на чужой файл (в том числе в общей папке) | 404 `file_not_found` | 404 `file_not_found` |
| `master` на чужой файл | 404 `file_not_found` | 404 `file_not_found` |
| `troupe` на чужой файл | 404 `file_not_found` | 404 `file_not_found` |
| любой на несуществующий / уже удалённый | 404 `file_not_found` | 404 `file_not_found` |

Скриншот обращения (`scope='feedback'`) в общей папке не лежит; запрет удаления
(`409 file_in_feedback`) остаётся. Аудит `file.meta` и `file.delete` — прежние события,
актор — организатор; добавлять новые имена событий не нужно.

> **Следствие дедупликации (назвать вслух).** Одинаковые байты — одна строка
> `file_object` (`192` §4.4), поэтому у строки может быть и личная связь автора, и связь
> с общей папкой (`save_committed`, ветка `dup`). Если `org` удаляет такой файл в общей
> папке, строка мягко удаляется целиком, и автор перестаёт видеть его и в «Моих
> файлах». Это прямое следствие V-154 и модели «одна строка на содержимое»; отдельных
> правил «удалить только из общей папки» не вводим.

---

## 5. Контракт API

Пути — фактические из кода. В документах (`docs/architecture/140`) чат-маршруты зовут
`/tools/files/*`, но фактически `files.router` объявляет `/files/*` и `/folders/*`
(без префикса `/tools`); в тестах и gateway используется именно `/files/...`.
Все входы Mini App, кроме перечисленных как «без права», остаются под
`files.access` (его теперь имеет и `troupe`).

### 5.1. Чтение и дерево

| Маршрут | Кто | Ответ после правки |
|---|---|---|
| `GET /webapp/folders?scope=shared` | все с `files.access` | строки только из `can_read_shared`; каждая строка получает `can_write: bool` и `can_manage: bool` (см. §4.3). Остальные поля (`id`, `parent_id`, `name`, `path`, `depth`, `project_id`, `created_at`) без изменений |
| `GET /webapp/folders?scope=personal` | все с `files.access` | свои папки; `can_write`/`can_manage` = true у своих, у остальных строк их нет |
| `GET /folders?scope=shared|personal` | чат | тот же `folders.tree` — те же фильтр и флаги |
| `GET /webapp/folder/{id}/files` | все с `files.access` | закрытая общая папка → 403 `folder_forbidden`; открытая → 200. В `folder` добавить `can_write`, `can_manage`; в каждый item — `owner: bool`, `can_edit: bool`, `can_delete: bool` (`true` у владельца; у `org` с `files.write` в общей папке — оба `true`; у остальных `false`) |
| `GET /folders/{id}/files`, `GET /folders/{id}/zip` | чат | та же проверка `can_read_shared`; закрытая общая → 403 `folder_forbidden`; чужая личная → 404 |
| `GET /webapp/files/list` | все с `files.access` | свои файлы, как раньше; у `troupe` теперь 200 (был 403) |
| `GET /webapp/files/search` | все с `files.access` | своя выдача + только видимые общие файлы по §4.4 |
| `GET /webapp/files/{id}/view`, `/webapp/files/{id}/link` | все с `files.access` | свой/видимый общий 200; закрытый общий 403 `file_forbidden`; чужой личный/несуществующий 404 |
| `GET /files/{id}`, `/files/{id}/content`, `/files/{id}/link` | чат | то же правило видимости; закрытый общий 403 `file_forbidden` |
| `GET /webapp` навигация | все | строка «Файлы студии» у `troupe` появляется сама по `files.access` (`SECTIONS`, `webapp.py:329`) — кода не менять |

### 5.2. Запись

| Маршрут | Кто и куда | Ответ |
|---|---|---|
| `POST /webapp/files/presign` | `folder_id` общая | 200, если `can_write`; иначе 403 `folder_forbidden` (в т.ч. `master` вне папки спектакля, `troupe` в любую общую); несуществующая — 404 `folder_not_found` |
| | `folder_id` личная своя | 200 (в т.ч. `troupe`; `files.write` не нужен) |
| | `folder_id` чужая личная | 403 `folder_forbidden` (как сегодня) |
| | без `folder_id` | 200, как сегодня (`Личное/<вид>`) |
| `POST /webapp/files/commit` | та же проверка `can_write` до записи строки | те же отказы, что у `presign` |
| `POST /webapp/files/link` | `folder_id` обязателен (V-157) | см. §5.3 |
| `POST /files/{id}/folder` (чат) | свой файл, целевая папка | 403 `folder_forbidden`, если `!can_write(conn, who, folder)`; 404, если файл не свой |
| `POST /webapp/folder/{id}/order`, `/folders/{id}/order` | папка | 403 `folder_forbidden`, если `!can_write` |
| `POST /webapp/folders`, `/folders` (общая) | `admin`, `org` | 403 `folder_forbidden` для `master` и `troupe` |
| `POST /webapp/folders/{id}/rename`, `/delete`, `/folders/{id}/rename`, `/delete` | общая | `admin`, `org` — 200; `master`, `troupe` — 403 `folder_forbidden` |
| `POST /webapp/files/{id}/meta` | своя строка / `org` на чужой в общей папке | 200; остальным чужой — 404 `file_not_found` (таблица §4.5) |
| `DELETE /webapp/files/{id}`, `DELETE /files/{id}` | то же | 200 / 404 (таблица §4.5) |

### 5.3. `POST /webapp/files/link`: порядок проверок и отказ без папки

1. `files.access` (как сейчас; `troupe` имеет).
2. Разбор URL (`parse_drive_url`) — прежние отказы `link_not_https`,
   `link_host_not_allowed`, `link_not_parsed`; порядок важен: неверный адрес без папки
   отвечает про адрес, а не про папку.
3. Если `folder_id is None` — **400 `folder_required`**, текст: «Ссылка на Drive должна
   лежать в папке: выберите личную или общую.», строка `file_object` не создаётся
   (проверено `count(*)` до/после).
4. Папка: несуществующая — 404 `folder_not_found`; `!can_write` — 403
   `folder_forbidden`.
5. Дальше как сегодня: дубль, вставка, `scope` от папки, связь `file_folder`.

Поле `folder_id` в `WebAppLinkIn` остаётся `int | None = None`, чтобы отказ приходил
конвертом 400 с человеческим текстом, а не 422 `validation_failed` от pydantic. Та же
проверка стоит в доменной `files_store.link_drive` (защита от вызова в обход ручки):
`folder_id is None` после разбора URL — `FileRejected("folder_required", ..., 400)`.
Других путей регистрации ссылки на Drive в коде нет (проверено `grep link_drive`).

---

## 6. Что видит каждая роль — после решений

| Папка / действие | `admin` | `org` | `master` | `troupe` |
|---|---|---|---|---|
| О-С «Спектакли/<спектакль>/…» — просмотр | да | да | да | **да, только поддерево спектаклей** |
| О-С — запись (загрузка, ссылка, перенос, порядок) | да | да | **да, внутрь папки спектакля** (V-153) | нет (нет `files.write`) |
| О-С — правка имени/описания и удаление чужого файла | нет (только свой) | **да** (V-154) | нет (только свой) | нет (только свой) |
| О-А «Соцсети», «Хозяйство», «Документы» — просмотр | да | да | да | **нет** (V-152) |
| О-А — запись | да | да | нет | нет |
| Управление общими папками (создать/переименовать/удалить) | да | да | нет | нет |
| Л-С своя личная (просмотр, загрузка, правка, удаление) | да | да | да | да (по `files.access`; своё) |
| Л-Ч чужая личная | только админ с активным `access_grant` | нет | нет | нет |
| Д-О ссылка на Drive в общей папке | как файл этой папки | как файл | как файл | только если папка спектакля |
| Д-Б ссылка на Drive без папки (старая) | автор; админ с грантом | только автор | только автор | только автор |
| Новая ссылка на Drive без папки | запрещена (400) | запрещена (400) | запрещена (400) | запрещена (400) |
| Арендаторы | — | — | — | — (V-155: файлы не показываем) |

Вложения обращений (`scope='feedback'`) остаются вне матрицы: их читает держатель
`feedback.triage`, в «Моих файлах» и поиске они не появляются.

---

## 7. Экраны: что меняется

1. **`/webapp/more` (хаб «Ещё»)** — у `troupe` появляется строка «Файлы студии»:
   реестр `SECTIONS` уже привязан к `files.access` (`webapp.py:329`), после 078 право
   есть — код экрана не меняется; проверить в браузерном тесте, что строка видна
   труппе и открывается.
2. **`/webapp/files`** (`app/pages/files.py`, `files_upload.py`, `files_link.py`,
   `files_tree.py`, `files_actions.py`, `files_grid.py`):
   - труппа: экран открывается; «Мои файлы» показывает свои файлы; дерево общих папок
     — только «Спектакли» и поддеревья; кнопок создания/переименования/удаления общих
     папок нет; загрузка в общие папки недоступна (в списке «Куда» общих папок нет;
     личная загрузка остаётся); «Удалить» на своей плитке остаётся;
   - мастер: в дереве видны все общие папки; в списке «Куда» для загрузки — только
     личные и подпапки **внутри** папок спектаклей (`can_write: true`); узлы
     «Спектакли», «Спектакли/<спектакль>», «Соцсети», «Хозяйство», «Документы» в
     выборе отсутствуют; создание/переименование/удаление общих папок скрыто;
   - организатор и админ: как сейчас + в папке спектакля/общей папке организатор
     видит правку и удаление чужого файла (см. п. 3);
   - форма ссылки на Drive (`files_link.py`, `files_upload.py`): пункт «Без папки»
     убран из `#link-folder`; пустое значение — не выбор; кнопка «Добавить ссылку»
     неактивна, пока папка не выбрана; в `#link-folder` только папки с
     `can_write: true`; подсказка «Ссылка ляжет в выбранную папку — личную или
     общую»; выбор по умолчанию — первая личная папка, если она есть.
3. **`/webapp/folder`** (`app/pages/files_folder.py`):
   - `can_write: false` — стрелки порядка скрыты/неактивны (или их нажатие получает
     403 и текст отказа, но лучше не показывать: правило «недоступное действие не
     показываем»);
   - для `org` в общей папке у каждого файла (в том числе чужого) есть действия
     «Переименовать», «Описание», «Удалить»; вызовы — существующие
     `POST /webapp/files/{id}/meta` и `DELETE /webapp/files/{id}`;
   - для владельца файла и для `org` — те же действия на своём/чужом допустимом файле;
     для `master` на чужом файле и для `troupe` кнопок правки/удаления нет;
   - источник решения — только флаги `owner`, `can_edit`, `can_delete`, `can_write`,
     `can_manage` из ответов API, а не пересчёт ролей в браузере.
4. **`/webapp/file`** (`app/pages/files_file.py`) — без изменений в разметке; на 403
   `file_forbidden` экран показывает текст отказа словами (как сейчас на ошибках).
5. **Стенд `tests/webapp/server.py`** обязан отдавать ту же форму, что сервер:
   - `NO_FILES_ACCESS_ROLES` больше не содержит `troupe`: у всех четырёх ролей
     `files.access` есть; отказ без права стенд показывает только по отдельному
     заголовку/флагу теста (например, `X-SVOI-No-Files: 1`), потому что роль без права
     осталась лишь через `participant_capability_override allowed=false`;
   - `/webapp/folders?scope=shared` для `X-SVOI-Role: troupe` отдаёт только
     «Спектакли/…» и `can_write: false`, `can_manage: false`; для `master` —
     `can_write: true` только у подпапок спектакля; для `org`/`admin` — оба `true`;
   - `/webapp/folder/{id}/files` для труппы на «Соцсети» отвечает 403
     `folder_forbidden`; для закрытого файла `/webapp/files/{id}/view` — 403
     `file_forbidden`;
   - `/webapp/files/link` без `folder_id` отвечает 400 `folder_required` и не пишет
     в журнал `LINK_CREATED`;
   - матрица прав в `/webapp/admin` (стенд, 1040–1070) получает `files.write` у
     `admin`/`org`/`master` и `files.access` у `troupe`.

---

## 8. Старые данные

| Что | Что происходит | Действие |
|---|---|---|
| Ссылки на Drive без папки (до V-157) | остаются как есть: `file_object.scope='personal'`, связи `file_folder` нет; видны только автору в «Моих файлах»/поиске и админу с активным `access_grant`; труппе и другим ролям не видны; в поиске и в фильтре «Без папки» (`V-065`) остаются у автора | бэкфилл **не делаем**: выбрать за человека папку нельзя, а массовое перемещение могло бы открыть чужие ссылки (V-157 — правило только на новые регистрации) |
| Личные папки педагогов (`master`) | не меняются: свои, загрузка/правка/удаление своих файлов работают по `files.access` + владению, `files.write` для личного не требуется | миграция данных не нужна |
| Уже выданные `access_grant` (`file_access`) | не меняются, не отзываются; админ по активному гранту видит личный файл и пишет `file.view` с `as_admin: true`, как раньше; на общие файлы грант не влияет | ничего |
| Файлы, уже лежащие в общих папках спектаклей | после 078 становятся видны труппе (V-152); файлы в «Соцсетях»/«Хозяйстве»/«Документах» остаются ей не видны | ничего |
| Файлы с `file_object.scope='shared'`, у которых папка удалена (связь снята) | общими **не** считаются (связи с активной общей папкой нет); для труппы не видны; организатор их не правит и не удаляет; автор видит их в «Без папки» | ничего; правило «общий = есть активная связь с общей папкой» (§4.4) закрывает этот случай |
| `participant_capability_override` | личные исключения не трогаем; `allowed=false` для `files.access` по-прежнему отбирает раздел (и это единственный способ получить роль без права после 078); `allowed=true` для `files.write` даёт запись по правилам §4.3 | ничего |
| Роли в `participant.role`/`participant_role` | не меняются; `troupe` просто получает право обратно | ничего |

---

## 9. Тесты и приёмка

### 9.1. Новые обязательные тесты (backend)

Все — на живой схеме (`test_db`, `alembic upgrade head`), по API; «можно» и «нельзя» на
каждую правку. Имена файлов — рекомендация, важно покрытие.

**Миграция** (`tests/integration/test_files_roles_migration.py`):
- `files.write` есть в `rbac_capability`; держатели `files.write` = `{admin, org, master}`;
- держатели `files.access` = `{admin, org, master, troupe}` (обновить старый тест
  «ровно трём ролям»);
- повторный прогон `078_files_roles.sql` (или `alembic downgrade`/повторный
  `upgrade head` на фикстуре) не меняет число строк;
- `participant` с ролью `troupe` получает `files.access` в `v_participant_capabilities`.

**Труппа — чтение** (`tests/integration/test_files_roles_e15.py`):
- фикстура: `Спектакли` → `Спектакли/Пурга` (`project_id` = проект `kind='show'`) →
  `тексты`; отдельные корни `Соцсети`, `Хозяйство`; файлы в `тексты` и в `Соцсети`;
- `GET /webapp/folders?scope=shared` под `troupe`: пути ровно
  `{Спектакли, Спектакли/Пурга, Спектакли/Пурга/тексты}` (или вложенность по фикстуре),
  ни одного пути из «Соцсети»/«Хозяйство»; у всех строк `can_write=false`,
  `can_manage=false`;
- `GET /webapp/folder/{show_sub}/files` — 200 и файл в списке;
  `GET /webapp/folder/{soc}/files` — **403 `folder_forbidden`**;
  `GET /folders/{soc}/files` и `/folders/{soc}/zip` — 403;
- `GET /webapp/files/{file_in_show}/view`, `/link` — 200;
  `GET /webapp/files/{file_in_soc}/view` — **403 `file_forbidden`**; чужой личный —
  404 `file_not_found`; несуществующий — 404;
- `GET /webapp/files/search?q=…` не содержит файла из «Соцсети» и содержит файл из
  папки спектакля; `GET /webapp/files/list` — 200, только свои файлы;
- `GET /webapp/home/data` (или `/webapp/folders` + строка навигации) у `troupe`:
  «Файлы студии» есть в разделе «Личное»;
- прямая проверка через чат: `GET /files/{file_in_soc}` под `troupe` — 403
  `file_forbidden`; свой файл — 200.

**Труппа — запись запрещена в общие**:
- `POST /webapp/files/presign` с `folder_id` папки спектакля под `troupe` — 403
  `folder_forbidden` и ни одной новой строки `file_object`;
- `POST /webapp/files/commit` с `folder_id` папки спектакля — 403 до записи;
- `POST /webapp/files/link` с `folder_id` папки спектакля — 403;
- `POST /files/{id}/folder` своим файлом в папку спектакля — 403;
- `POST /webapp/folders`, `/webapp/folders/{show_sub}/rename`, `/delete` под
  `troupe` — 403 `folder_forbidden`;
- запись в **свою личную** папку под `troupe` — 200 (право `files.access`), но дерево
  общих папок от этого не расширяется.

**Мастер — запись в папки спектаклей**:
- `POST /webapp/files/presign` + `commit` в `Спектакли/Пурга/тексты` — 200, файл в
  `file_folder`, `scope='shared'`, личное место не изменилось;
- то же в папку `Соцсети` или `Хозяйство` — 403 `folder_forbidden`;
- то же в сам узел `Спектакли` или `Спектакли/Пурга` — 403 `folder_forbidden`
  (V-153 называет подпапки; §4.3);
- `POST /webapp/files/link` в `Спектакли/Пурга/заметки` — 200; в `Соцсети` — 403;
- `POST /webapp/folder/{show_sub}/order` под `master` — 200; под `master` на
  `Соцсети` — 403;
- `POST /webapp/folders/{show_sub}/rename`, `/delete`, `POST /webapp/folders` под
  `master` — 403 `folder_forbidden` (структура остаётся у `admin`/`org`);
- `POST /files/{id}/folder` (свой файл) в подпапку спектакля — 200, в `Соцсети` — 403;
- дерево `/webapp/folders?scope=shared` под `master`: строки `can_write=true` только у
  подпапок спектакля, `can_manage=false` у всех общих, `can_write=true` у своей личной
  в `scope=personal`.

**Организатор — чужой файл в общей папке (V-154)**:
- файл загружен `master` в `Спектакли/Пурга/тексты`;
- `POST /webapp/files/{id}/meta` под `org` (новое имя и описание) — 200, строка
  изменилась, аудит `file.meta` с актором-организатором и `before/after`;
- `DELETE /webapp/files/{id}` под `org` — 200, `deleted_at` стоит, `/webapp/files/{id}/view`
  — 404; аудит `file.delete`;
- тот же файл у `master` (не владелец? владелец — `master`; взять файл `admin`) —
  `master` получает 404 на `meta` и `delete`;
- `admin` на файл `master` в общей папке — 404 (V-154 не про админа);
- `org` на файл `master` в **личной** папке `master` — 404 (V-154 только общая);
- файл без активной общей папки (папка удалена или личный) — 404;
- `org` на своём файле — 200 (правило «своё можно всегда» не сломано).

**Ссылки Drive без папки (V-157)**:
- `POST /webapp/files/link` без `folder_id` (и с `folder_id: null`) — **400
  `folder_required`**, текст содержит «папке», `count(*) file_object` не изменился;
- неверный URL без папки — прежний 400 `link_not_https` / `link_host_not_allowed` /
  `link_not_parsed` (порядок §5.3);
- `folder_id` несуществующий — 404 `folder_not_found`; `folder_id` чужой личной —
  403 `folder_forbidden`;
- с `folder_id` личной папки — 200, `scope='personal'`; с `folder_id` подпапки
  спектакля под `master` — 200, `scope='shared'`;
- строка без папки, вставленная в БД до миграции, остаётся видна только автору
  (`/webapp/files/list`, `/webapp/files/search`), чужим — не видна.

**Старые данные и гранты**:
- `file_access` грант, выданный до 078, продолжает открывать админу личный файл
  (`/webapp/files/{id}/view` 200, `as_admin: true`);
- личная папка `master` и её файлы работают как раньше;
- файл, у которого снята связь с удалённой общей папкой (`scope='shared'`,
  `file_folder` пуст), не виден труппе и не правится `org`.

### 9.2. Существующие тесты, которые закрепляли старое поведение

Их нужно осознанно переписать, а не «подкрутить» под новый код (урок: тест может
закреплять нарушение дизайна):

| Файл / тест | Что утверждал | Что должно стать |
|---|---|---|
| `tests/integration/test_files_studio_roles.py::test_право_выдано_ровно_трём_ролям` | `files.access` ровно `{admin, org, master}` | `{admin, org, master, troupe}`; отдельная проверка `files.write` = `{admin, org, master}` |
| `tests/integration/test_files_studio_roles.py::test_раздел_открыт_трём_ролям_и_закрыт_студийцу` | `troupe` получает 403 на `/webapp/files/list` | `troupe` 200; «без права» проверять через `participant_capability_override allowed=false` |
| `tests/integration/test_files_studio_roles.py::test_строка_на_ещё_приходит_тем_же_трём_ролям` | у `troupe` нет строки `/webapp/files` | у `troupe` строка есть |
| `tests/integration/test_files_studio_roles.py::test_ссылка_на_просмотр_открыта_тем_же_трём_ролям` | `troupe` на своём файле получает 403 | 200 (свой файл); 403 `file_forbidden` — на чужом файле закрытой общей папки |
| `tests/integration/test_files_studio_roles.py::test_история_доступов_...` (строка про `troupe` 403) | 403 из-за отсутствия права | 404 `file_not_found` на чужой личный (FR-K8) или 200 на свой — по сценарию |
| `tests/integration/test_files_delete.py::test_роль_без_files_access_не_удаляет` | `troupe` 403 на удаление своего файла | отказ даёт только персонаж с `participant_capability_override allowed=false` (или без `files.access`); `troupe` своё удаляет 200 |
| `tests/integration/test_webapp_files_link_api.py` — все тесты, которые постят ссылку без `folder_id` (`test_адрес_принимается_и_становится_каноническим`, `test_дубль_*`, `test_удалённая_*`, `test_гонка_*`, `test_имя_и_путь_берутся_из_формы`) | ссылка без папки — 200 | добавить `folder_id` (личная/общая фикстура) в 200-сценарии; отдельным тестом — 400 `folder_required`; `test_описание_длиннее_500...` остаётся 422 (pydantic отбивает до обработчика) |
| `tests/integration/test_webapp_files_link_api.py:94` docstring «`folder_id` необязателен» | необязателен | обязателен; тест переименовать по смыслу |
| `tests/webapp/test_miniapp_files_rights.py::test_без_права_экран_говорит_у_кого_файлы`, `::test_без_права_кнопки_удаления_нет` | `troupe` — роль без права | стенд отдаёт 403 по отдельному тестовому заголовку; `troupe` открывает экран и видит дерево спектаклей |
| `tests/webapp/test_miniapp_files_rights.py` — параметр `WITH_RIGHT` | три роли | четыре роли + отдельные тесты «труппа видит только папки спектаклей» |
| `tests/webapp/server.py`: `NO_FILES_ACCESS_ROLES`, `_files_guard`, `stand_folders`, `stand_files_link`, матрица прав 1040–1070 | `troupe` 403; дерево одно для всех; ссылка без папки 200 | по §7 п. 5 |

`tests/smoke/test_cm07_files.py` проверяет чужие файлы и доступ к своему — прогнать;
если `troupe` в сценарии получает файл из общей папки «Спектакли», ожидание 403/404
заменить на фактическое по §4.4.

### 9.3. Признаки, по которым ревьюер принимает работу

1. Миграция `078` + ревизия, `gen_alembic_revisions.py --check` чист, повторный накат
   идемпотентен.
2. Все тесты §9.1 зелёные; тесты §9.2 переписаны, а не удалены (кроме дублей, если
   объяснено).
3. `env -u PYTHONPATH .venv/bin/python scripts/check_done.py` зелёный на ветке
   backend (`ruff`, `pytest`, инварианты, реестры).
4. Полнотекстовые/новые внешние провайдеры не появились, арендатор не получил ни
   строки в коде.

---

## 10. Точки правки

| Файл | Что |
|---|---|
| `db/init/078_files_roles.sql` + `services/tool-api/migrations/versions/078_files_roles.py` | схема прав (§3) |
| `services/tool-api/app/folders.py` | `has_cap`, `shared_show_visible_ids`, `exists_ancestor_with_project`, `can_write`, `can_read_shared`; фильтр и флаги в `tree`; `set_order` на `can_write`; `create`/`rename`/`remove` остаются на `can_manage`; комментарии к `SHARED_ROLES`/`can_manage` |
| `services/tool-api/app/files_store.py` | `file_in_active_shared_folder`, `can_edit_file`; `file_for_viewer` (общий файл — через папку), `file_for_reader`, `search_files`; `remove`, `update_meta` на `can_edit_file`; `link_drive` — `folder_required` после `parse_drive_url` |
| `services/tool-api/app/api/files.py` | `_upload_folder` → `can_write`; `_folder_readable` получает `conn` и `can_read_shared`; 403 `folder_forbidden` / `file_forbidden` вместо 404 там, где §4.4; флаги в дереве и `webapp_folder_files`; `webapp_files_link` — порядок §5.3; `/files` (чат) — те же проверки |
| `services/tool-api/app/agently/file_tools.py` | `folder_by_path` фильтрует общие через `can_read_shared`; `run_propose_move` → `can_write` |
| `services/tool-api/app/agent.py` | `apply_action` → `can_write` |
| `services/tool-api/app/webapp.py` | комментарий у `SECTIONS["files"]` и `SCREEN_CAPS` обновить (право то же, `troupe` теперь входит); код не меняется |
| `services/tool-api/app/pages/files*.py` | кнопки/форма/дерево по флагам API; «Без папки» из формы ссылки; действия `org` в папке |
| `services/tg-gateway/app/texts.py` | `CAP_TITLES["files.write"]` (человеческая подпись для «Могу:»); `files.access` остаётся «файлы» |
| `tests/webapp/server.py`, `tests/webapp/test_miniapp_files_rights.py`, `tests/integration/test_files_studio_roles.py`, `tests/integration/test_files_delete.py`, `tests/integration/test_webapp_files_link_api.py` | §9.2 |
| `docs/development/86-files-and-storage.md` | FR-K8/FR-K10 привести к решениям V-152…V-157: общие папки читаются не всеми ролями, а `admin`/`org`/`master` по V-039 (в) и `troupe` — только папки спектаклей; запись в общие папки — `files.write`; новый FR не заводить, править текст существующих строк и `docs/development/204` не переписывать |

---

## 11. Границы карты (чего НЕ делаем)

- **Арендаторы** (V-155): роли, права, экрана, папки «Хозяйство» для арендаторов не
  появляется. Внешний доступ к файлам — отдельное решение.
- **Полнотекст** (`file_text`, `search_tsv`, `websearch_to_tsquery`): не меняем;
  поиск только наследует видимость §4.4.
- **Внешние провайдеры** (Google, Яндекс.Диск): не подключаем, в Google не ходим;
  Яндекс.Диск в модель E4 по-прежнему не входит (`204` §8).
- **Чат как второй интерфейс «Файлов студии»**: команды `/files`, `/folders`, `/mkdir`,
  `/rename`, `/rmfolder`, `/order`, `/search`, `/zip` в gateway остаются под
  `admin.panel` (П-7, `_admin_only`); выдать их труппе/мастеру — не эта карта.
- **Права администратора на чужой файл**: V-154 про `org`; `admin` чужой файл не
  правит и не удаляет (только свой, чужой личный — через `access_grant`).
- **Управление структурой общих папок мастером**: `can_manage` для `master` остаётся
  `False`; создание/переименование/удаление общих папок — `admin`/`org`.
- **Бэкфилл старых ссылок Drive в папки**: не делаем (§8).
- **Дедупликация по `sha256`**: не меняем; следствие для удаления из общей папки
  названо в §4.5.
- **Миграция данных** `file_object.scope`: не чиним; истина — связь с активной общей
  папкой (§4.4).
- **Уборка брошенных загрузок (FR-K4) и сторож диска (FR-K15)**: отдельные карты,
  ролей не меняют.

---

## 12. Расхождения и принятые трактовки

1. **FR-K10 против 062 и V-152.** `docs/development/86` говорит «`troupe` только
   читает», а миграция `062` сняла у труппы `files.access` — то есть до 078 труппа не
   читала и общих файлов. После 078 труппа читает **только папки спектаклей**.
   Требование `86` надо привести к этому тексту в карте backend (§10), не заводить
   новый FR (иначе смоук-матрица получит строку без теста).
2. **Путь `/tools/files/*`.** Карточки и `docs/architecture/140` называют чат-маршруты
   `/tools/files/*`, фактически в `services/tool-api/app/api/files.py` объявлены
   `/files/*` и `/folders/*`. В этой спеке и в тестах — фактические пути.
3. **Граница записи мастера.** V-153 называет подпапки папки спектакля («заметки,
   музыка, шумы, тексты, партитуры»). Спекой принято: мастер пишет в любую папку
   **строго внутри** узла «Спектакли/<спектакль>» (включая вложенные подпапки), но не в
   сам узел спектакля и не в «Спектакли», «Соцсети», «Хозяйство», «Документы». Если
   владелец захочет иначе — это одна строка правила в §4.3 и тест, не переделка всей
   карты.
4. **Труппа и своя личная папка.** V-152 ограничивает **общие** папки; `files.access`
   — это вход и личная запись, и он у труппы теперь есть (вариант V-152 (г)
   «отдельное право чтения без записи» владелец не выбрал). Следствие: труппа видит
   свои файлы в «Моих файлах», может класть в свою личную папку и удалять своё; писать
   в общие папки не может. Если это лишнее — отдельное решение владельца о втором
   праве, не эта спека.
5. **403 на закрытый общий файл/папку.** FR-K8 требует неразличимости «чужой личный
   = несуществующий» (404). Для общей папки вне видимости труппы принят явный 403
   `folder_forbidden`/`file_forbidden` — как просит приёмка backend-карты («403, а не
   пустой список»); существование личных файлов по-прежнему не подтверждается.
6. **«Папка спектакля» — по `project_id`, не по пути.** Путь может быть переименован
   `admin`; `project_id` — ссылка на проект. Удаление проекта обнуляет `project_id`
   (`on delete set null`) — поддерево перестаёт быть спектаклем и скрывается от
   труппы; это безопасное поведение, не баг.
7. **Сервер решает, экран показывает.** Флаги `can_write`/`can_manage`/`owner`/
   `can_edit`/`can_delete` приходят в ответах API; браузер не пересчитывает роли и
   права сам (иначе экран и API разойдутся, как это уже было с `files.access`).

---

## 13. Проверка перед сдачей реализации

```bash
# схема и ревизия
env -u PYTHONPATH .venv/bin/python scripts/gen_alembic_revisions.py --check
env -u PYTHONPATH .venv/bin/alembic -c alembic.ini heads

# гейт
env -u PYTHONPATH .venv/bin/python scripts/check_done.py

# точечно — новые и переписанные тесты
env -u PYTHONPATH .venv/bin/python -m pytest \
  tests/integration/test_files_roles_migration.py \
  tests/integration/test_files_roles_e15.py \
  tests/integration/test_files_studio_roles.py \
  tests/integration/test_files_delete.py \
  tests/integration/test_webapp_files_link_api.py \
  tests/integration/test_folders.py \
  tests/integration/test_webapp_files_upload_folder.py \
  tests/integration/test_webapp_files_meta.py \
  tests/integration/test_webapp_files_search.py \
  -q

# браузерный контур Mini App (стенд обновлён по §7 п. 5)
SVOI_WEBAPP_TESTS=1 .venv/bin/python -m pytest tests/webapp -q --browser chromium
```

**Что остаётся риском:**

- после 078 труппа впервые получит доступ к экрану; сколько людей и какие файлы
  окажутся в папках спектаклей на проде, эта спека не измеряла (на 21.12.2026 в
  дизайне зафиксировано 5 спектаклей и 8 человек труппы; перед выкатом стоит
  посмотреть, нет ли в «Спектакли/<спектакль>» файлов, которые не для всех);
- `move` файла и порядок треков мастером меняют вид общей папки для всех — если
  владелец захочет «только загрузка, без порядка», это сужение `can_write` в одном
  месте;
- удаление `org` чужих файлов в общей папке безвозвратно для автора (мягкая метка,
  восстановление из UI не предусмотрено и раньше) — V-154 это прямо разрешил.

---

## 14. Источники

- `docs/development/204-e4-2-files-roles-design.md` — дизайн ролевой части.
- `docs/reports/74-questions.md` — `V-152`…`V-157` (21.12.2026), `V-039`, `V-123`…`V-125`.
- `docs/development/192-e4-files-spec.md` — модель файлов, §6.3, §6.6, §6.10, §7, §15.
- `docs/development/86-files-and-storage.md` — FR-K8…FR-K13.
- `docs/architecture/140-master-role.md` — §6 (роль `master`; `/tools/files/*` — поправка §12).
- `db/init/008_rbac_capabilities.sql`, `046_files_folders.sql`, `054_folder_roots.sql`,
  `062_files_studio_access.sql`, `073_files_two_locations.sql`.
- `services/tool-api/app/folders.py`, `files_store.py`, `api/files.py`,
  `agently/file_tools.py`, `agent.py`, `webapp.py`, `core.py` (база `1727926`).
