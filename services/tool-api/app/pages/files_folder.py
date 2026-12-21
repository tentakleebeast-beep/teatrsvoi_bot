"""Экран «Папка»: файлы папки, порядок, прослушивание и архив (Ш-08, А3).

Вынесен из `pages/files.py` отдельным модулем: экран файлов вырос (загрузка, список,
удаление), а порог `test_webapp_pages_split.py` — ~400 строк на модуль страниц. Разделение
по смыслу: `files.py` — «Файлы» и действия в списке, этот модуль — сама папка.

С А3 (docs/development/150) папка больше не «плейлист»: в ней лежат картинки и pdf, и
играет только звук. Правила:

* «Слушать всё» видна, только если в папке есть `audio`; `<audio controls>` создаётся
  при первом воспроизведении, а в статической разметке его нет;
* нажатие на строку `audio` играет, на любую другую — открывает `/webapp/file?id=N`;
  стрелки порядка остаются у всех строк (порядок — свойство папки, не вида), но только
  если сервер выдал `folder.can_write`;
* «Скачать» в строке отдаёт один файл ссылкой на хранилище; архива в Mini App нет —
  его забирают командой `/zip` в чате (V-052 а);
* порядок треков — только при `folder.can_write`, а «Переименовать / Описание / Удалить»
  в строке — по флагам `can_edit`/`can_delete` (docs/development/205 §4.3, §7.3). Сами
  действия живут в `files_track_actions.py`; закрытая общая папка экран не рисует вовсе.

Помощники (`$`, `el`, `api`, `problem`, `status`, `auth`) приходят из CORE и живут в
общем замыкании страницы — скрипт просто подклеивается к `files.py`.
"""

from __future__ import annotations

import json

from app.file_kind import CHIP_LABELS, KIND_WORDS
from app.pages import files_actions, files_grid, files_track_actions, layout
from app.pages.admin_core import CORE

_BODY_FOLDER = files_actions.EMPTY_FOLDER + """
<p class="ui-small ui-muted" id="subtitle">считаю</p>
<div class="ui-field">
  <label class="ui-field__label" for="q">Поиск в папке</label>
  <input class="ui-input" id="q" type="search" maxlength="200"
         placeholder="Имя, папка или тип" autocomplete="off">
</div>
<div class="ui-actions files-chips" id="chips"></div>
<p class="ui-small ui-muted" id="now" hidden></p>
<div class="ui-list" id="tracks"></div>
<div id="player-slot"></div>
<div class="ui-actions files-actions">
  <button class="ui-btn ui-btn--primary ui-btn--block" type="button" id="play-all" hidden>Слушать всё</button>
</div>
<p class="ui-small ui-muted" id="status"></p>
"""

