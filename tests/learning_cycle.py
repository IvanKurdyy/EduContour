"""Browser acceptance check. Run on a separate Compose project with disposable data."""
import os
import time
from datetime import date, timedelta
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

BASE = os.getenv("SITE_URL", "http://127.0.0.1:8082")
MAIL = os.getenv("MAIL_URL", "http://127.0.0.1:8025")
RUN = uuid4().hex[:10]
TITLE = f"Геометрия · {RUN}"


def register(page, role, name):
    page.goto(BASE)
    page.get_by_role("button", name="Создать аккаунт").click()
    form = page.locator("dialog")
    form.get_by_label("Имя", exact=True).fill(name)
    form.get_by_label("Email", exact=True).fill(f"{role}-{RUN}@example.org")
    form.get_by_label("Пароль").fill("Learning-demo-2026")
    form.get_by_role("combobox").select_option(role)
    form.get_by_role("checkbox").check()
    form.get_by_role("button", name="Зарегистрироваться").click()
    expect(form).not_to_be_visible()


def add_unit(page, kind, title):
    task = kind == "task"
    page.get_by_role("button", name="Задания" if task else "Материалы", exact=True).click()
    page.get_by_role("button", name="Выдать задание" if task else "Добавить материал").click()
    form = page.locator("dialog")
    form.locator("input[name=topic]").fill("Треугольники")
    form.get_by_label("Название").fill(title)
    form.get_by_label("Содержание").fill("Найди длину стороны по теореме Пифагора.")
    if task:
        form.get_by_label("Сдать до").fill(str(date.today() + timedelta(days=2)))
    else:
        form.locator("input[type=file]").set_input_files({"name":"lesson.txt","mimeType":"text/plain","buffer":b"lesson"})
    form.get_by_role("button", name="Опубликовать").click()
    expect(page.get_by_role("heading", name=title)).to_be_visible()


def check_material_removal(teacher, student, cid, original_file):
    add_unit(teacher, "material", "Черновик")
    draft = teacher.get_by_role("article").filter(has_text="Черновик")
    draft_file = draft.get_by_role("link").get_attribute("href")
    course_url = f"{BASE}/api/courses/{cid}"
    draft_url = f"{course_url}/materials/{draft_file.split('/')[-1]}"
    task = next(u for u in teacher.request.get(course_url).json()["units"] if u["kind"] == "task")
    assert teacher.request.delete(f"{course_url}/materials/{task['id']}").status == 404
    assert student.request.delete(draft_url).status == 403
    expect(student.get_by_role("button", name="Удалить")).to_have_count(0)

    # First action on a freshly loaded course, with no other form opened.
    teacher.reload()
    remove = draft.get_by_role("button", name="Удалить")
    remove.click()
    confirmation = draft.get_by_role("group", name="Подтверждение удаления")
    expect(confirmation).to_be_visible()
    expect(confirmation).to_contain_text("Черновик")
    expect(confirmation).to_contain_text("lesson.txt")
    confirmation.get_by_role("button", name="Отмена").click()
    expect(confirmation).to_have_count(0)
    assert student.request.get(BASE + draft_file).body() == b"lesson"
    remove.click()
    confirmation.get_by_role("button", name="Подтвердить удаление").click()
    expect(draft).to_have_count(0)
    assert student.request.get(BASE + draft_file).status == 404
    assert student.request.get(BASE + original_file).body() == b"lesson"
    assert teacher.request.delete(draft_url).status == 404
    teacher.get_by_role("button", name="К курсам").click()
    card = teacher.get_by_role("article").filter(has_text=TITLE)
    expect(card).to_contain_text("Материалов · 1")
    card.get_by_role("button", name="Открыть курс").click()
    expect(teacher.get_by_role("heading", name="Конспект")).to_be_visible()


def run():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("BROWSER_CHANNEL") or None)
        teacher, student = browser.new_page(), browser.new_page(viewport={"width":390,"height":844})
        register(teacher, "teacher", "Репетитор")
        teacher.get_by_role("button", name="Создать курс").click()
        teacher.get_by_label("Название курса").fill(TITLE)
        teacher.get_by_label("Описание").fill("Практика по геометрии")
        teacher.get_by_role("button", name="Опубликовать курс").click()
        expect(teacher.get_by_role("heading", name=TITLE)).to_be_visible()
        cid = teacher.url.split("/")[-1]
        add_unit(teacher, "material", "Конспект")
        register(student, "student", "Ученик")
        assert student.request.get(f"{BASE}/api/courses/{cid}").status == 403
        student.get_by_role("button", name="Каталог", exact=True).click()
        student.get_by_role("searchbox").fill(TITLE)
        student.get_by_role("button", name="Записаться").click()
        material_url = student.get_by_role("link", name="lesson.txt").get_attribute("href")
        assert student.request.get(BASE + material_url).body() == b"lesson"
        add_unit(teacher, "task", "Катеты и гипотенуза")
        check_material_removal(teacher, student, cid, material_url)
        student.reload()
        expect(student.get_by_role("heading", name="Конспект")).to_be_visible()
        expect(student.get_by_role("heading", name="Черновик")).to_have_count(0)
        student.get_by_role("button", name="Задания", exact=True).click()
        student.get_by_role("button", name="Сдать работу").click()
        form = student.locator("dialog")
        form.get_by_label("Твой ответ").fill("5")
        form.locator("input[type=file]").set_input_files({"name":"answer.txt","mimeType":"text/plain","buffer":b"solution"})
        form.get_by_role("button", name="Отправить репетитору").click()
        expect(student.get_by_text("На проверке", exact=True)).to_be_visible()
        teacher.reload()
        teacher.get_by_role("button", name="Задания", exact=True).click()
        link = teacher.get_by_role("link", name="answer.txt").get_attribute("href")
        assert teacher.request.get(BASE + link).body() == b"solution"
        other = browser.new_page()
        register_email = f"peer-{RUN}@example.org"
        assert other.request.post(BASE+"/api/register", data={"email":register_email, "password":"Test-pass-2026","role":"student","name":"Другой ученик","consent":True}).ok
        assert other.request.post(f"{BASE}/api/courses/{cid}/join").ok
        assert other.request.get(BASE+link).status == 403
        teacher.get_by_role("button", name="Проверить", exact=True).click()
        teacher.get_by_label("Балл из 100").fill("95")
        teacher.get_by_label("Комментарий").fill("Верное решение")
        teacher.get_by_role("button", name="Сохранить результат").click()
        expect(teacher.get_by_text("95 / 100")).to_be_visible()
        student.reload()
        student.get_by_role("button", name="Прогресс", exact=True).click()
        expect(student.get_by_text("Средний балл 95",exact=False)).to_be_visible()
        expect(student.get_by_text("95 / 100")).to_be_visible()
        assert student.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for _ in range(25):
            messages = student.request.get(MAIL+"/api/v1/messages").json()["messages"]
            subjects = {m["Subject"] for m in messages if any(RUN in a["Address"] for a in m["To"])}
            if {"Работа проверена","Работа на проверку","Новое задание"} <= subjects:
                break
            time.sleep(1)
        else:
            raise AssertionError("Не все уведомления дошли в Mailpit")
        browser.close()
        print("PASS: registration, enrollment, uploads, review, privacy, progress, mobile and email")


if __name__ == "__main__":
    run()
