"""Проверка алгоритма подписи параметров запуска VK Mini App.

Берёт URL из примера документации VK (раздел «Подпись параметров запуска»),
считает подпись по шагам 1–3 документации и сравнивает с `sign` из примера
Node.js. Печатает совпадение и проверяет, что чужой ключ не даёт совпадения.

Почему скрипт нужен: в PHP-примере той же страницы подпись не совпадает с
алгоритмом (проверено 22.12.2026), поэтому сверять реализацию надо с примером
Node.js, а не с первым блоком документации.

Запуск: python3 scripts/probes/vk_launch_params_sign.py
"""
from base64 import b64encode
from hashlib import sha256
from hmac import HMAC
from urllib.parse import parse_qsl, urlencode

# URL и секрет — из примеров документации VK; это не наш ключ.
EXAMPLE_URL = (
    "https://example.com/?vk_user_id=494075&vk_app_id=6736218&vk_is_app_user=1"
    "&vk_are_notifications_enabled=1&vk_language=ru&vk_access_token_settings="
    "&vk_platform=android&sign=htQFduJpLxz7ribXRZpDFUH-XEUhC9rBPTJkjUFEkRA"
)
EXAMPLE_SECRET = "wvl68m4dR1UpLrVRli"


def launch_params_sign(query: dict, secret: str) -> str:
    """Подпись по документации VK: только vk_*, сортировка, HMAC-SHA256, base64url."""
    vk_subset = sorted((key, value) for key, value in query.items()
                       if key.startswith("vk_"))
    message = urlencode(vk_subset).encode()
    digest = HMAC(secret.encode(), message, sha256).digest()
    return b64encode(digest).decode()[:-1].replace("+", "-").replace("/", "_")


def main() -> int:
    query = dict(parse_qsl(EXAMPLE_URL.split("?", 1)[1], keep_blank_values=True))
    expected = query["sign"]
    computed = launch_params_sign(query, EXAMPLE_SECRET)
    print("expected:", expected)
    print("computed:", computed)
    print("match:", computed == expected)
    print("wrong key match:", launch_params_sign(query, "not-the-key") == expected)
    return 0 if computed == expected else 1


if __name__ == "__main__":
    raise SystemExit(main())
