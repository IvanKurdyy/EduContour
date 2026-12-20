import hashlib
import logging
import os
import secrets
import smtplib
import time
from contextlib import asynccontextmanager
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from threading import Event, Thread
from urllib.parse import quote, urlsplit
from uuid import uuid4

import boto3
import psycopg
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from pydantic import BaseModel, EmailStr, Field
from pwdlib import PasswordHash
from typing import Literal

ROOT = Path(__file__).parent
BUCKET = "learning"
LIMIT = 10 * 1024 * 1024
passwords = PasswordHash.recommended()
s3 = boto3.client("s3", endpoint_url="http://storage:9000", region_name="us-east-1",
                  aws_access_key_id="educontour", aws_secret_access_key=os.environ["STORAGE_PASSWORD"])


def connect():
    return psycopg.connect(host="db", dbname="educontour", user="edu", row_factory=dict_row)


def database():
    with connect() as db:
        yield db


def delete_attachments(stop):
    while not stop.is_set():
        try:
            with connect() as db:
                row = db.execute(
                    "SELECT object_key FROM file_deletions LIMIT 1 FOR UPDATE SKIP LOCKED"
                ).fetchone()
                if row:
                    s3.delete_object(Bucket=BUCKET, Key=row["object_key"])
                    db.execute("DELETE FROM file_deletions WHERE object_key=%s", (row["object_key"],))
            if row:
                continue
        except Exception:
            logging.exception("Attachment deletion will retry")
        stop.wait(10)


def deliver(stop):
    while not stop.is_set():
        try:
            with connect() as db:
                db.execute("""
                    INSERT INTO mail_queue(recipient,subject,body,event)
                    SELECT u.email,'Завтра срок сдачи',t.title,'due-'||t.id||'-'||u.id
                    FROM units t JOIN members m ON m.course=t.course JOIN users u ON u.id=m.student
                    WHERE t.due=(now() AT TIME ZONE 'Europe/Moscow')::date + 1
                    AND NOT EXISTS (SELECT FROM submissions s WHERE s.unit=t.id AND s.student=u.id)
                    ON CONFLICT(event) DO NOTHING""")
            while not stop.is_set():
                with connect() as db:
                    msg = db.execute("SELECT * FROM mail_queue WHERE delivered IS NULL ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED").fetchone()
                    if not msg:
                        break
                    letter = EmailMessage()
                    letter["From"], letter["To"], letter["Subject"] = "school@educontour.local", msg["recipient"], msg["subject"]
                    letter.set_content(msg["body"])
                    with smtplib.SMTP("mail", 1025, timeout=5) as smtp:
                        smtp.send_message(letter)
                    db.execute("UPDATE mail_queue SET delivered=now() WHERE id=%s", (msg["id"],))
        except Exception:
            logging.exception("Mail delivery will retry")
        stop.wait(10)


@asynccontextmanager
async def lifespan(app):
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(8082)")
        db.execute("CREATE TABLE IF NOT EXISTS schema_versions (name text PRIMARY KEY)")
        for migration in sorted((ROOT / "migrations").glob("*.sql")):
            if not db.execute("SELECT 1 FROM schema_versions WHERE name=%s", (migration.name,)).fetchone():
                db.execute(migration.read_text(encoding="utf-8"))
                db.execute("INSERT INTO schema_versions VALUES (%s)", (migration.name,))
    for attempt in range(45):
        try:
            if BUCKET not in [b["Name"] for b in s3.list_buckets()["Buckets"]]:
                s3.create_bucket(Bucket=BUCKET)
            break
        except Exception:
            if attempt == 44:
                raise
            time.sleep(1)
    stop = Event()
    workers = [Thread(target=job, args=(stop,), daemon=True) for job in (deliver, delete_attachments)]
    for worker in workers:
        worker.start()
    yield
    stop.set()
    for worker in workers:
        worker.join(timeout=6)


