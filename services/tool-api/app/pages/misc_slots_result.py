"""Результат поиска окон: карточка окна и пустой ответ (docs/development/201 §9).

Кусок экрана «Поиск окон», вынесенный отдельным модулем: `misc_slots.py`
конкатенирует `RESULT_BODY` и `RESULT_SCRIPT` в общее замыкание страницы, как
`misc_slots_time` и `misc_slots_discipline`. Своих правил «половина» у экрана
нет: `confirmed`, `required` и `conditional` приходят с сервера, экран их только
печатает. Пустой ответ показывает `explain.text` — экран и чат говорят словами
сервера, а не каждый своими.
"""

from __future__ import annotations

RESULT_BODY = """
<section class="ui-section" id="mode-section">
  <div class="ui-section__head"><h2 class="ui-section__title">Режим</h2></div>
  <div class="ui-chips" id="modes">
    <button class="ui-chip ui-chip--on" type="button" data-mode="all">весь состав</button>
    <button class="ui-chip" type="button" data-mode="max_free">максимум свободных</button>
  </div>
</section>
"""

RESULT_SCRIPT = r"""
  var mode = "all";

  /* Заголовки пустого ответа по коду причины (docs/development/201 §9.3).
     Своих слов у экрана нет: тексты приходят с сервера полем `explain.text`. */
  var REASON_TITLES = {
    venue_unknown: "Занятость зала неизвестна",
    no_marks: "Никто не отметился",
    all_busy: "Свободного часа нет",
    too_short: "Окна короче, чем нужно",
    too_few_present: "Людей меньше порога",
    subject_assumed: "Не понял, для кого"
  };

  function personName(id) {
    var person = people.filter(function (item) { return item.id === Number(id); })[0];
    return person ? person.display_name : String(id);
  }

  function drawModes() {
    Array.prototype.forEach.call(document.querySelectorAll("#modes .ui-chip"),
      function (chip) {
        chip.classList.toggle("ui-chip--on", chip.getAttribute("data-mode") === mode);
      });
  }

  function windowCard(item, index) {
    var card = make("article", "ui-card");
    var day = item.day || item.date;
    var from = pad2(Number(item.from_hour != null ? item.from_hour : item.from || 0));
    var to = pad2(Number(item.to_hour != null ? item.to_hour : item.to || 0));
    card.appendChild(make("h3", "ui-h2",
      shortDate(day) + ", " + from + ":00–" + to + ":00"));

    if (isRental()) {
      /* Аренда: решает зал. Свои люди (администратор, сопровождение) — только
         если их отметили: тогда сервер считает аренду с персоналом (docs/architecture/42 §10.3). */
      var hall = "зал свободен";
      var rental = item.present || [];
      var gone = item.absent || [];
      if (rental.length) { hall += ", свои свободны: " + rental.length; }
      if (gone.length) {
        hall += ", не смогут: " + gone.map(personName).join(", ");
      }
      card.appendChild(make("span", "ui-text", hall));
    } else {
      /* Число берётся из окна: `required` — участники расчёта окна, а не все
         люди экрана. Вычитание `people.length − unknown` завышало бы число. */
      var total = item.required != null ? Number(item.required) : people.length;
      var confirmed = item.confirmed != null
        ? Number(item.confirmed)
        : Math.max(0, total - (item.unknown || []).length);
      var line = "свободны " + confirmed + " из " + total;
      if (item.conditional) { line += " · условное"; }
      card.appendChild(make("span", "ui-text", line));

      var joining = item.joining || [];
      if (joining.length) {
        card.appendChild(make("span", "ui-small ui-muted", "подойдут позже: "
          + joining.map(function (entry) {
              return personName(entry && entry.id != null ? entry.id : entry);
            }).join(", ")));
      }
      var unknown = item.unknown || [];
      if (unknown.length) {
        card.appendChild(make("span", "ui-small ui-muted",
          "не отметились: " + unknown.map(personName).join(", ")));
      }
      var absent = item.absent || [];
      if (absent.length) {
        card.appendChild(make("span", "ui-small ui-muted",
          "не смогут: " + absent.map(personName).join(", ")));
      }
    }

    /* Назначение — событие студии (С1). Для арендатора записи нет: зал сдаётся
       договором, а не репетицией в календаре. */
    if (!isRental()) {
      var assignButton = make("button", "ui-btn ui-btn--sm", "Назначить");
      assignButton.type = "button";
      assignButton.addEventListener("click", function () { confirmAssign(item, index); });
      card.appendChild(assignButton);
    }
    return card;
  }

  function confirmAssign(item, index) {
    var day = item.day || item.date;
    var from = Number(item.from_hour != null ? item.from_hour : item.from || 0);
    var to = Number(item.to_hour != null ? item.to_hour : item.to || 0);
    var label = shortDate(day) + ", " + pad2(from) + ":00–" + pad2(to) + ":00";
    /* Личное время участия (V-134) — по желанию, пусто значит всё событие. */
    var ids = chosen("must").concat(chosen("optional"));
    var picked = people.filter(function (person) { return ids.indexOf(person.id) >= 0; });
    var body = make("div");
    body.appendChild(make("p", "ui-text", "Появится событие в календаре, участники "
      + "получат уведомление. Занятость и зал проверятся ещё раз."));
    var fields = windowFields(picked);
    body.appendChild(fields);
    SVOI.sheet({
      title: "Назначить на " + label + "?",
      body: body,
      actions: [
        { label: "Отмена" },
        { label: "Назначить", primary: true,
          onTap: function () { assign(item, index, label, fields, picked); } },
      ],
    });
  }

  async function assign(item, index, label, fields, picked) {
    var day = item.day || item.date;
    var participants = chosen("must").concat(chosen("optional"));
    var windows = collectWindows(fields, picked);
    if (windows.error) {
      SVOI.toast(windows.error);
      return;
    }
    var preview = await api("/webapp/preview", {
      kind: kind, date: day,
      from_hour: Number(item.from_hour != null ? item.from_hour : item.from || 0),
      to_hour: Number(item.to_hour != null ? item.to_hour : item.to || 0),
      participants: participants,
      windows: windows.windows,
      // Тренинг несёт дисциплину мастера: без неё сервер добавлял бы всех педагогов
      // и не мог проверить «вы ведёте этот предмет» (140 §4.3).
      discipline: kind === "training" && discipline ? discipline : null,
      persist: true,
    });
    if (!preview.body.ok || !preview.body.proposal_id) {
      var reason = (preview.body.errors || [])[0];
      SVOI.toast(reason && reason.text ? reason.text : "Не назначилось. Попробуйте ещё раз.");
      return;
    }
    var result = await api("/webapp/assign", { proposal_id: preview.body.proposal_id });
    if (result.body.ok) {
      SVOI.toast("Назначено: " + label);
      found.splice(index, 1);
      drawWindows(found);
      return;
    }
    SVOI.toast("Не назначилось. Попробуйте ещё раз.");
  }

  function drawWindows(items, reason, explain) {
    var host = $("windows");
    host.textContent = "";
    if (!items.length) {
      var empty = make("div", "ui-empty");
      var code = reason || "";
      var title = REASON_TITLES[code] || "Окон не нашлось";
      empty.appendChild(make("div", "ui-empty__title", title));
      var lines = (explain && explain.text) || [];
      if (!lines.length) {
        lines = code === "venue_unknown"
          ? ["Календарь не отдал ни одного события за эти дни. Окна не предлагаю: "
             + "свободное время зала нужно сверить вручную."]
          : ["Попробуйте длительность меньше или даты шире."];
      }
      lines.forEach(function (line) {
        empty.appendChild(make("div", "ui-empty__text", line));
      });
      host.appendChild(empty);
      return;
    }
    items.forEach(function (item, index) { host.appendChild(windowCard(item, index)); });
  }
"""
