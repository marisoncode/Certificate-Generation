import base64, io, re, unicodedata, zipfile
from pathlib import PurePosixPath

import pandas as pd
from PIL import Image, ImageOps

MAX_UNZIPPED = 600 * 1024 * 1024
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
ALIASES = {
    "id": {"id", "roll", "rollno", "roll_no", "regno", "reg_no", "register_no", "registration_no", "candidate_id", "photo_id"},
    "name": {"name", "candidate", "candidate_name", "student_name", "full_name"},
    "department": {"department", "dept", "branch", "course"},
    "category": {"category", "certificate", "certificate_type", "type", "template"},
}
_SVG = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 130'><rect width='100' height='130' fill='#dfe4ea'/>"
        "<circle cx='50' cy='48' r='20' fill='#9aa5b1'/><path d='M12 130c0-30 18-46 38-46s38 16 38 46z' fill='#9aa5b1'/></svg>")
PLACEHOLDER = "data:image/svg+xml;base64," + base64.b64encode(_SVG.encode()).decode()


def key(text):
    """Loose match key: 'CS-101', 'cs 101' and 'cs_101' all become 'cs101'."""
    return re.sub(r"[\s_\-]+", "", str(text).casefold())


def safe(text, limit=60):
    """Filename-safe text that keeps Tamil and other scripts intact."""
    out = "".join(c if unicodedata.category(c)[0] in "LMN" or c in "-_" else "_" for c in str(text).strip())
    return re.sub(r"_+", "_", out).strip("_")[:limit] or "x"


def _norm(h):
    return re.sub(r"[^a-z0-9]+", "_", str(h).strip().lower()).strip("_")


def read_table(filename, content):
    ext = filename.lower().rsplit(".", 1)[-1]
    if ext == "csv":
        for enc in ("utf-8-sig", "utf-16", "cp1252"):
            try:
                df = pd.read_csv(io.BytesIO(content), dtype=str, keep_default_na=False, encoding=enc)
                break
            except Exception:
                continue
        else:
            raise ValueError("Could not read the CSV file. Save it as CSV UTF-8 and try again.")
    elif ext in ("xlsx", "xlsm"):
        try:
            df = pd.read_excel(io.BytesIO(content), dtype=str, keep_default_na=False)
        except Exception:
            raise ValueError("Could not read the Excel file. Make sure it is a valid .xlsx file.")
    else:
        raise ValueError("Upload the candidate list as .xlsx or .csv.")

    cols, seen = {}, set()
    for c in df.columns:
        n = _norm(c)
        canon = next((k for k, v in ALIASES.items() if n in v), n)
        if not canon or canon in seen:
            continue
        if not canon.isidentifier():
            canon = "c_" + canon
        seen.add(canon)
        cols[c] = canon
    df = df[list(cols)].rename(columns=cols)
    if "name" not in df.columns:
        raise ValueError(f"The sheet needs a 'name' column. Columns found: {', '.join(map(str, df.columns)) or 'none'}.")

    rows = []
    for i, rec in enumerate(df.to_dict("records"), start=2):
        rec = {k: str(v).strip() for k, v in rec.items()}
        if any(rec.values()):
            rec["_row"] = i
            rows.append(rec)
    return rows


def load_photos(content):
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise ValueError("The photos file is not a valid ZIP archive.")
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if sum(i.file_size for i in infos) > MAX_UNZIPPED:
        raise ValueError("The photos ZIP is too large once unpacked (limit 600 MB).")
    photos, warnings = {}, []
    for info in infos:
        p = PurePosixPath(info.filename.replace("\\", "/"))
        if "__MACOSX" in p.parts or p.name.startswith(".") or p.suffix.lower() not in IMG_EXT:
            continue
        try:
            img = ImageOps.exif_transpose(Image.open(io.BytesIO(zf.read(info)))).convert("RGB")
            img.thumbnail((600, 800))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=88)
        except Exception:
            warnings.append(f"Could not read photo '{p.name}'.")
            continue
        k = key(p.stem)
        if k in photos:
            warnings.append(f"Two photos share the ID '{p.stem}'. The later one was used.")
        photos[k] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    return photos, warnings
