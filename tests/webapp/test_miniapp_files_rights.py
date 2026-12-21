"""«Файлы студии» в Mini App: ролевой доступ на экране (V-152…V-154, E15).

Спецификация — `docs/development/205-e4-2-files-roles-spec.md` §7: экран показывает только
то, что сервер разрешил, и прячет недоступное действие вместо отказа после нажатия
(правило владельца 08.11.2026). Проверяется живьём — настоящие HTML/CSS/JS проекта
через стенд `tests/webapp/server.py`:

* все четыре роли с `files.access` (admin, org, master, troupe) открывают экран; роль
  без права осталась только через исключение и приходит от стенда заголовком
  `X-SVOI-No-Files: 1`;
* труппа в дереве видит только «Спектакли» и поддерево спектакля (V-152), не видит
  «Архив 2024», кнопок структуры папок и загрузки в общие папки;
* мастеру в «Куда» приходят только подпапки папки спектакля (V-153), «Спектакли» и узел
  спектакля в выбор не попадают;
* организатор в общей папке видит «Переименовать / Описание / Удалить» на чужом файле
  (V-154), мастер и труппа — только на своём; стрелки порядка — только при `can_write`;
* закрытая общая папка по прямому адресу не рисуется и API отвечает 403;
* форма ссылки на Drive без «Без папки» (V-157): кнопка ждёт папку, сервер без папки
  отвечает 400 `folder_required`;
* на 390 и 320 px в обеих схемах (светлой и тёмной) экран не едет вбок.

    SVOI_WEBAPP_TESTS=1 .venv/bin/python -m pytest tests/webapp -q --browser chromium
"""

from __future__ import annotations

import pytest

# Роли с правом `files.access` (db/init/008, 062, 078): раздел открыт им.
WITH_RIGHT = [
    pytest.param(None, id="admin"),
    pytest.param({"X-SVOI-Role": "org"}, id="org"),
    pytest.param({"X-SVOI-Role": "master"}, id="master"),
    pytest.param({"X-SVOI-Role": "troupe"}, id="troupe"),
]

#: Роль без права после 078 осталась только через `participant_capability_override
#: allowed=false`; стенд показывает этот отказ отдельным заголовком (docs 205 §7 п. 5).
NO_RIGHT = {"X-SVOI-No-Files": "1"}

TROUPE = {"X-SVOI-Role": "troupe"}
MASTER = {"X-SVOI-Role": "master"}
ORG = {"X-SVOI-Role": "org"}

DENIED = "Файлы студии открыты по праву «файлы»"


def _folders_loaded(page) -> None:
    page.wait_for_function(
        "() => document.querySelectorAll('#folders .ui-tree__row').length > 0", timeout=10_000)


def _folder_names(page) -> list[str]:
    return page.eval_on_selector_all(
        "#folders .ui-tree__node:not(.ui-tree__node--nofolder) .ui-tree__name",
        "nodes => nodes.map(node => node.textContent.trim())")


def _options(page, selector: str) -> list[str]:
    return page.eval_on_selector_all(
        selector + " option", "nodes => nodes.map(node => node.textContent.trim())")


@pytest.mark.parametrize("headers", WITH_RIGHT)
def test_с_правом_экран_показывает_файлы_и_место(app_page, headers) -> None:
    """admin, org, master и troupe видят список файлов и полосу места — без отказа."""
    page = app_page("/webapp/files", headers=headers)
    page.wait_for_selector("#quota-text", timeout=10_000)
    page.wait_for_function(
        "() => document.querySelectorAll('#list .ui-grid__cell').length > 0", timeout=10_000)

    assert page.locator("#list .ui-grid__cell").count() >= 1, "список файлов пуст там, где право есть"
    assert "Раздел не для вас" not in page.inner_text("body"), "право есть, а экран отказал"
    assert not page.svoi_errors, page.svoi_errors


def test_без_права_экран_говорит_словами(app_page) -> None:
    """Роль без права читает, чем открывается раздел, — словами, а не пустым списком (Б3)."""
    page = app_page("/webapp/files", headers=NO_RIGHT)
    page.wait_for_selector("#status", timeout=10_000)

    text = page.inner_text("body")
    assert DENIED in text, text
    assert page.locator("#list .ui-grid__cell").count() == 0, "файлы показаны роли без права"
    assert page.locator("#upload").is_disabled(), "кнопка загрузки без права осталась рабочей"