app = FastAPI(title="EduContour", lifespan=lifespan)
STATIC = ROOT / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")

# Keep the Vue template and cached browser assets in sync across Docker builds.
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
for asset in ("app.js", "style.css"):
    version = hashlib.sha256((STATIC / asset).read_bytes()).hexdigest()[:16]
    INDEX = INDEX.replace(f"/static/{asset}", f"/static/{asset}?v={version}")


@app.middleware("http")
async def same_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method in {"POST", "DELETE"} and origin and urlsplit(origin).netloc != request.headers.get("host"):
        return JSONResponse({"detail": "Недопустимый источник запроса"}, status_code=403)
    result = await call_next(request)
    result.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path.startswith("/api"):
        result.headers["Cache-Control"] = "no-store"
    return result


@app.get("/")
def index():
    return HTMLResponse(INDEX, headers={"Cache-Control": "no-store"})


@app.get("/api/health")
def health(db=Depends(database)):
    db.execute("SELECT 1")
    s3.head_bucket(Bucket=BUCKET)
    return {"ok": True}


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def viewer(request: Request, db=Depends(database)):
    return db.execute("""SELECT u.id,name,email,role FROM sessions s JOIN users u ON u.id=s.uid
        WHERE token=%s AND expires>now()""", (digest(request.cookies.get("session", "")),)).fetchone()


def member(user=Depends(viewer)):
    if not user:
        raise HTTPException(401, "Войди в кабинет")
    return user


def role(user, expected):
    if user["role"] != expected:
        raise HTTPException(403, "Действие недоступно для этой роли")


