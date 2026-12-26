#!/usr/bin/env python3
"""Лицензия, привязка к машине и прогресс курса.

Правила этой версии (привязка «логин/пароль» к одной машине):

* лицензия — набор подписанных JSON-документов «сиденье» (seat), закрытым ключом разработчика;
  в exe лежит только открытый ключ (`assets/public.key`);
* каждая пара «логин/пароль» = один seat-документ: `id` (логин) + `secret` (пароль), подписанный;
  подделать пару нельзя — подпись проверяется локально, без сети;
* при первом входе пара привязывается к `hardware_id()` этой машины, маркер пишется в `machine.json`;
* одна машина — одна пара: если `machine.json` уже привязан к паре, ввод ЛЮБОЙ другой пары
  на этой машине отклоняется ответом «Отказ! Лицензия активирована»; ввод той же пары — продолжается;
* прогресс хранится в двух местах (файл пользователя + реестр) в зашифрованном виде,
  расхождение копий не блокирует курс (рабочая восстанавливается автоматически);
* проверка «пара ещё не использована на другой машине» не делается (нет сервера) — это
  осознанная граница модели; на отдельной машине её собственная пара работает.
"""
import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys
import winreg
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

APP_DIR_NAME = "AICourse"
REG_PATH = r"Software\ALX AI Lab\AICourse"
MARKER_FILE = "machine.json"
LICENSE_FILE_NAME = "license.json"
SEATS_FILE_NAME = "seats.json"    # подписанный список пар «сиденье»
SEAT_MARKER = "seat"

SEAT_LOCKED_MSG = "Отказ! Лицензия активирована"
SEAT_BAD_MSG = "Неверный логин или пароль"


class LicenseError(Exception):
    """Лицензия не принята: своя причина для каждого случая."""


def _base_dir() -> Path:
    """Папка с ресурсами: рядом с exe в сборке, корень проекта при разработке."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


def _exe_dir() -> Path:
    """Папка, где лежит сам exe (ключ можно положить рядом с ним)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def _state_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP_DIR_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def _state_path(license_id: str) -> Path:
    return _state_dir() / f"state-{license_id}.dat"


def _marker_path() -> Path:
    return _state_dir() / MARKER_FILE


def _read_marker() -> dict | None:
    path = _marker_path()
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_marker(marker: dict) -> None:
    try:
        _marker_path().write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def load_public_key() -> Ed25519PublicKey:
    raw = base64.b64decode((_base_dir() / "assets" / "public.key").read_bytes())
    return Ed25519PublicKey.from_public_bytes(raw)


def parse_license(text: str) -> dict:
    """Проверяет подпись лицензии, пришедшей текстом. Подпись не мутирует payload."""
    try:
        document = json.loads(text)
    except Exception as error:
        raise LicenseError(f"файл лицензии не читается: {error}")
    payload = {k: v for k, v in document.items() if k != "sig"}
    signature = document.get("sig")
    if not payload:
        raise LicenseError("в файле лицензии нет полей")
    if not signature:
        raise LicenseError("в файле лицензии нет подписи")
    try:
        load_public_key().verify(base64.b64decode(signature), _canonical(payload))
    except Exception:
        raise LicenseError("подпись лицензии неверна — файл изменён или подделан")
    if payload.get("edition") not in ("demo", SEAT_MARKER) or int(payload.get("seats") or 0) != 1:
        raise LicenseError("лицензия не подходит для этой версии курса")
    return payload


