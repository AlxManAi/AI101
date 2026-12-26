#!/usr/bin/env python3
"""AI101 — «Знакомство с ИИ». Окно курса: лицензия, уроки, тест, прогресс.

Запуск при разработке:  python app/main.py        (открывает окно)
Запуск без окна:        python app/main.py --serve (только сервер, http://127.0.0.1:8140)
"""
import json
import os
import random
import sys
import threading
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent


def resource_dir() -> Path:
    """Папка ресурсов: во временной папке сборки (PyInstaller) или корень проекта."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return ROOT


WEB = resource_dir() / "web"
CONTENT = resource_dir() / "content"
MEDIA = resource_dir() / "media"
sys.path.insert(0, str(APP_DIR))

import licensing  # noqa: E402

PASS_SCORE = 70
QUESTIONS_PER_ATTEMPT = 10
TOTAL_LESSONS = 3
PORT = int(os.environ.get("PORT", "8140"))
BRAND = "ALX AI Lab"
COURSE = "Знакомство с ИИ"

app = FastAPI(title=f"{COURSE} — {BRAND}")


@app.middleware("http")
async def no_cache(request, call_next):
    """Запрещает WebView2 держать старые уроки и картинки после обновления курса."""
    response = await call_next(request)
    if request.url.path.startswith(("/media", "/assets", "/api/lesson")):
        response.headers["Cache-Control"] = "no-store"
    return response


STATE: dict = {"license": None, "state": None, "error": None}


def restore_session() -> None:
    """Прошлый запуск: поднимаем привязанную к машине пару и её прогресс.

    Если на этой машине уже активирована пара (маркер machine.json),
    восстанавливаем её прогресс, чтобы не просить логин/пароль снова.
    Любая ошибка здесь не мешает открыть курс: экран покажет, что вводить.
    """
    try:
        marker = licensing.machine_held()
        if not marker or not marker.get("license_id"):
            return
        seat = licensing.seat_by_id(marker["license_id"])
        if seat:
            STATE["license"] = seat
        state = licensing.load_state(marker["license_id"], licensing.hardware_id())
        if state:
            STATE["state"] = state
    except Exception as error:  # курс должен открываться даже при сломанном прогрессе
        STATE["error"] = str(error)



restore_session()


# ---------- содержимое уроков ----------

def lesson_path(number: int) -> Path:
    return CONTENT / f"lesson{number}.json"


def load_lesson(number: int) -> dict | None:
    path = lesson_path(number)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def public_lesson(number: int) -> dict:
    """Урок без правильных ответов: клиент не должен их видеть."""
    lesson = load_lesson(number)
    if lesson is None:
        return {"id": number, "title": f"Урок {number}", "subtitle": "Материал ещё готовится",
                "blocks": [{"type": "p", "text": "Текст урока появится здесь, как только будет готов."}],
                "quiz_count": 0, "practice": []}
    payload = {key: lesson.get(key) for key in ("id", "title", "subtitle", "duration_min", "blocks")}
    quiz = lesson.get("quiz") or []
    payload["quiz_count"] = len(quiz)
    payload["practice"] = [
        {key: item.get(key) for key in ("id", "title", "task", "hint", "weak_example")}
        for item in (lesson.get("practice") or [])
    ]
    return payload


# ---------- служебное ----------

def progress_for(number: int) -> dict:
    state = STATE.get("state") or {}
    return (state.get("lessons") or {}).get(str(number), {})


def unlocked(number: int) -> bool:
    if number == 1:
        return True
    previous = progress_for(number - 1)
    return bool(previous.get("passed"))


def state_view() -> dict:
    state = STATE.get("state")
    if not state:
        held = licensing.machine_held()
        return {"activated": False, "error": STATE.get("error"),
                "has_key": bool(STATE.get("license")),
                "machine_held": bool(held),
                "held_name": (held or {}).get("name", ""),
                "need_login": True}

    lessons = {}
    for number in range(1, TOTAL_LESSONS + 1):
        item = progress_for(number)
        lessons[str(number)] = {
            "unlocked": unlocked(number),
            "passed": bool(item.get("passed")),
            "score": item.get("score"),
            "attempts": item.get("attempts", 0),
            "title": (load_lesson(number) or {}).get("title", f"Урок {number}"),
        }
    return {
        "activated": True,
        "name": state.get("name"),
        "license_id": state.get("license_id"),
        "finished": bool(state.get("finished")),
        "lessons": lessons,
    }


class LicenseIn(BaseModel):
    content: str


class ActivateIn(BaseModel):
    name: str
    code: str = ""


class QuizIn(BaseModel):
    answers: dict


class PracticeIn(BaseModel):
    task_id: str
    prompt: str


# ---------- API ----------

@app.get("/api/status")
async def status():
    return state_view()


@app.post("/api/license")
async def set_license(payload: LicenseIn):
    try:
        document = licensing.parse_license(payload.content)
    except licensing.LicenseError as error:
        STATE["error"] = str(error)
        return JSONResponse({"ok": False, "error": str(error)}, status_code=400)
    STATE["license"] = document
    STATE["license_raw"] = payload.content
    STATE["error"] = None
    try:
        state = licensing.load_state(document["id"], licensing.hardware_id())
    except licensing.LicenseError as error:
        STATE["state"] = None
        STATE["error"] = str(error)
        return JSONResponse({"ok": False, "error": str(error)}, status_code=409)
    STATE["state"] = state
    return {"ok": True, "need_name": state is None, "license_id": document["id"]}


ACTIVATION_URL = (os.environ.get("ACTIVATION_URL", "") or
                  "https://alxailab.ru/license.php").strip()


def remote_activation(code: str, hwid: str, name: str) -> tuple[str, str]:
    """Серверная проверка кода доступа: один код — одно место на машину.

    Возвращает (статус, пояснение): ok | used | invalid | full | same_machine | offline.
    """
    if not ACTIVATION_URL:
        return "offline", "серверная проверка не настроена"
    import httpx

    body = {"code": code, "hwid": hwid, "name": name}
    try:
        with _httpx_client(timeout=15) as client:
            response = client.post(ACTIVATION_URL, json=body)
            response.raise_for_status()
            data = response.json()
        return str(data.get("status", "unknown")), str(data.get("message", ""))[:200]
    except Exception as error:
        return "offline", f"нет связи с сервером лицензий: {error}"


@app.post("/api/activate")
async def activate(payload: ActivateIn):
    """Активация по коду доступа через сервер (общий код, лимит мест, привязка к машине).

    - код неверный  -> «Неверный код доступа»
    - мест больше нет -> «Места закончились»
    - машина уже активирована -> «Активировано на этом компьютере» (прогресс сохраняется)
    - ок -> выдаём место, начинаем курс
    - нет связи -> «Проверьте интернет-соединение»
    """
    code = (payload.code or "").strip()
    name = (payload.name or "").strip()
    if not code:
        return JSONResponse({"ok": False, "error": "Введите код доступа"}, status_code=400)

    hwid = licensing.hardware_id()
    verdict, note = remote_activation(code, hwid, name)

    if verdict == "invalid":
        return JSONResponse({"ok": False, "error": "Неверный код доступа"}, status_code=400)
    if verdict == "full":
        return JSONResponse({"ok": False, "error": "Места закончились — обратитесь к администратору"},
                            status_code=409)
    if verdict == "offline":
        return JSONResponse({"ok": False, "error": note or "Проверьте интернет-соединение"},
                            status_code=503)
    if verdict == "used":
        return JSONResponse({"ok": False, "error": "Эта программа уже активирована на другом компьютере"},
                            status_code=409)

    # same_machine или ok — курс можно открыть
    seat = {"id": code}
    try:
        state = licensing.load_state(code, hwid)
    except Exception:
        state = None

    if state:
        # продолжаем (та же машина, прогресс есть)
        STATE["license"] = seat
        STATE["state"] = state
        return {"ok": True, "status": state_view(), "restored": True}

    # новая активация: нужны имя и фамилия
    if len(name) < 3:
        return JSONResponse({"ok": False, "error": "Введите имя и фамилию"}, status_code=400)
    STATE["license"] = seat
    STATE["state"] = licensing.activate(name, code)
    return {"ok": True, "status": state_view(), "restored": False}


@app.post("/api/reset")
async def reset_progress():
    """Сброс прогресса для тестов: возвращает курс в состояние «только что активирован»."""
    license_doc = STATE.get("license")
    if not license_doc:
        return JSONResponse({"ok": False, "error": "ключ курса не найден"}, status_code=400)
    licensing.reset_state(str(license_doc["id"]))
    licensing.clear_marker(str(license_doc["id"]))
    STATE["state"] = None
    STATE["error"] = None
    return {"ok": True, "status": state_view()}


@app.get("/api/lesson/{number}")
async def get_lesson(number: int):
    if number < 1 or number > TOTAL_LESSONS:
        return JSONResponse({"error": "нет такого урока"}, status_code=404)
    if not STATE.get("state"):
        return JSONResponse({"error": "курс не активирован"}, status_code=403)
    if not unlocked(number):
        return JSONResponse({"error": "урок закрыт: сначала пройдите предыдущий"}, status_code=403)
    return {"lesson": public_lesson(number), "progress": progress_for(number)}


@app.get("/api/quiz/{number}")
async def get_quiz(number: int):
    """Выдаёт попытку: 10 случайных вопросов из банка, без правильных ответов."""
    if not STATE.get("state"):
        return JSONResponse({"error": "курс не активирован"}, status_code=403)
    lesson = load_lesson(number)
    if not lesson or not lesson.get("quiz"):
        return JSONResponse({"error": "вопросы ещё готовятся"}, status_code=404)
    bank = lesson["quiz"]
    picked = random.sample(bank, min(QUESTIONS_PER_ATTEMPT, len(bank)))
    STATE.setdefault("quiz_pool", {})[str(number)] = [q["id"] for q in picked]
    questions = [{"id": q["id"], "question": q.get("question"), "options": q.get("options")} for q in picked]
    return {"questions": questions, "pass_score": PASS_SCORE}


@app.post("/api/quiz/{number}")
async def submit_quiz(number: int, payload: QuizIn):
    if not STATE.get("state"):
        return JSONResponse({"error": "курс не активирован"}, status_code=403)
    lesson = load_lesson(number)
    if not lesson:
        return JSONResponse({"error": "урок не готов"}, status_code=404)
    bank = {q["id"]: q for q in (lesson.get("quiz") or [])}
    pool = STATE.get("quiz_pool", {}).get(str(number)) or list(bank)
    answers = {str(k): v for k, v in (payload.answers or {}).items()}

    details, correct = [], 0
    for question_id in pool:
        question = bank.get(question_id)
        if not question:
            continue
        given = answers.get(question_id)
        is_right = given == question.get("correct")
        correct += 1 if is_right else 0
        details.append({
            "id": question_id,
            "question": question.get("question"),
            "given": given,
            "correct": question.get("correct"),
            "ok": is_right,
            "explain": question.get("explain"),
            "options": question.get("options"),
        })
    total = len(details) or 1
    score = round(100 * correct / total)
    passed = score >= PASS_SCORE

    state = STATE["state"]
    record = state.setdefault("lessons", {}).setdefault(str(number), {})
    record["attempts"] = int(record.get("attempts", 0)) + 1
    record["score"] = max(int(record.get("score") or 0), score)
    record["passed"] = bool(record.get("passed")) or passed
    if record["passed"]:
        record["passed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    if number == TOTAL_LESSONS and record["passed"]:
        state["finished"] = True
        state["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    licensing.save_state(state["license_id"], licensing.hardware_id(), state)
    return {"score": score, "passed": passed, "details": details, "status": state_view()}


@app.post("/api/practice/{number}")
async def practice(number: int, payload: PracticeIn):
    """Тренажёр: прогон промпта сотрудника через модель (ключ не покидает сервер)."""
    if not STATE.get("state"):
        return JSONResponse({"error": "курс не активирован"}, status_code=403)
    lesson = load_lesson(number) or {}
    task = next((t for t in (lesson.get("practice") or []) if t.get("id") == payload.task_id), None)
    if task is None:
        return JSONResponse({"error": "нет такого задания"}, status_code=404)
    rubric = check_prompt(payload.prompt, task)
    answer, error = ask_model(payload.prompt, task)
    state = STATE["state"]
    log = state.setdefault("practice_log", [])
    log.append({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "lesson": number, "task": payload.task_id,
                "prompt": payload.prompt[:2000], "rubric_score": rubric["score"]})
    licensing.save_state(state["license_id"], licensing.hardware_id(), state)
    return {"answer": answer, "error": error, "rubric": rubric, "good_example": task.get("good_example")}


def check_prompt(prompt: str, task: dict) -> dict:
    """Простая проверка по рубрике: роль, контекст, детали, формат."""
    text = (prompt or "").lower()
    checks = {
        "роль": any(word in text for word in ("ты ", "вы ", "как ", "представь", "роль")),
        "контекст": any(word in text for word in ("мы ", "у нас", "клиент", "компани", "ситуац", "данные")),
        "задача с деталями": len(text.split()) >= 25,
        "формат ответа": any(word in text for word in ("формат", "таблиц", "список", "пункт", "в виде",
                                                      "текст", "письмо", "строк", "csv")),
    }
    score = round(100 * sum(checks.values()) / len(checks))
    return {"score": score, "checks": checks,
            "hint": task.get("hint") if score < 100 else None}


PROXY_AI_URL = "https://alxailab.ru/proxy_ai.php"


def _httpx_client(timeout: float):
    """Create a client using certifi's bundled CA file in onefile builds."""
    import httpx

    if getattr(sys, "frozen", False):
        import certifi
        return httpx.Client(timeout=timeout, verify=certifi.where())
    return httpx.Client(timeout=timeout)


