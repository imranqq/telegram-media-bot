"""Превращает cookies.txt в одну строку base64 для переменной COOKIES_B64.

Запуск из папки проекта:

    .\\venv\\Scripts\\python.exe tools\\cookies_b64.py            # ищет cookies.txt рядом
    .\\venv\\Scripts\\python.exe tools\\cookies_b64.py C:\\path\\cookies.txt

Строка копируется в буфер обмена (если доступен tkinter) и печатается в консоль:
её вставляют в Render → сервис → Environment → Add Environment Variable.
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path

DEFAULT_NAME = "cookies.txt"
OUTPUT_NAME = "cookies_b64.txt"
NETSCAPE_HEADER = "netscape HTTP Cookie File"


def _read(path: Path) -> bytes:
    if not path.exists():
        raise SystemExit(f"Файл не найден: {path}")
    data = path.read_bytes()
    if not data.strip():
        raise SystemExit(f"Файл пустой: {path}")
    if NETSCAPE_HEADER.lower() not in data[:200].decode("utf-8", "ignore").lower():
        print(
            "Внимание: это не похоже на cookies.txt в формате Netscape.\n"
            "В расширении выбирайте экспорт в cookies.txt, а не JSON."
        )
    return data


def _copy_to_clipboard(text: str) -> bool:
    try:
        import tkinter

        root = tkinter.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()
        return True
    except Exception:  # noqa: BLE001 - буфер обмена не критичен
        return False


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else Path(DEFAULT_NAME)
    encoded = base64.b64encode(_read(path)).decode()

    Path(OUTPUT_NAME).write_text(encoded, encoding="utf-8")
    copied = _copy_to_clipboard(encoded)

    print(f"Cookies: {path} · символов в строке: {len(encoded)}")
    print(f"Строка записана в {OUTPUT_NAME}" + (" и скопирована в буфер обмена." if copied else "."))
    print("\nВставьте её в Render → сервис → Environment → COOKIES_B64:\n")
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
