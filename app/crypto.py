"""Шифрование сессий Riot перед записью в базу.

Запуск `python -m app.crypto` печатает новый ключ для переменной DATA_KEY.
"""

import json

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class SecretBoxError(RuntimeError):
    pass


class SecretBox:
    """В DATA_KEY можно указать несколько ключей через запятую.

    Шифрует первый, расшифровывают все — так ключ меняется без разлогина пользователей.
    """

    def __init__(self, keys: str):
        parts = [k.strip() for k in keys.split(",") if k.strip()]
        if not parts:
            raise SecretBoxError("DATA_KEY пуст")
        self._fernet = MultiFernet([Fernet(k) for k in parts])

    def seal(self, value: dict) -> str:
        return self._fernet.encrypt(json.dumps(value).encode()).decode()

    def open(self, token: str) -> dict:
        try:
            return json.loads(self._fernet.decrypt(token.encode()))
        except InvalidToken as exc:
            raise SecretBoxError("Не удалось расшифровать данные: проверьте DATA_KEY") from exc


if __name__ == "__main__":
    print(Fernet.generate_key().decode())