class Login(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class Register(Login):
    name: str = Field(min_length=1, max_length=80)
    role: Literal["student", "teacher"]
    consent: bool


def session(db, response, uid):
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE expires <= now()")
    db.execute("INSERT INTO sessions(token,uid) VALUES (%s,%s)", (digest(token), uid))
    response.set_cookie("session", token, httponly=True, samesite="strict", max_age=604800)
    return {"ok": True}


@app.post("/api/register")
def register(data: Register, response: Response, db=Depends(database)):
    if not data.consent or not data.name.strip():
        raise HTTPException(400, "Укажи имя и подтверди согласие")
    row = db.execute("""INSERT INTO users(name,email,password,role) VALUES (%s,%s,%s,%s)
        ON CONFLICT(email) DO NOTHING RETURNING id""",
        (data.name.strip(), str(data.email).lower(), passwords.hash(data.password), data.role)).fetchone()
    if not row:
        raise HTTPException(409, "Этот email уже зарегистрирован")
    return session(db, response, row["id"])


@app.post("/api/login")
def login(data: Login, response: Response, db=Depends(database)):
    row = db.execute("SELECT id,password FROM users WHERE email=%s", (str(data.email).lower(),)).fetchone()
    if not row or not passwords.verify(data.password, row["password"]):
        raise HTTPException(401, "Проверь email и пароль")
    return session(db, response, row["id"])


@app.post("/api/logout")
def logout(request: Request, response: Response, db=Depends(database)):
    db.execute("DELETE FROM sessions WHERE token=%s", (digest(request.cookies.get("session", "")),))
    response.delete_cookie("session")
    return {"ok": True}


@app.get("/api/me")
def me(user=Depends(viewer)):
    return user


@app.get("/api/courses")
def courses(user=Depends(viewer), db=Depends(database)):
    uid = user["id"] if user else 0
    return db.execute("""SELECT c.*,u.name AS teacher, c.owner=%s OR EXISTS
        (SELECT FROM members WHERE course=c.id AND student=%s) AS mine,
        (SELECT count(*) FROM units WHERE course=c.id AND kind='task') AS tasks,
        (SELECT count(*) FROM units WHERE course=c.id AND kind='material') AS materials
        FROM courses c JOIN users u ON u.id=c.owner ORDER BY c.id DESC""", (uid, uid)).fetchall()


class Course(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=2000)


@app.post("/api/courses")
def create_course(data: Course, user=Depends(member), db=Depends(database)):
    role(user, "teacher")
    if not data.title.strip() or not data.description.strip():
        raise HTTPException(400, "Заполни название и описание")
    return db.execute("INSERT INTO courses(owner,title,description) VALUES (%s,%s,%s) RETURNING id",
                      (user["id"], data.title.strip(), data.description.strip())).fetchone()


def access(db, cid, user, owner_only=False):
    row = db.execute("SELECT * FROM courses WHERE id=%s", (cid,)).fetchone()
    if not row:
        raise HTTPException(404, "Курс не найден")
    if row["owner"] != user["id"] and (owner_only or not db.execute(
        "SELECT 1 FROM members WHERE course=%s AND student=%s", (cid, user["id"])).fetchone()):
        raise HTTPException(403, "Курс недоступен")
    return row


@app.post("/api/courses/{cid}/join")
def enroll(cid: int, user=Depends(member), db=Depends(database)):
    role(user, "student")
    if not db.execute("SELECT 1 FROM courses WHERE id=%s", (cid,)).fetchone():
        raise HTTPException(404, "Курс не найден")
    db.execute("INSERT INTO members VALUES (%s,%s) ON CONFLICT DO NOTHING", (cid, user["id"]))
    return {"ok": True}


@app.get("/api/courses/{cid}")
def detail(cid: int, user=Depends(member), db=Depends(database)):
    course = access(db, cid, user)
    course["units"] = db.execute("SELECT id,topic,title,body,kind,due,filename FROM units WHERE course=%s ORDER BY id", (cid,)).fetchall()
    course["students"] = db.execute("""SELECT u.id,u.name FROM members m JOIN users u ON u.id=m.student
        WHERE m.course=%s AND (%s OR u.id=%s) ORDER BY u.name""", (cid, course["owner"] == user["id"], user["id"])).fetchall()
    course["submissions"] = db.execute("""SELECT s.id,s.unit,s.student,s.body,s.filename,s.score,s.feedback,s.sent
        FROM submissions s JOIN units t ON t.id=s.unit WHERE t.course=%s AND (%s OR s.student=%s)
        ORDER BY s.sent DESC""", (cid, course["owner"] == user["id"], user["id"])).fetchall()
    return course


def upload(file):
    if not file or not file.filename:
        return None, None
    data = file.file.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise HTTPException(413, "Максимальный размер файла — 10 МБ")
    key = uuid4().hex
    s3.put_object(Bucket=BUCKET, Key=key, Body=data)
    return key, Path(file.filename.replace(chr(92), "/")).name[:200]


@app.post("/api/courses/{cid}/units")
def add_unit(cid: int, kind: Literal["material","task"] = Form(), topic: str = Form(max_length=100),
             title: str = Form(max_length=160), body: str = Form("", max_length=10000), due: date | None = Form(None),
             file: UploadFile | None = File(None), user=Depends(member), db=Depends(database)):
    access(db, cid, user, owner_only=True)
    if not title.strip() or not topic.strip() or not (body.strip() or file) or (kind == "task" and not due):
        raise HTTPException(400, "Добавь тему, название, текст или файл. Для задания нужен срок сдачи.")
    key, name = upload(file)
    row = db.execute("""INSERT INTO units(course,kind,topic,title,body,due,object_key,filename)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""", (cid,kind,topic.strip(),title.strip(),body,due if kind=="task" else None,key,name)).fetchone()
    if kind == "task":
        db.execute("""INSERT INTO mail_queue(recipient,subject,body) SELECT email,'Новое задание',%s FROM users
            JOIN members ON student=users.id WHERE course=%s""", (f"{title} · Сдать до {due}", cid))
    return row


@app.delete("/api/courses/{cid}/materials/{material_id}")
def delete_material(cid: int, material_id: int, user=Depends(member), db=Depends(database)):
    access(db, cid, user, owner_only=True)
    removed = db.execute(
        """DELETE FROM units WHERE course=%s AND id=%s AND kind='material'
           RETURNING object_key""", (cid, material_id)
    ).fetchone()
    if not removed:
        raise HTTPException(404, "Материал не найден. Обнови страницу курса.")
    if removed["object_key"]:
        # Queue cleanup in the same transaction so a rollback preserves the attachment.
        db.execute("INSERT INTO file_deletions(object_key) VALUES (%s)", (removed["object_key"],))
    return {"ok": True}


@app.post("/api/tasks/{tid}/submit")
def submit(tid: int, body: str = Form("", max_length=10000), file: UploadFile | None = File(None),
           user=Depends(member), db=Depends(database)):
    role(user, "student")
    task = db.execute("SELECT * FROM units WHERE id=%s AND kind='task'", (tid,)).fetchone()
    if not task:
        raise HTTPException(404, "Задание не найдено")
    course = access(db, task["course"], user)
    if not body.strip() and not file:
        raise HTTPException(400, "Приложи файл или напиши ответ")
    if not db.execute("""INSERT INTO submissions(unit,student,body) VALUES (%s,%s,%s)
        ON CONFLICT DO NOTHING RETURNING id""", (tid,user["id"],body)).fetchone():
        raise HTTPException(409, "Работа уже отправлена")
    key,name = upload(file)
    db.execute("UPDATE submissions SET object_key=%s,filename=%s WHERE unit=%s AND student=%s", (key,name,tid,user["id"]))
    db.execute("INSERT INTO mail_queue(recipient,subject,body) SELECT email,'Работа на проверку',%s FROM users WHERE id=%s",
               (task["title"], course["owner"]))
    return {"ok": True}


class Review(BaseModel):
    score: int = Field(ge=0, le=100)
    feedback: str = Field(min_length=1, max_length=4000)


@app.post("/api/submissions/{sid}/review")
def review(sid: int, data: Review, user=Depends(member), db=Depends(database)):
    row = db.execute("""SELECT s.student,t.course,t.title FROM submissions s JOIN units t ON t.id=s.unit
        WHERE s.id=%s""", (sid,)).fetchone()
    if not row:
        raise HTTPException(404, "Работа не найдена")
    access(db, row["course"], user, owner_only=True)
    if not data.feedback.strip():
        raise HTTPException(400, "Добавь комментарий")
    db.execute("UPDATE submissions SET score=%s,feedback=%s WHERE id=%s", (data.score,data.feedback,sid))
    db.execute("INSERT INTO mail_queue(recipient,subject,body) SELECT email,'Работа проверена',%s FROM users WHERE id=%s",
               (f"{row['title']} · {data.score}/100\n{data.feedback}", row["student"]))
    return {"ok": True}


@app.get("/api/files/{kind}/{item}")
def download(kind: Literal["unit","submission"], item: int, user=Depends(member), db=Depends(database)):
    sql = "SELECT course,object_key,filename FROM units WHERE id=%s" if kind == "unit" else """
        SELECT t.course,s.student,s.object_key,s.filename FROM submissions s JOIN units t ON t.id=s.unit WHERE s.id=%s"""
    row = db.execute(sql, (item,)).fetchone()
    if not row or not row["object_key"]:
        raise HTTPException(404, "Файл не найден")
    course = access(db, row["course"], user)
    if kind == "submission" and user["id"] not in (course["owner"], row["student"]):
        raise HTTPException(403, "Нет доступа к этой работе")
    stream = s3.get_object(Bucket=BUCKET, Key=row["object_key"])["Body"]
    def chunks():
        try:
            yield from stream.iter_chunks(65536)
        finally:
            stream.close()
    return StreamingResponse(chunks(), media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row["filename"], safe="")})