def ask_model(prompt: str, task: dict) -> tuple[str, str | None]:
    """Вызов тренажёра через серверный прокси; ключ модели в exe не хранится."""
    import httpx

    state = STATE.get("state") or {}
    code = str(state.get("license_id") or "").strip()
    hwid = licensing.hardware_id()
    if not code or not hwid:
        return "", "курс не активирован — тренажёр недоступен"
    try:
        with _httpx_client(timeout=100) as client:
            response = client.post(
                PROXY_AI_URL,
                json={"code": code, "hwid": hwid, "prompt": (prompt or "")[:2000]},
            )
            response.raise_for_status()
            data = response.json()
        if not data.get("ok"):
            return "", "сервер тренажёра отклонил запрос"
        return str(data.get("answer") or ""), None
    except Exception as error:
        return "", f"модель не ответила: {error}"


@app.get("/api/certificate")
async def certificate():
    state = STATE.get("state")
    if not state or not state.get("finished"):
        return JSONResponse({"error": "курс не пройден"}, status_code=403)
    lessons = state.get("lessons", {})
    total = sum(int(v.get("score") or 0) for v in lessons.values()) / max(1, len(lessons))
    return {
        "name": state.get("name"),
        "license_id": state.get("license_id"),
        "finished_at": state.get("finished_at"),
        "score": round(total),
        "lessons": {k: v.get("score") for k, v in lessons.items()},
        "brand": BRAND,
        "course": COURSE,
    }


