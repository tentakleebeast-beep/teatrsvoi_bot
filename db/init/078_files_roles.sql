-- 078: ролевой доступ к файлам E4-2 (V-152, V-153, V-156, docs/development/205).
--
-- Зачем. Решения владельца 21.12.2026 (docs/reports/74-questions.md):
--   V-156 — вводим право `files.write` на запись в общие папки: admin, org и master
--           (master — только внутрь папки спектакля, V-153);
--   V-152 — труппа снова видит «Файлы студии», но только общие папки спектаклей:
--           миграция 062 снимала у неё `files.access`, теперь связь возвращается.
--
-- `files.access` остаётся правом входа и чтения: его теперь имеют admin, org, master
-- и troupe. Кто что видит и куда пишет — решают предикаты `folders.can_read_shared`,
-- `folders.can_write`, `files_store.can_edit_file`, а не эта миграция.
--
-- Номер. Максимум по всем веткам и `refs/remotes` — 077 (`077_event_participant.sql`),
-- поэтому следующий свободный — 078. Пропусков нет.
--
-- Идемпотентно: повторный накат не меняет ни строк, ни чисел (`on conflict do nothing`).
-- Откат (если понадобится):
--   delete from rbac_role_capability
--    where capability = 'files.write'
--       or (role = 'troupe' and capability = 'files.access');
--   delete from rbac_capability where code = 'files.write';
-- Точечные выдачи `participant_capability_override` для `files.write` исчезнут по
-- `on delete cascade` вместе с кодом права. Откат допустим до того, как люди начали
-- пользоваться записью в общие папки; после — это уже отзыв права, а не откат схемы.
-- Прод обновляет владелец отдельной картой деплоя, эта карта на прод не ходит.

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

select role, capability
  from rbac_role_capability
 where capability in ('files.access', 'files.write')
 order by capability, role;
