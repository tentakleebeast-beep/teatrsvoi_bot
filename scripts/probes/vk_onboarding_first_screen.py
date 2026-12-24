"""Первый экран Mini App в двух состояниях: из Telegram и без данных Telegram (VK).

Доказательство к дизайну `docs/development/210`: человек, вошедший не из Telegram,
видит на первом экране текст про бота вместо входа. Проба меряет это на настоящем
стенде (`tests.webapp.server`), а не на мокапе.

    env -u PYTHONPATH .venv/bin/python -m uvicorn tests.webapp.server:app --port 8831
    env -u PYTHONPATH .venv/bin/python scripts/probes/vk_onboarding_first_screen.py \
        http://127.0.0.1:8831 /tmp/vk-onboarding

Кладёт `<prefix>-no-tg.png` и `<prefix>-tg.png` и печатает то, что видно словами.
Адресов экранов не содержит: главная берётся из `TABS`; адресов эндпоинтов тоже —
проба читает только готовую разметку и состояние оболочки.
"""

from __future__ import annotations

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "tool-api"))
sys.path.insert(0, str(ROOT))

from app.pages.layout import TABS  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from tests.webapp.conftest import TELEGRAM_HASH  # noqa: E402

# Главная — из реестра вкладок, а не литералом адреса.
HOME_URL = next(url for key, _label, url in TABS if key == "home")

VIEWPORT = {"width": 390, "height": 844}

READ_JS = """() => {
    const tabs = Array.from(document.querySelectorAll('.ui-tabbar__item'))
        .map(e => e && e.textContent ? e.textContent.trim() : '');
    const buttons = Array.from(document.querySelectorAll('.ui-btn'))
        .map(e => e.textContent.trim());
    return {
        tabs: tabs,
        buttons: buttons,
        lines: document.body.innerText.split('\\n').map(s => s.trim()).filter(Boolean),
    };
}"""


def shot(browser, prefix: str, label: str, url: str) -> dict:
    page = browser.new_page(viewport=VIEWPORT, color_scheme="light", device_scale_factor=2)
    page.goto(url, wait_until="load")
    page.wait_for_timeout(1200)
    seen = page.evaluate(READ_JS)
    path = f"{prefix}-{label}.png"
    page.screenshot(path=path, full_page=True)
    seen["shot"] = path
    seen["state"] = label
    page.close()
    return seen


def main() -> None:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8831"
    prefix = sys.argv[2] if len(sys.argv) > 2 else "/tmp/vk-onboarding"
    out = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        # A. данных Telegram нет — так открывается приложение человеком из VK
        out.append(shot(browser, prefix, "no-tg", base + HOME_URL))
        # B. из Telegram: обычный вход, чтобы сравнить один и тот же экран
        out.append(shot(browser, prefix, "tg", base + HOME_URL + TELEGRAM_HASH))
        browser.close()
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