@pytest.mark.parametrize("headers", WITH_RIGHT)
def test_кнопка_удаления_есть_у_своего_файла(app_page, headers) -> None:
    """FR-K5 (V-045): у своего файла кнопка «Удалить» есть у всех ролей с правом."""
    page = app_page("/webapp/files", headers=headers)
    page.wait_for_function(
        "() => document.querySelectorAll('#list .ui-grid__cell').length > 0", timeout=10_000)

    assert page.locator("#list .ui-grid__remove").count() >= 1, "в плитке файла нет кнопки удаления"
    assert not page.svoi_errors, page.svoi_errors


def test_без_права_кнопки_удаления_нет(app_page) -> None:
    """Роль без `files.access` не видит и кнопки удаления: файлов на экране нет вовсе."""
    page = app_page("/webapp/files", headers=NO_RIGHT)
    page.wait_for_selector("#status", timeout=10_000)

    assert page.locator("#list .ui-grid__remove").count() == 0


def test_кнопка_удаления_спрашивает_подтверждение(app_page) -> None:
    """FR-L8: удаление не срабатывает первым нажатием — открывается лист с вопросом."""
    page = app_page("/webapp/files")
    page.wait_for_function(
        "() => document.querySelectorAll('#list .ui-grid__cell').length > 0", timeout=10_000)

    page.locator("#list .ui-grid__remove").first.click()
    page.wait_for_selector(".ui-sheet", timeout=5_000)
    text = page.inner_text(".ui-sheet")
    assert "Удалить файл?" in text, text
    assert "Отмена" in text and "Удалить" in text
    assert page.locator("#list .ui-grid__cell").count() >= 1
    assert not page.svoi_errors, page.svoi_errors


# --- дерево папок по ролям (V-152) -------------------------------------------


def test_труппа_видит_только_папки_спектаклей(app_page) -> None:
    """V-152: в дереве только контейнер «Спектакли» и поддерево спектакля."""
    page = app_page("/webapp/files", headers=TROUPE)
    _folders_loaded(page)

    names = _folder_names(page)
    assert names == ["Спектакли", "Бунин", "заметки", "музыка"], names
    assert "Архив 2024" not in names, "труппе показана общая папка вне спектаклей"
    assert page.locator("#folders .ui-tree__more").count() == 0, \
        "у труппы есть действия над структурой общих папок"
    assert page.locator("#folder-new").is_hidden(), "труппе показано создание общей папки"
    assert not page.svoi_errors, page.svoi_errors


@pytest.mark.parametrize("headers", (None, ORG))
def test_администратор_и_организатор_управляют_папками(app_page, headers) -> None:
    """FR-K10: структуру общих папок держат admin и org — блок создания и «…» видны."""
    page = app_page("/webapp/files", headers=headers)
    _folders_loaded(page)

    assert page.locator("#folder-new").is_visible(), "у администратора нет блока создания папки"
    assert page.locator("#folders .ui-tree__more").count() >= 1, "нет действий над папкой"
    assert not page.svoi_errors, page.svoi_errors


def test_мастер_не_управляет_структурой_папок(app_page) -> None:
    """V-153: мастеру открыта запись внутрь папки спектакля, но не структура (FR-K10)."""
    page = app_page("/webapp/files", headers=MASTER)
    _folders_loaded(page)

    assert "Архив 2024" in _folder_names(page), "мастер не видит общей папки, которая ему открыта"
    assert page.locator("#folders .ui-tree__more").count() == 0, "мастеру показано управление папкой"
    assert page.locator("#folder-new").is_hidden(), "мастеру показано создание общей папки"


# --- выбор папки для загрузки (V-153) ----------------------------------------


