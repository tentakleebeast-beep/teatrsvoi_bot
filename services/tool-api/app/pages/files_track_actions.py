"""Действия над файлом в папке: имя, описание, удаление (V-154, docs/development/205 §7.3).

Пуск решает сервер: в строках `GET /webapp/folder/{id}/files` приходят `owner`,
`can_edit`, `can_delete`. Организатор в активной общей папке правит и удаляет чужой
файл, владелец — свой; педагог и труппа на чужом файле получают 404 и кнопок не видят.
Экран прав не пересчитывает: есть флаг — есть действие (docs/development/205 §12 п. 7).

Вынесено отдельным модулем: порог `test_webapp_pages_split.py` — 400 строк на модуль,
а `files_folder.py` уже держит плеер, очередь и поиск по папке. Скрипт подклеивается к
странице папки и живёт в общем замыкании CORE (`$`, `el`, `api`, `problem`, `sheet`).

Обоснование: V-154 `docs/reports/74-questions.md`, docs/development/205 §4.5, §5.1.
"""

from __future__ import annotations

SCRIPT = r"""
  // --- действия над файлом в папке (V-154) ------------------------------------
  function trackNote(text, bad) {
    var box = $("status");
    if (!box) return;
    box.textContent = text || "";
    box.className = bad ? "ui-alert" : "ui-small ui-muted";
  }

  // Кнопка «…» у строки: только если сервер разрешил правку или удаление.
  function trackActionsNode(track) {
    if (!(track.can_edit === true || track.can_delete === true)) return null;
    var button = el("button", "ui-btn ui-btn--sm ui-btn--icon");
    button.type = "button";
    button.setAttribute("aria-label", "Действия с файлом: " + track.name);
    button.appendChild(iconSvg("ui-i-more"));
    button.addEventListener("click", function (event) {
      event.stopPropagation();
      trackMenu(track);
    });
    return button;
  }

  function saveTrackMeta(track, payload) {
    api("/webapp/files/" + track.id + "/meta", payload).then(function (res) {
      if (res.status !== 200) { trackNote(problem(res), true); return; }
      closeSheet();
      var saved = (res.body && res.body.file) || {};
      trackNote("Сохранено: " + (saved.name || track.name), false);
      loadFolder();
    });
  }

  function askRenameTrack(track) {
    var body = el("div", "files-confirm");
    var field = el("div", "ui-field");
    var label = el("label", "ui-field__label", "Название");
    label.setAttribute("for", "track-name");
    var input = el("input", "ui-input");
    input.id = "track-name";
    input.type = "text";
    input.maxLength = 200;
    input.value = track.name || "";
    field.appendChild(label);
    field.appendChild(input);
    body.appendChild(field);
    sheet("Имя файла", body, [
      { label: "Переименовать", primary: true, onTap: function () {
        var field = $("track-name");
        var name = String((field && field.value) || "").trim();
        if (!name) { trackNote("Название не может быть пустым.", true); return; }
        saveTrackMeta(track, { name: name });
      } },
      { label: "Отмена" }
    ]);
  }

  function askDescribeTrack(track) {
    var body = el("div", "files-confirm");
    var field = el("div", "ui-field");
    var label = el("label", "ui-field__label", "Что это");
    label.setAttribute("for", "track-description");
    var input = el("textarea", "ui-input");
    input.id = "track-description";
    input.rows = 3;
    input.maxLength = 500;
    input.value = track.description || "";
    field.appendChild(label);
    field.appendChild(input);
    body.appendChild(field);
    sheet("Описание файла", body, [
      { label: "Сохранить", primary: true, onTap: function () {
        var field = $("track-description");
        var text = String((field && field.value) || "").trim();
        saveTrackMeta(track, { description: text || null });
      } },
      { label: "Отмена" }
    ]);
  }

  function askDeleteTrack(track) {
    var body = el("div", "files-confirm");
    body.appendChild(el("p", "ui-text",
      track.name + " исчезнет из списка, из папок и из архива. Вернуть кнопкой нельзя."));
    sheet("Удалить файл?", body, [
      { label: "Отмена" },
      { label: "Удалить", danger: true, onTap: function () {
        api("/webapp/files/" + track.id, { method: "DELETE" }).then(function (res) {
          if (res.status !== 200) { trackNote(problem(res), true); return; }
          closeSheet();
          trackNote("Файл удалён: " + track.name, false);
          loadFolder();
        });
      } }
    ]);
  }

  function trackMenu(track) {
    var body = el("div", "files-confirm");
    body.appendChild(el("p", "ui-text", track.name));
    var buttons = [];
    if (track.can_edit === true) {
      buttons.push({ label: "Переименовать", keepOpen: true,
                     onTap: function () { closeSheet(); askRenameTrack(track); } });
      buttons.push({ label: "Описание", keepOpen: true,
                     onTap: function () { closeSheet(); askDescribeTrack(track); } });
    }
    if (track.can_delete === true) {
      buttons.push({ label: "Удалить", danger: true, keepOpen: true,
                     onTap: function () { closeSheet(); askDeleteTrack(track); } });
    }
    buttons.push({ label: "Отмена" });
    sheet("Файл «" + track.name + "»", body, buttons);
  }
"""
