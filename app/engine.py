import base64, csv, io, os, shutil, threading, time, uuid, zipfile
from dataclasses import dataclass, field
from pathlib import Path

from jinja2.sandbox import SandboxedEnvironment
from PIL import Image
from pypdf import PdfWriter

from .data import PLACEHOLDER, key, safe

BASE = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = Path(os.getenv("TEMPLATES_DIR", BASE / "template_store"))
JOBS_DIR = Path(os.getenv("JOBS_DIR", BASE / "jobs"))
DEFAULTS = Path(__file__).parent / "default_templates"
MASTER_TEMPLATE = Path(__file__).parent / "achariya_reference_certificate.html"
LOGO_PATH = BASE / "static" / "achariya-logo.webp"
LOGO_FALLBACK_PATH = BASE / "static" / "achariya-logo.png"
ALLOW_REMOTE = os.getenv("ALLOW_REMOTE_ASSETS") == "1"
env = SandboxedEnvironment(autoescape=True)


def get_logo():
    path = LOGO_PATH if LOGO_PATH.exists() else LOGO_FALLBACK_PATH
    if not path.exists():
        return ""
    mime = "image/webp" if path.suffix.lower() == ".webp" else "image/png"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('utf-8')}"


LOGO_DATA = get_logo()


def get_font(weight="Regular"):
    path = BASE / "static" / "fonts" / f"Poppins-{weight}.ttf"
    if not path.exists():
        return ""
    return f"data:font/ttf;base64,{base64.b64encode(path.read_bytes()).decode('utf-8')}"


# ---------- template store ----------
@dataclass
class Template:
    name: str
    source: str
    background: str = ""


def init():
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    if not names():
        for f in DEFAULTS.glob("*.html"):
            shutil.copy(f, TEMPLATES_DIR / f.name)
    else:
        for f in DEFAULTS.glob("*.html"):
            if not (TEMPLATES_DIR / f.name).exists():
                shutil.copy(f, TEMPLATES_DIR / f.name)


def names():
    return sorted(p.stem for p in TEMPLATES_DIR.glob("*.html"))


def get(name):
    f = TEMPLATES_DIR / f"{name}.html"
    if not f.is_file():
        return None
    source = f.read_text("utf-8")
    if source.lstrip().startswith("<!-- ACHARIYA-REFERENCE-TEMPLATE -->") and MASTER_TEMPLATE.exists():
        source = MASTER_TEMPLATE.read_text("utf-8")
    bg, bgf = "", TEMPLATES_DIR / f"{name}.bg"
    if bgf.exists():
        raw = bgf.read_bytes()
        fmt = (Image.open(io.BytesIO(raw)).format or "PNG").lower()
        bg = f"data:image/{fmt};base64,{base64.b64encode(raw).decode()}"
    return Template(name, source, bg)


def save(name, source, bg_bytes=None):
    (TEMPLATES_DIR / f"{name}.html").write_text(source, "utf-8")
    bgf = TEMPLATES_DIR / f"{name}.bg"
    if bg_bytes:
        bgf.write_bytes(bg_bytes)
    elif bgf.exists():
        bgf.unlink()


def delete(name):
    for ext in ("html", "bg"):
        (TEMPLATES_DIR / f"{name}.{ext}").unlink(missing_ok=True)


def render_html(source, ctx):
    return env.from_string(source).render(**ctx)


# ---------- HTML -> PDF (Playwright, sync API in a worker thread) ----------
class PdfSession:
    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._browser, last = None, None
        for channel in ("msedge", "chrome", None):
            try:
                opts = {"channel": channel} if channel else {}
                self._browser = self._pw.chromium.launch(args=["--no-sandbox"], **opts)
                break
            except Exception as e:
                last = e
        if self._browser is None:
            self._pw.stop()
            raise RuntimeError(f"Could not start Edge, Chrome or Chromium: {last}")
        self._page = self._browser.new_page()
        self._page.route("**/*", self._guard)
        return self

    def __exit__(self, *exc):
        self._browser.close()
        self._pw.stop()

    @staticmethod
    def _guard(route):
        if ALLOW_REMOTE or route.request.url.startswith(("data:", "about:", "blob:")):
            route.continue_()
        else:
            route.abort()

    def pdf(self, html):
        self._page.set_content(html, wait_until="load")
        self._page.evaluate("document.fonts.ready.then(() => { if (window.fitAll) window.fitAll(); })")
        return self._page.pdf(prefer_css_page_size=True, print_background=True)


