-- 079: боевая копия события бота и момент переноса (V-145…V-148, docs/development/206 §8).
--
-- Зачем. До этой карты перенос черновика в боевой календарь делал человек, и бот узнавал
-- о нём только по маркеру `svoi_event_id` в боевом событии (`calendar_sync`), выбрасывая
-- id боевой копии в аудит. С автопереносом (08:00 Europe/Samara) бот обязан помнить:
--   * `gcal_live_event_id` — id своей боевой копии: по нему прогон видит «событие уже
--     в боевом» (усыновление вместо второго `insert`), по нему же отчитывается об
--     удалении события в боевом (`event_live_missing`);
--   * `promoted_at` — когда событие попало в боевой: повторный прогон в тот же день
--     ничего не делает, а «менялось ли с создания» сравнивается с `created_at`.
--
-- Индекс не заводится: таблица событий — сотни строк, выборка по `promoted_at` идёт в
-- прогоне один раз (ponytail: YAGNI до жалобы на скорость).
--
-- Бэкфилла нет: события, перенесённые человеком до карты, остаются с
-- `gcal_calendar_id = 'read'` и `promoted_at = null` — историю переносов не
-- восстанавливаем, отчёт показывает работу бота, а не прошлое.
--
-- Номер. Максимум по всем веткам и `refs/remotes` — 078 (`078_files_roles.sql`),
-- поэтому следующий свободный — 079. Пропусков нет.
--
-- Идемпотентно: `add column if not exists` не меняет уже накатанную схему.
-- Откат (если понадобится):
--   alter table event_plan drop column if exists gcal_live_event_id,
--                          drop column if exists promoted_at;
-- Прод обновляет владелец отдельной картой деплоя, эта карта на прод не ходит.

begin;

alter table event_plan add column if not exists gcal_live_event_id text;
alter table event_plan add column if not exists promoted_at timestamptz;

comment on column event_plan.gcal_live_event_id is
    'id боевой копии события бота; null — боевой копии нет (docs/development/206 §8)';
comment on column event_plan.promoted_at is
    'когда событие попало в боевой календарь (ботом или усыновлением); null — не попадало';

commit;
