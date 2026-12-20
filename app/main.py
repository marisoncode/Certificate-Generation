import io, re, threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import TemplateSyntaxError
from PIL import Image

from . import engine
from .data import PLACEHOLDER, load_photos, read_table, safe

MAX_ROWS = 5000
MAX_DATA = 10 * 1024 * 1024
MAX_ZIP = 400 * 1024 * 1024


@asynccontextmanager
async def lifespan(_):
    engine.init()
    engine.cleanup()
    yield


app = FastAPI(title="Certificate Studio", lifespan=lifespan)


def bad(message, problems=None):
    return HTTPException(400, {"message": message, "problems": problems or []})


@app.get("/api/templates")
def list_templates():
    return {"templates": engine.names()}


@app.post("/api/templates")
async def upload_template(name: str = Form(...), file: UploadFile = File(...), background: UploadFile | None = File(None)):
    tname = safe(name, 50)
    raw = await file.read()
    if len(raw) > 2 * 1024 * 1024:
        raise bad("The template file is larger than 2 MB.")
    try:
        source = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise bad("Save the template as UTF-8.")
    if not re.search(r"\{\{\s*name\b", source):
        raise bad("The template must contain {{ name }} where the candidate's name goes.")
    try:
        engine.env.parse(source)
    except TemplateSyntaxError as e:
        raise bad(f"Template error on line {e.lineno}: {e.message}")
    bg = None
    if background is not None and background.filename:
        bg = await background.read()
        try:
            Image.open(io.BytesIO(bg)).verify()
        except Exception:
            raise bad("The background is not a valid image (use PNG or JPG).")
    engine.save(tname, source, bg)
    return {"name": tname}


@app.delete("/api/templates/{name}")
def delete_template(name: str):
    if name not in engine.names():
        raise HTTPException(404, "Template not found")
    engine.delete(name)
    return {"deleted": name}


@app.get("/api/templates/{name}/preview", response_class=HTMLResponse)
def preview(name: str):
    tpl = engine.get(name) if safe(name, 50) == name else None
    if not tpl:
        raise HTTPException(404, "Template not found")
    ctx = {"name": "Arun Kumar", "department": "Computer Science", "id": "CS101", "category": name,
           "achievement": "For successfully attending the programme",
           "academic_year": "2026 - 2027", "signatory": "Principal",
           "designation": "Achariya World Class Education",
           "event": "Annual Technical Symposium 2026", "date": "12 March 2026",
           "photo": PLACEHOLDER, "background": tpl.background, "logo": engine.get_logo(),
           "poppins_regular": engine.get_font("Regular"), "poppins_medium": engine.get_font("Medium"),
           "poppins_semibold": engine.get_font("SemiBold"), "poppins_bold": engine.get_font("Bold")}
    return engine.render_html(tpl.source, ctx)


@app.get("/api/sample.csv")
def sample():
    text = ("id,name,department,category,event,date\n"
            "CS101,Arun Kumar,Computer Science,Participation,Annual Technical Symposium 2026,12 March 2026\n"
            "EC204,அருண் குமார்,Electronics,Winner,Annual Technical Symposium 2026,12 March 2026\n"
            "ME310,Priya Raman,Mechanical,Merit,Annual Technical Symposium 2026,12 March 2026\n")
    return Response("\ufeff" + text, media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=candidates_sample.csv"})


@app.post("/api/jobs")
async def create_job(data_file: UploadFile = File(...), photos_zip: UploadFile = File(...),
                     default_category: str = Form(""), merge: bool = Form(False)):
    engine.cleanup()
    content = await data_file.read()
    if len(content) > MAX_DATA:
        raise bad("The candidate list is larger than 10 MB.")
    try:
        rows = await run_in_threadpool(read_table, data_file.filename or "", content)
    except ValueError as e:
        raise bad(str(e))
    if not rows:
        raise bad("The sheet has no candidate rows.")
    if len(rows) > MAX_ROWS:
        raise bad(f"The sheet has {len(rows)} rows. The limit is {MAX_ROWS} per batch.")
    if default_category and default_category not in engine.names():
        raise bad(f"There is no template called '{default_category}'.")
    if "category" not in rows[0] and not default_category:
        raise bad("Add a 'category' column to the sheet or choose a default category.")

    if not photos_zip.filename:
        raise bad("Upload the photos ZIP. Every certificate needs a photo.")
    zbytes = await photos_zip.read()
    if len(zbytes) > MAX_ZIP:
        raise bad("The photos ZIP is larger than 400 MB.")
    try:
        photos, warnings = await run_in_threadpool(load_photos, zbytes)
    except ValueError as e:
        raise bad(str(e))
    has_zip = True

    job = engine.new_job(len(rows))
    threading.Thread(target=engine.run_job, args=(job, rows, photos, has_zip, default_category, merge), daemon=True).start()
    return {"job_id": job.id, "total": len(rows), "warnings": warnings}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = engine.JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found or expired")
    return job.public()


@app.get("/api/jobs/{job_id}/download")
def download(job_id: str):
    job = engine.JOBS.get(job_id)
    if not job or not job.zip_path or not job.zip_path.exists():
        raise HTTPException(404, "The ZIP is not ready or has expired")
    return FileResponse(job.zip_path, filename="certificates.zip", media_type="application/zip")


app.mount("/", StaticFiles(directory=Path(__file__).resolve().parent.parent / "static", html=True), name="static")