# ---------- jobs ----------
@dataclass
class Job:
    id: str
    total: int
    status: str = "queued"
    done: int = 0
    generated: int = 0
    message: str = ""
    created: float = field(default_factory=time.time)
    errors: list = field(default_factory=list)
    zip_path: Path | None = None

    def public(self):
        return {"id": self.id, "status": self.status, "total": self.total, "done": self.done,
                "generated": self.generated, "message": self.message, "errors": self.errors[:500],
                "error_count": len(self.errors), "ready": self.zip_path is not None}


JOBS: dict[str, Job] = {}
_LOCK = threading.Lock()  # one batch at a time so the server never runs several browsers at once


def new_job(total):
    job = Job(uuid.uuid4().hex, total)
    JOBS[job.id] = job
    return job


def cleanup(hours=24):
    cutoff = time.time() - hours * 3600
    for jid, job in list(JOBS.items()):
        if job.created < cutoff:
            JOBS.pop(jid, None)
    for d in JOBS_DIR.glob("*"):
        if d.is_dir() and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)


def run_job(job, rows, photos, has_zip, default_category, merge):
    with _LOCK:
        job.status = "running"
        try:
            _run(job, rows, photos, has_zip, default_category, merge)
        except Exception as e:  # e.g. Chromium not installed
            job.status, job.message = "failed", f"{type(e).__name__}: {e}"


def _run(job, rows, photos, has_zip, default_category, merge):
    tpls = {key(n): get(n) for n in names()}
    work = JOBS_DIR / job.id
    pdf_dir = work / "pdfs"
    pdf_dir.mkdir(parents=True)
    paths = []
    with PdfSession() as session:
        for i, row in enumerate(rows, 1):
            try:
                name = row.get("name", "")
                if not name:
                    raise ValueError("Name is empty")
                cat = row.get("category", "") or default_category
                if not cat:
                    raise ValueError("No category in the row and no default category chosen")
                tpl = tpls.get(key(cat))
                if not tpl:
                    raise ValueError(f"No template called '{cat}'")
                ident = row.get("id", "")
                photo = photos.get(key(ident or name))
                if has_zip and not photo:
                    raise ValueError(f"No photo found for '{ident or name}'")
                ctx = {**{k: v for k, v in row.items() if not k.startswith("_")},
                       "category": cat, "photo": photo or PLACEHOLDER, "background": tpl.background, "logo": get_logo(),
                       "poppins_regular": get_font("Regular"), "poppins_medium": get_font("Medium"),
                       "poppins_semibold": get_font("SemiBold"), "poppins_bold": get_font("Bold")}
                data = session.pdf(render_html(tpl.source, ctx))
                fname = "_".join(x for x in (f"{i:03d}", safe(ident, 20) if ident else "", safe(name, 40), safe(cat, 25)) if x) + ".pdf"
                (pdf_dir / fname).write_bytes(data)
                paths.append(pdf_dir / fname)
                job.generated += 1
            except Exception as e:
                job.errors.append({"row": row.get("_row"), "name": row.get("name", ""), "reason": str(e)})
            job.done = i

    if not paths:
        job.status, job.message = "failed", "No certificates were generated. Check the problems listed below."
        return
    zpath = work / "certificates.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in paths:
            z.write(p, f"certificates/{p.name}")
        if merge:
            w = PdfWriter()
            for p in paths:
                w.append(str(p))
            merged = work / "all_certificates.pdf"
            with open(merged, "wb") as f:
                w.write(f)
            z.write(merged, "all_certificates.pdf")
        if job.errors:
            buf = io.StringIO()
            wr = csv.writer(buf)
            wr.writerow(["row", "name", "problem"])
            wr.writerows([e["row"], e["name"], e["reason"]] for e in job.errors)
            z.writestr("errors.csv", "\ufeff" + buf.getvalue())
    shutil.rmtree(pdf_dir, ignore_errors=True)
    job.zip_path, job.status = zpath, "done"