_SCRIPT_FOLDER = r"""
  var folderId = Number(new URLSearchParams(location.search).get("id"));
  var tracks = [];
  var current = -1;
  // Порядок и действия над содержимым решает сервер (`folder.can_write`, docs 205 §4.3):
  // труппа в общих папках только читает, мастер пишет внутри папки спектакля и выше не лезет.
  var folderCanWrite = false;
  // Поиск внутри папки идёт с `folder=<полный путь этой папки>`: это и есть ответ на
  // вопрос «что в папке Пурга», включая её подпапки (docs/development/192 §8.3).
  var folderPath = "";
  var searchQ = "";
  var searchKind = "";
  var searchStorage = "";
  var searchTimer = null;

  function filterActive() { return Boolean(searchQ || searchKind || searchStorage); }

  function mmss(seconds) {
    if (!seconds) return "";
    var total = Math.round(Number(seconds));
    return Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0");
  }

  function isAudio(track) { return track.kind === "audio" && track.storage !== "drive"; }
  function isExternal(track) { return track.storage === "drive"; }

  // Первый звук после `from`: «Слушать всё» и `ended` идут только по звуку,
  // картинки и документы в очередь воспроизведения не попадают (6.5).
  function nextAudio(from) {
    for (var i = from + 1; i < tracks.length; i += 1) {
      if (isAudio(tracks[i])) return i;
    }
    return -1;
  }

  function firstAudio() {
    for (var i = 0; i < tracks.length; i += 1) {
      if (isAudio(tracks[i])) return i;
    }
    return -1;
  }

  function trackRow(track, index) {
    var node = el("div", "ui-row");
    if (isExternal(track)) node.classList.add("ui-row--external");
    var main = el("span", "ui-row__main");
    // Без своего номера: порядок видно по месту в списке и стрелками, а в именах
    // треков часто уже стоит «01 …» — два номера подряд читались как ошибка.
    main.appendChild(el("span", "ui-row__title", track.name));
    var meta = [isExternal(track) ? "в Drive" : mmss(track.duration_sec),
                track.kind_word || "файл"];
    if (index === current) meta.unshift("играет");
    main.appendChild(el("span", "ui-row__meta", meta.filter(Boolean).join(" \u00b7 ")));
    node.appendChild(main);

    // Действия над файлом — по флагам сервера (docs/development/205 §5.1, §7.3):
    // `can_edit`/`can_delete` истинны у владельца и у организатора на чужом файле
    // в активной общей папке. Недоступное действие на экране не показываем.
    // Ставим до ветки ссылок: организатор правит и ссылку на Drive в общей папке.
    var actions = trackActionsNode(track);
    if (actions) node.appendChild(actions);

    if (isExternal(track)) {
      // Ссылка на Drive — ссылка, а не плеер: байтов у нас нет, `url` пуст,
      // скачивание ответило бы 409 (docs/development/192 §8.5).
      var open = el("button", "ui-btn ui-btn--sm ui-btn--primary", "Открыть");
      open.type = "button";
      open.setAttribute("aria-label", "Открыть в Drive: " + track.name);
      open.addEventListener("click", function (event) {
        event.stopPropagation();
        openDownload(track.open_url || track.drive_url || "");
      });
      node.appendChild(open);
      node.addEventListener("click", function () {
        openDownload(track.open_url || track.drive_url || "");
      });
      return node;
    }

    // «Скачать» в строке: 44×44 со встроенной SVG-стрелкой в лоток. Символ U+2B07
    // запрещён тестом на эмодзи на экранах файлов, поэтому иконка нарисована.
    var download = el("button", "ui-btn ui-btn--sm ui-btn--icon");
    download.type = "button";
    download.setAttribute("aria-label", "Скачать");
    download.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none"'
      + ' stroke="currentColor" stroke-width="2" stroke-linecap="round"'
      + ' stroke-linejoin="round" aria-hidden="true">'
      + '<path d="M12 4v10M8 10l4 4 4-4M5 19h14"/></svg>';
    download.addEventListener("click", function (event) {
      event.stopPropagation();
      downloadOne(track);
    });
    node.appendChild(download);

    // Стрелки порядка — только при `can_write`: без права они обещают 403.
    if (folderCanWrite) {
      var order = el("span", "ui-track__order");
      var up = el("button", "ui-btn ui-btn--sm ui-btn--icon", "\u2191");
      up.type = "button";
      up.setAttribute("aria-label", "Выше");
      up.disabled = index === 0;
      up.addEventListener("click", function (event) { event.stopPropagation(); move(index, -1); });
      var down = el("button", "ui-btn ui-btn--sm ui-btn--icon", "\u2193");
      down.type = "button";
      down.setAttribute("aria-label", "Ниже");
      down.disabled = index === tracks.length - 1;
      down.addEventListener("click", function (event) { event.stopPropagation(); move(index, 1); });
      order.appendChild(up);
      order.appendChild(down);
      node.appendChild(order);
    }

    // Звук играет, всё остальное открывает свой экран (6.4). Стрелки порядка
    // гасят всплытие сами, поэтому нажатие на них сюда не доходит.
    node.addEventListener("click", function () {
      if (isAudio(track)) { play(index); return; }
      location.href = "/webapp/file?id=" + track.id;
    });
    return node;
  }

  function render() {
    var list = $("tracks");
    clear(list);
    var hasAudio = firstAudio() >= 0;
    if (!tracks.length) {
      list.appendChild(empty("В папке пока пусто",
        "Файлы появятся, когда их положат в папку из бота."));
      toggle($("play-all"), false);
      return;
    }
    tracks.forEach(function (track, index) { list.appendChild(trackRow(track, index)); });
    // Файлы есть, звука нет — папка из одних pdf: ни кнопки, ни плеера (6.1).
    toggle($("play-all"), hasAudio);
  }

  // Плеер создаётся при первом воспроизведении: папка без звука его не заводит,
  // а в статической разметке плеера нет вовсе (6.2).
  function player() {
    var node = $("player");
    if (node) return node;
    node = document.createElement("audio");
    node.id = "player";
    node.controls = true;
    node.preload = "none";
    node.addEventListener("ended", function () {
      var next = nextAudio(current);
      if (next >= 0) { play(next); return; }
      current = -1;
      render();
    });
    $("player-slot").appendChild(node);
    return node;
  }

  function play(index) {
    var track = tracks[index];
    if (!track || !isAudio(track)) return;
    if (!track.url) { status("Ссылка на трек не выдана — попробуйте ещё раз.", true); return; }
    var audio = player();
    current = index;
    audio.src = track.url;
    audio.play().catch(function () {
      status("Нажмите ещё раз: браузер ждёт действия человека.", true);
    });
    $("now").hidden = false;
    $("now").textContent = "Играет: " + (index + 1) + ". " + track.name;
    render();
  }

  function move(index, delta) {
    var target = index + delta;
    if (target < 0 || target >= tracks.length) return;
    var copy = tracks.slice();
    var swap = copy[index];
    copy[index] = copy[target];
    copy[target] = swap;
    tracks = copy;
    render();
    api("/webapp/folder/" + folderId + "/order",
        { file_ids: tracks.map(function (track) { return track.id; }) })
      .then(function (res) {
        if (res.status !== 200) status(problem(res), true);
      });
  }

  // Один файл открывается ссылкой на хранилище: в Telegram — `tg.openLink`,
  // вне Telegram — новая вкладка. Ни `fetch` байтов, ни `blob:`, ни `a.click`:
  // именно этот путь даёт чёрный экран в WKWebView (docs/development/151 §2.3–2.4).
  // Ссылка свежая на каждое нажатие — подпись живёт 15 минут.
  function openDownload(url) {
    if (tg && tg.openLink) { tg.openLink(url); return; }
    if (!window.open(url, "_blank")) {
      status("Браузер не открыл ссылку. Нажмите «Скачать» ещё раз.", true);
    }
  }

  // Текст отказа по коду конверта: `problem()` на 404 даёт общее «не нашли»,
  // а человеку нужно знать, что файл удалён или не доехал до хранилища (§6).
  function downloadRefusal(res) {
    var code = (res.body && res.body.code) || "";
    if (code === "file_not_found") return "Файл не найден. Возможно, его удалили.";
    if (code === "file_not_uploaded") return "Файл не долетел до хранилища — загрузите заново.";
    if (code === "file_cold_missing") return "Файл не найден ни в хранилище, ни в архиве.";
    if (code === "capability_required") {
      return "Файлы студии открыты по праву «файлы» — его выдаёт администратор.";
    }
    if (code === "file_forbidden") return "Этот файл закрыт: папка вам недоступна.";
    return problem(res);
  }

  function downloadOne(track) {
    if (!track || !track.id) return;
    api("/webapp/files/" + track.id + "/link").then(function (res) {
      if (res.status === 200) {
        // Наш экран не узнает, началось ли скачивание: `openLink` результата
        // не возвращает. Поэтому «готово» не пишем — только нейтральное.
        status("Открываю в браузере — файл сохранится в «Загрузки».", false);
        openDownload(res.body.url);
        return;
      }
      // 5xx и обрыв — одно сообщение на аварию даёт баннер оболочки (V-047 а).
      if (res.status === 0 || res.status >= 500) { status("", false); return; }
      status(downloadRefusal(res), true);
    });
  }

  // --- поиск внутри папки: тот же `/webapp/files/search` с `folder=<путь> -----------
  function chips() {
    var holder = $("chips");
    if (!holder) return;
    clear(holder);
    var items = [{ label: "Все", kind: "", storage: "" }];
    fileKindWords.forEach(function (word) {
      items.push({ label: fileChipLabels[word] || word, kind: word, storage: "" });
    });
    items.push({ label: "Ссылки", kind: "", storage: "drive" });
    items.forEach(function (item) {
      var chip = el("button", "ui-btn ui-btn--sm", item.label);
      chip.type = "button";
      if (item.kind === searchKind && item.storage === searchStorage) {
        chip.classList.add("ui-btn--primary");
      }
      chip.addEventListener("click", function () {
        searchKind = item.kind;
        searchStorage = item.storage;
        chips();
        reloadResults();
      });
      holder.appendChild(chip);
    });
  }

  function searchFolder() {
    var parts = ["folder=" + encodeURIComponent(folderPath)];
    if (searchQ) parts.push("q=" + encodeURIComponent(searchQ));
    if (searchKind) parts.push("kind=" + encodeURIComponent(searchKind));
    if (searchStorage) parts.push("storage=" + encodeURIComponent(searchStorage));
    api("/webapp/files/search?" + parts.join("&")).then(function (res) {
      if (res.status !== 200) { status(problem(res), true); return; }
      tracks = res.body.data || [];
      $("subtitle").textContent = "Найдено: " + tracks.length;
      render();
    });
  }

  function reloadResults() {
    if (!folderId || !folderPath) return;
    if (filterActive()) { searchFolder(); return; }
    loadFolder();
  }

  function loadFolder() {
    api("/webapp/folder/" + folderId + "/files").then(function (res) {
      if (res.status === 403) {
        // Закрытая общая папка (docs/development/205 §4.4): словом, а не общим «нет прав».
        // Экран такую папку не рисует: ни поиска по ней, ни чипов, ни строк.
        var code = (res.body && (res.body.code || res.body.error)) || "";
        var closed = code === "folder_forbidden";
        $("subtitle").textContent = closed ? "Эта папка закрыта." : downloadRefusal(res);
        if (closed) {
          $("q").closest(".ui-field").hidden = true;
          $("chips").hidden = true;
          clear($("tracks"));
          $("tracks").appendChild(empty("Папка закрыта",
            "Эта общая папка недоступна. Откройте «Файлы» и выберите другую."));
          toggle($("play-all"), false);
        }
        return;
      }
      if (res.status !== 200) { $("subtitle").textContent = problem(res); return; }
      var folder = res.body.folder || {};
      folderPath = folder.path || "";
      // Порядок треков и прочие действия над содержимым — только при `can_write`
      // (docs/development/205 §4.3, §7.3). Флаг серверный; нет флага — прежнее поведение.
      folderCanWrite = folder.can_write !== false;
      tracks = res.body.data || [];
      // «Трек» про картинки и pdf врёт: в папке теперь лежит всё, что угодно (6.7).
      $("subtitle").textContent = (folder.path || "Папка") + " \u00b7 "
        + tracks.length + " " + plural(tracks.length, "файл", "файла", "файлов");
      render();
    });
  }

  $("q").addEventListener("input", function () {
    var value = ($("q").value || "").trim();
    if (value === searchQ) return;
    searchQ = value;
    if (searchTimer) clearTimeout(searchTimer);
    searchTimer = setTimeout(reloadResults, 250);
  });
  $("q").addEventListener("change", function () {
    searchQ = ($("q").value || "").trim();
    reloadResults();
  });

  $("play-all").addEventListener("click", function () {
    var index = firstAudio();
    if (index >= 0) play(index);
  });

  chips();
  auth().then(function (denied) {
    // Имя не `problem`: ниже вызывается помощник `problem(res)` — параметр
    // с тем же именем его бы затенил.
    if (denied) { status(denied, true); return; }
    if (!folderId) {
      // Без `?id=` экран не тупик: сказано, откуда папки берутся, и есть путь в «Файлы».
      $("subtitle").hidden = true;
      $("no-folder").hidden = false;
      return;
    }
    loadFolder();
  });
"""

FOLDER_PAGE = layout.page("Папка", _BODY_FOLDER, back="/webapp/files", head=files_actions.STYLE,
                          scripts="<script>\n" + CORE
                          + "var fileKindWords = " + json.dumps(list(KIND_WORDS), ensure_ascii=False)
                          + ";\nvar fileChipLabels = "
                          + json.dumps(dict(CHIP_LABELS), ensure_ascii=False)
                          + ";\n" + files_grid.ICON_FOR + files_grid.SCRIPT
                          + files_track_actions.SCRIPT
                          + _SCRIPT_FOLDER + "\n})();\n</script>")