def read_license(path: Path) -> dict:
    """Проверяет подпись и возвращает полезные поля лицензии."""
    try:
        return parse_license(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LicenseError("файл лицензии не найден")
    except LicenseError:
        raise
    except Exception as error:
        raise LicenseError(f"файл лицензии не читается: {error}")


def bundled_license_text() -> str | None:
    """Текст ключа, встроенного в сборку или положенного рядом с exe.

    Порядок: рядом с exe → assets сборки → папка прогресса.
    """
    candidates = [
        _exe_dir() / LICENSE_FILE_NAME,
        _base_dir() / "assets" / LICENSE_FILE_NAME,
        _state_dir() / LICENSE_FILE_NAME,
    ]
    for path in candidates:
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8").strip()
        except Exception:
            continue
    return None


_HWID_CACHE: str | None = None


def hardware_id() -> str:
    """Отпечаток машины: MachineGuid (мгновенно) + серийник диска.

    PowerShell запускается только если реестр недоступен: 2,7 секунды на каждый
    ответ теста — это заметное «подвисание» для сотрудника. Результат кэшируется
    на время работы процесса.
    """
    global _HWID_CACHE
    if _HWID_CACHE:
        return _HWID_CACHE
    parts = []
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography")
        parts.append(str(winreg.QueryValueEx(key, "MachineGuid")[0]))
    except Exception:
        parts.append("")
    if not parts[0]:
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_LogicalDisk -Filter \"DeviceID='C:'\").VolumeSerialNumber"],
                capture_output=True, text=True, timeout=20).stdout.strip()
            parts.append(out)
        except Exception:
            parts.append("")
    raw = "|".join(parts) or os.environ.get("COMPUTERNAME", "pc")
    _HWID_CACHE = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return _HWID_CACHE


# ---------- пары «логин/пароль» (подписанный список) ----------

def _seats_path() -> Path:
    """Место подписанного списка пар. Порядок: рядом с exe → assets сборки → папка прогресса."""
    for path in (_exe_dir() / SEATS_FILE_NAME,
                 _base_dir() / "assets" / SEATS_FILE_NAME,
                 _state_dir() / SEATS_FILE_NAME):
        try:
            if path.is_file():
                return path
        except Exception:
            continue
    return _state_dir() / SEATS_FILE_NAME


def read_seats() -> list[dict]:
    """Читает подписанный список seat-пар. Возвращает только валидные документы (без sig)."""
    path = _seats_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    seats = data if isinstance(data, list) else data.get("seats", [])
    out = []
    for doc in seats:
        try:
            payload = {k: v for k, v in doc.items() if k != "sig"}
            if not payload or not doc.get("sig"):
                continue
            load_public_key().verify(base64.b64decode(doc["sig"]), _canonical(payload))
            if payload.get("edition") == SEAT_MARKER:
                out.append(payload)
        except Exception:
            continue
    return out


def seat_by_id(login: str) -> dict | None:
    """Находит seat-документ по логину (id)."""
    login = (login or "").strip()
    if not login:
        return None
    for doc in read_seats():
        if str(doc.get("id", "")).strip().lower() == login.lower():
            return doc
    return None


def check_seat(login: str, secret: str) -> dict | None:
    """Проверяет пару логин/пароль по подписанному списку. Возвращает doc либо None."""
    doc = seat_by_id(login)
    if not doc:
        return None
    if not secrets.compare_digest(str(doc.get("secret", "")), (secret or "").strip()):
        return None
    return doc


def seat_token(doc: dict) -> str:
    """Стабильный токен пары (для сверки маркера): hash от id лицензии."""
    return hashlib.sha256(str(doc.get("id", "")).encode("utf-8")).hexdigest()[:24]


def machine_held() -> dict | None:
    """Есть ли на ЭТОЙ машине уже привязанная пара. Возвращает маркер либо None."""
    marker = _read_marker()
    if not marker:
        return None
    return {
        "license_id": str(marker.get("license_id", "")),
        "token": str(marker.get("token", "")),
        "name": str(marker.get("name", "")),
        "activated_at": str(marker.get("activated_at", "")),
        "hwid": str(marker.get("hwid", "")),
    }


def bind_seat(doc: dict, name: str) -> None:
    """Привязывает пару к этой машине: пишет маркер machine.json."""
    _write_marker({
        "license_id": str(doc.get("id", "")),
        "token": seat_token(doc),
        "hwid": hardware_id(),
        "name": name.strip(),
        "activated_at": datetime.now().isoformat(timespec="seconds"),
    })


def clear_marker(license_id: str = "") -> None:
    """Снимает привязку машины к паре (для сброса/тестов). Если license_id задан —
    только если маркер ссылается на этот ключ."""
    marker = _read_marker()
    if not marker:
        return
    if license_id and str(marker.get("license_id", "")).lower() != license_id.lower():
        return
    try:
        _marker_path().unlink()
    except Exception:
        pass


def _cipher(license_id: str, hwid: str) -> AESGCM:
    keypart = (license_id + hwid).encode("utf-8")
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"alx-ai-course",
               info=b"state-v1").derive(keypart or b"fallback")
    return AESGCM(key)


