#!/usr/bin/env python3
"""Сброс прогресса AI101 — только для разработчика, не входит в сборку.

Удаляет обе копии прогресса (файл в %LOCALAPPDATA% и запись в реестре),
чтобы ключ можно было активировать заново. Пользователю этот скрипт не выдаётся:
именно отсутствие сброса и делает прохождение необратимым.

Запуск:  python tools/reset_state.py            # показать, что есть
         python tools/reset_state.py --apply    # удалить
"""
import argparse
import os
import sys
import winreg
from pathlib import Path

STATE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AICourse" / "state.dat"
REG_PATH = r"Software\ALX AI Lab\AICourse"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="удалить прогресс")
    args = parser.parse_args()

    found = []
    if STATE.exists():
        found.append(f"файл {STATE} ({STATE.stat().st_size} байт)")
    for extra in sorted(STATE.parent.glob("state-*.dat")):
        found.append(f"файл {extra.name} ({extra.stat().st_size} байт)")
    for name in ("machine.json", "license.json"):
        if (STATE.parent / name).exists():
            found.append(f"файл {name}")
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH)
        total = winreg.QueryInfoKey(key)[1]
        for index in range(total):
            value_name, value = winreg.EnumValue(key, index)[0], winreg.EnumValue(key, index)[1]
            found.append(f"реестр HKCU\\{REG_PATH}\\{value_name} ({len(str(value))} символов)")
    except FileNotFoundError:
        pass

    if not found:
        print("прогресс не найден — активация пройдёт с чистого листа")
        return 0

    print("найдено:")
    for item in found:
        print("  -", item)

    if not args.apply:
        print("\nэто отчёт. Для удаления добавьте --apply")
        return 0

    if STATE.exists():
        STATE.unlink()
        print("удалён файл прогресса")
    for extra in STATE.parent.glob("state-*.dat"):
        extra.unlink()
        print("удалён", extra.name)
    marker = STATE.parent / "machine.json"
    if marker.exists():
        marker.unlink()
        print("удалён machine.json")
    license_copy = STATE.parent / "license.json"
    if license_copy.exists():
        license_copy.unlink()
        print("удалена копия ключа")
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_ALL_ACCESS)
        names = [winreg.EnumValue(key, i)[0] for i in range(winreg.QueryInfoKey(key)[1])]
        for value_name in names:
            winreg.DeleteValue(key, value_name)
            print("удалено значение реестра", value_name)
    except FileNotFoundError:
        pass
    print("готово: ключ можно активировать заново")
    return 0


if __name__ == "__main__":
    sys.exit(main())