def test_труппе_в_выборе_только_личные_папки(app_page) -> None:
    """V-152: труппа кладёт только в свою личную папку; общих в списке «Куда» нет."""
    page = app_page("/webapp/files", headers=TROUPE)
    page.wait_for_function(
        "() => document.querySelectorAll('#folder-pick option').length > 1", timeout=10_000)

    options = _options(page, "#folder-pick")
    assert options == ["Личное — по виду файла", "Мои заметки", "Мои заметки/Черновики"], options


def test_мастеру_в_выборе_только_подпапки_спектакля(app_page) -> None:
    """V-153: мастер пишет внутрь папки спектакля, но не в «Спектакли» и не в её узел."""
    page = app_page("/webapp/files", headers=MASTER)
    page.wait_for_function(
        "() => document.querySelectorAll('#folder-pick option').length > 1", timeout=10_000)

    options = _options(page, "#folder-pick")
    assert "Спектакли/Бунин/заметки" in options, options
    assert "Спектакли/Бунин/музыка" in options, options
    assert "Спектакли" not in options, "мастеру предложен контейнер «Спектакли»"
    assert "Спектакли/Бунин" not in options, "мастеру предложен сам узел спектакля"
    assert "Архив 2024" not in options, "мастеру предложена общая папка вне спектаклей"


def test_организатору_открыта_загрузка_в_общие_папки(app_page) -> None:
    """V-156: `files.write` у организатора открывает все общие папки."""
    page = app_page("/webapp/files", headers=ORG)
    page.wait_for_function(
        "() => document.querySelectorAll('#folder-pick option').length > 1", timeout=10_000)

    options = _options(page, "#folder-pick")
    assert "Спектакли" in options and "Архив 2024" in options, options


# --- форма ссылки на Drive (V-157) -------------------------------------------


def test_в_форме_ссылки_нет_пункта_без_папки(app_page) -> None:
    """V-157/docs 205 §5.3: «Без папки» убран, «пусто» — приглашение, а не выбор."""
    page = app_page("/webapp/files")
    page.wait_for_function(
        "() => document.querySelectorAll('#link-folder option').length > 1", timeout=10_000)
    page.locator("#place-drive").click()
    page.wait_for_selector("#link-panel:not([hidden])", timeout=5_000)

    options = _options(page, "#link-folder")
    assert "Без папки" not in options, options
    assert options[0] == "Выберите папку", options
    assert page.eval_on_selector(
        "#link-folder option", "node => node.disabled") is True, "пустой пункт выбирается руками"
    hint = page.inner_text(".ui-field:has(#link-folder) .ui-field__hint")
    assert "Ссылка ляжет в выбранную папку" in hint, hint


def test_кнопка_ссылки_ждёт_папку(app_page) -> None:
    """V-157: без папки кнопка «Добавить ссылку» неактивна."""
    page = app_page("/webapp/files")
    page.wait_for_function(
        "() => document.querySelectorAll('#link-folder option').length > 1", timeout=10_000)
    page.locator("#place-drive").click()
    page.wait_for_selector("#link-panel:not([hidden])", timeout=5_000)

    assert page.locator("#link-add").is_enabled(), "папка по умолчанию не выбрана"
    # Человек не может вернуть «не выбрано» руками — проверяем правило на пустом значении.
    page.evaluate("""() => {
      var select = document.querySelector('#link-folder');
      select.value = '';
      select.dispatchEvent(new Event('change'));
    }""")
    assert page.locator("#link-add").is_disabled(), "кнопка обещает успех без папки"


def test_стенд_отвечает_400_без_папки(app_page) -> None:
    """docs 205 §5.3: `POST /webapp/files/link` без `folder_id` — 400 `folder_required`."""
    page = app_page("/webapp/files")
    base = page.url.split("/webapp/")[0]
    response = page.request.post(
        base + "/webapp/files/link",
        headers={"Authorization": "Bearer test-token"},
        data={"url": "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view"},
    )

    assert response.status == 400, response.text()
    assert response.json().get("code") == "folder_required", response.text()


# --- экран папки: действия и права (V-154) -----------------------------------

ACTIONS = '#tracks button[aria-label^="Действия с файлом:"]'
ORDER = "#tracks .ui-track__order"