def _encode_state(state: dict, license_id: str, hwid: str) -> bytes:
    nonce = secrets.token_bytes(12)
    blob = _cipher(license_id, hwid).encrypt(nonce, json.dumps(state, ensure_ascii=False).encode("utf-8"), b"state")
    return base64.b64encode(nonce + blob)


def _decode_state(blob: bytes, license_id: str, hwid: str) -> dict:
    raw = base64.b64decode(blob)
    data = _cipher(license_id, hwid).decrypt(raw[:12], raw[12:], b"state")
    return json.loads(data.decode("utf-8"))


def _read_registry(license_id: str) -> bytes | None:
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH)
        value, _ = winreg.QueryValueEx(key, f"State-{license_id}")
        return base64.b64decode(value)
    except Exception:
        return None


def _write_registry(license_id: str, blob: bytes) -> None:
    """Реестр — вторая копия. Его недоступность не должна ломать прохождение курса."""
    try:
        key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_PATH)
        winreg.SetValueEx(key, f"State-{license_id}", 0, winreg.REG_SZ, base64.b64encode(blob).decode("ascii"))
    except Exception:
        pass


def _fingerprint(state: dict) -> str:
    return hashlib.sha256(
        f"{state.get('activated_at','')}|{state.get('name','')}|"
        f"{json.dumps(state.get('lessons', {}), sort_keys=True)}".encode("utf-8")
    ).hexdigest()


def _write_both(license_id: str, hwid: str, state: dict) -> None:
    state["updated_at"] = datetime.now().isoformat(timespec="seconds")
    state["fingerprint"] = _fingerprint(state)
    blob = _encode_state(state, license_id, hwid)
    try:
        _state_path(license_id).write_bytes(blob)
    except Exception:
        pass
    _write_registry(license_id, blob)


def load_state(license_id: str, hwid: str) -> dict | None:
    """Читает прогресс этого кода/ключа. Никогда не бросает исключение из-за расхождения копий.

    * обе копии целы и совпадают — отдаём как есть;
    * цела одна — восстанавливаем вторую и продолжаем;
    * обе испорчены или отсутствуют — None, курс начнётся с чистого листа.
    """
    path = _state_path(license_id)
    file_blob = path.read_bytes() if path.exists() else None
    reg_blob = _read_registry(license_id)

    file_state = reg_state = None
    if file_blob is not None:
        try:
            file_state = _decode_state(file_blob, license_id, hwid)
        except Exception:
            file_state = None
    if reg_blob is not None:
        try:
            reg_state = _decode_state(reg_blob, license_id, hwid)
        except Exception:
            reg_state = None
    if file_state and reg_state:
        if file_state.get("fingerprint") == reg_state.get("fingerprint"):
            return file_state
        newer = file_state if str(file_state.get("updated_at", "")) >= str(reg_state.get("updated_at", "")) else reg_state
        _write_both(license_id, hwid, newer)
        return newer
    survivor = file_state or reg_state
    if survivor:
        _write_both(license_id, hwid, survivor)
        return survivor
    try:
        path.unlink()
    except Exception:
        pass
    return None


def save_state(license_id: str, hwid: str, state: dict) -> None:
    _write_both(license_id, hwid, state)
    _write_marker({"license_id": license_id, "name": state.get("name"),
                   "activated_at": state.get("activated_at")})


def activate(name: str, code: str) -> dict:
    """Активация: создаём прогресс и привязываем машину к коду доступа."""
    license_id = str(code)
    hwid = hardware_id()
    state = {
        "license_id": license_id,
        "hwid": hwid,
        "name": name.strip(),
        "activated_at": datetime.now().isoformat(timespec="seconds"),
        "lessons": {},
        "finished": False,
        "verification": "server",
    }
    save_state(license_id, hwid, state)
    return state


def reset_state(license_id: str) -> None:
    """Полный сброс прогресса — кнопка «начать заново» для тестов и демонстраций."""
    try:
        _state_path(license_id).unlink()
    except Exception:
        pass
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_ALL_ACCESS)
        winreg.DeleteValue(key, f"State-{license_id}")
    except Exception:
        pass
    try:
        _marker_path().unlink()
    except Exception:
        pass
