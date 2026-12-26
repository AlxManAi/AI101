#!/usr/bin/env python3
"""Генерация ключевой пары и трёх лицензий для демо-курса.

Запуск:  python tools/make_keys.py
Создаёт:
  keys/private.key      — закрытый ключ (НЕ попадает в сборку, хранить только у разработчика)
  assets/public.key     — открытый ключ (кладём в exe, им проверяется подпись лицензии)
  keys/key-01.json … key-03.json — три лицензии, обезличенные (имя вводится при первом запуске)
"""
import base64
import json
from datetime import date
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parent.parent
KEYS = ROOT / "keys"
ASSETS = ROOT / "assets"


def canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def main() -> None:
    KEYS.mkdir(exist_ok=True)
    ASSETS.mkdir(exist_ok=True)

    private = Ed25519PrivateKey.generate()
    private_bytes = private.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    (KEYS / "private.key").write_bytes(base64.b64encode(private_bytes))
    (ASSETS / "public.key").write_bytes(base64.b64encode(public_bytes))
    print("ключевая пара создана: keys/private.key, assets/public.key")

    for number in range(1, 4):
        license_id = f"alx-ai-demo-00{number}"
        payload = {
            "v": 1,
            "id": license_id,
            "edition": "demo",
            "seats": 1,
            "issued": date.today().isoformat(),
            "courses": ["intro-ai"],
        }
        signature = base64.b64encode(private.sign(canonical(payload))).decode("ascii")
        document = dict(payload)
        document["sig"] = signature
        path = KEYS / f"key-0{number}.json"
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        print("лицензия:", path.name, "| id:", license_id)


if __name__ == "__main__":
    main()