@pytest.mark.parametrize("headers,actions", (
    pytest.param(None, 1, id="admin"),
    pytest.param({"X-SVOI-Role": "org"}, 3, id="org"),
    pytest.param({"X-SVOI-Role": "master"}, 1, id="master"),
    pytest.param({"X-SVOI-Role": "troupe"}, 1, id="troupe"),
))
def test_действия_над_чужим_файлом_только_у_организатора(app_page, headers, actions) -> None:
    """V-154/docs 205 §4.5: чужой файл в общей папке правит и удаляет организатор.

    В папке 7 три строки, владелец стенда — только первая (31); кнопка «…» есть ровно
    у тех файлов, где сервер выдал `can_edit`/`can_delete`.
    """
    page = app_page("/webapp/folder?id=7", headers=headers)
    page.wait_for_function(
        "() => document.querySelectorAll('#tracks .ui-row').length === 3", timeout=10_000)

    assert page.locator(ACTIONS).count() == actions, page.inner_text("#tracks")
    assert not page.svoi_errors, page.svoi_errors


def test_организатор_переименовывает_чужой_файл(app_page) -> None:
    """V-154: «Переименовать» у чужого файла идёт в существующий `POST .../meta`."""
    page = app_page("/webapp/folder?id=7", headers=ORG)
    page.wait_for_function(
        "() => document.querySelectorAll('#tracks .ui-row').length === 3", timeout=10_000)
    base = page.url.split("/webapp/")[0]
    page.request.get(base + "/stand/meta-calls?reset=1")

    # Третья строка — чужой файл (владелец стенда — 31 и 41).
    page.locator(ACTIONS).nth(2).click()
    page.wait_for_selector(".ui-sheet", timeout=5_000)
    page.locator(".ui-sheet button", has_text="Переименовать").click()
    page.wait_for_selector("#track-name", timeout=5_000)
    page.fill("#track-name", "03 Финал (прогон)")
    page.locator(".ui-sheet button", has_text="Переименовать").click()
    page.wait_for_function("() => !document.querySelector('.ui-sheet')", timeout=5_000)

    calls = page.request.get(base + "/stand/meta-calls").json()
    assert calls["count"] == 1, calls
    assert calls["last"]["file_id"] == 33, calls
    assert calls["last"]["body"]["name"] == "03 Финал (прогон)", calls
    assert not page.svoi_errors, page.svoi_errors


def test_организатор_удаляет_чужой_файл(app_page) -> None:
    """V-154: «Удалить» у чужого файла в общей папке — `DELETE /webapp/files/{id}`."""
    page = app_page("/webapp/folder?id=7", headers=ORG)
    page.wait_for_function(
        "() => document.querySelectorAll('#tracks .ui-row').length === 3", timeout=10_000)
    base = page.url.split("/webapp/")[0]
    page.request.get(base + "/stand/deleted-files?reset=1")

    page.locator(ACTIONS).nth(2).click()
    page.wait_for_selector(".ui-sheet", timeout=5_000)
    page.locator(".ui-sheet button", has_text="Удалить").click()
    confirm = page.locator(".ui-sheet", has_text="Удалить файл?")
    page.wait_for_selector(".ui-sheet:has-text('Удалить файл?')", timeout=5_000)
    confirm.locator("button", has_text="Удалить").click()
    page.wait_for_function("() => !document.querySelector('.ui-sheet')", timeout=5_000)

    deleted = page.request.get(base + "/stand/deleted-files").json()
    assert deleted["ids"] == [33], deleted
    assert not page.svoi_errors, page.svoi_errors


def test_мастер_не_правит_чужой_файл_через_стенд(app_page) -> None:
    """docs 205 §4.5: мастер на чужой файл получает 404 — и кнопки у него нет."""
    page = app_page("/webapp/folder?id=7", headers=MASTER)
    page.wait_for_function(
        "() => document.querySelectorAll('#tracks .ui-row').length === 3", timeout=10_000)
    base = page.url.split("/webapp/")[0]

    response = page.request.post(
        base + "/webapp/files/33/meta",
        headers={"Authorization": "Bearer test-token", "X-SVOI-Role": "master"},
        data={"name": "чужое имя"},
    )
    assert response.status == 404, response.text()