@app.get("/")
async def index():
    response = FileResponse(WEB / "index.html")
    # WebView2 кэширует страницу: после обновления курса показываем свежий файл
    response.headers["Cache-Control"] = "no-store, must-revalidate"
    return response


from fastapi.staticfiles import StaticFiles  # noqa: E402

if MEDIA.exists():
    app.mount("/media", StaticFiles(directory=str(MEDIA)), name="media")
if (resource_dir() / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(resource_dir() / "assets")), name="assets")


@app.get("/{asset:path}")
async def static_files(asset: str):
    candidate = (WEB / asset).resolve()
    if candidate.is_file() and WEB in candidate.parents:
        return FileResponse(candidate)
    return JSONResponse({"error": "not found"}, status_code=404)


def _wait_for_server(port: int, timeout: float = 8.0) -> bool:
    import socket

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def run_window():
    import webview

    server = threading.Thread(
        target=lambda: uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning"),
        daemon=True,
    )
    server.start()
    address = f"http://127.0.0.1:{PORT}/"
    _wait_for_server(PORT)

    window = webview.create_window(f"{COURSE} — {BRAND}", address,
                                   width=1180, height=820, min_size=(980, 700), hidden=True)

    def reveal(win):
        # окно показывается, когда страница уже отрисована: без белой вспышки
        time.sleep(0.5)
        try:
            win.show()
        except Exception:
            pass

    webview.start(reveal, [window])


if __name__ == "__main__":
    if "--serve" in sys.argv:
        uvicorn.run(app, host="127.0.0.1", port=PORT)
    else:
        run_window()