def test_стрелки_порядка_только_при_праве_записи(app_page) -> None:
    """docs 205 §7.3: без `can_write` недоступное действие не показываем.

    Папка 7 — подпапка спектакля: мастеру и организатору порядок открыт, труппе нет.
    Папка 10 — сам узел спектакля: мастеру класть в него нельзя (§4.3), значит и стрелок нет.
    """
    troupe = app_page("/webapp/folder?id=7", headers=TROUPE)
    troupe.wait_for_function(
        "() => document.querySelectorAll('#tracks .ui-row').length === 3", timeout=10_000)
    assert troupe.locator(ORDER).count() == 0, "труппе показан порядок в общей папке"

    master_show = app_page("/webapp/folder?id=7", headers=MASTER)
    master_show.wait_for_function(
        "() => document.querySelectorAll('#tracks .ui-row').length === 3", timeout=10_000)
    assert master_show.locator(ORDER).count() == 3, "мастеру закрыт порядок внутри папки спектакля"

    master_node = app_page("/webapp/folder?id=10", headers=MASTER)
    master_node.wait_for_function(
        "() => document.querySelectorAll('#tracks .ui-row').length === 4", timeout=10_000)
    assert master_node.locator(ORDER).count() == 0, "мастеру открыт порядок в самом узле спектакля"


def test_закрытая_папка_не_рисуется(app_page) -> None:
    """V-152/docs 205 §4.4: прямой адрес закрытой общей папки — отказ словами и 403 в API."""
    page = app_page("/webapp/folder?id=8", headers=TROUPE)
    page.wait_for_function(
        "() => document.querySelector('#subtitle').textContent.trim() === 'Эта папка закрыта.'",
        timeout=10_000)

    assert page.locator("#tracks .ui-row").count() == 0, "содержимое закрытой папки нарисовано"
    text = page.inner_text("#tracks")
    assert "Папка закрыта" in text, text
    assert page.locator("#q").is_hidden(), "поиск по закрытой папке остался на экране"

    base = page.url.split("/webapp/")[0]
    response = page.request.get(
        base + "/webapp/folder/8/files",
        headers={"Authorization": "Bearer test-token", "X-SVOI-Role": "troupe"},
    )
    assert response.status == 403, response.text()
    assert response.json().get("code") == "folder_forbidden", response.text()


def test_труппа_открывает_файлы_из_меню_ещё(app_page) -> None:
    """V-152: строка «Файлы студии» приходит труппе и открывает экран (реестр SECTIONS)."""
    page = app_page("/webapp/more", headers=TROUPE)
    link = page.locator('#personal-list a.ui-row[href="/webapp/files"]')
    page.wait_for_selector('#personal-list a.ui-row[href="/webapp/files"]', timeout=10_000)

    assert link.count() == 1, "у труппы нет строки «Файлы студии»"
    assert "Файлы студии" in link.inner_text()
    link.click()
    page.wait_for_timeout(600)
    assert page.url.endswith("/webapp/files"), page.url
    assert not page.svoi_errors, page.svoi_errors


# --- дизайн-прогон: 390 и 320 px, светлая и тёмная схемы ---------------------

OVERFLOW = """() => {
  const element = document.scrollingElement;
  return element.scrollWidth - element.clientWidth;
}"""


@pytest.mark.parametrize("scheme", ("light", "dark"))
@pytest.mark.parametrize("width,height", ((390, 844), (320, 693)))
@pytest.mark.parametrize("path,headers", (
    ("/webapp/files", None),
    ("/webapp/files", TROUPE),
    ("/webapp/folder?id=7", ORG),
))
def test_экран_не_едет_вбок(app_page, scheme, width, height, path, headers) -> None:
    """Приёмка E15: обе схемы на 390 и 320 px — без горизонтальной прокрутки."""
    page = app_page(path, color_scheme=scheme, headers=headers)
    page.set_viewport_size({"width": width, "height": height})
    page.wait_for_timeout(400)

    over = page.evaluate(OVERFLOW)
    assert over <= 1, f"{path} ({scheme}, {width}px): лишняя ширина {over}px"
    assert not page.svoi_errors, page.svoi_errors
