# Achariya Certificate Studio

FastAPI application for previewing branded certificate templates and generating individual or bulk PDF certificates from Excel/CSV candidate lists.

## Run on Windows PowerShell

Open PowerShell inside the `certificate-studio` project folder.

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
uvicorn app.main:app --reload --port 8000
```

Open `http://localhost:8000`.

If PowerShell blocks activation, run the commands without activating the environment by using `venv\Scripts\python.exe -m pip install -r requirements.txt`, then `venv\Scripts\python.exe -m playwright install chromium`, and `venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000`.

## Included certificate categories

- Attendance
- Appreciation
- Achievement
- Participation
- Excellence
- Merit
- Winner
- Course Completion

Each category has its own A4 landscape HTML template. The Achariya logo and candidate photo area are included in every template.

## Candidate sheet

Required columns:
- `name`
- `department` (can be a designation or class)
- `category` (must match a template name)

Optional columns include `id`, `event`, `date`, `academic_year`, `course`, `position`, `issued_by`, and `authority`.

If an `id` column is supplied, photos in the ZIP must be named using that ID, such as `CS101.jpg`. Without an ID, photo filenames should match the candidate names.

Use one ZIP containing JPG, PNG, WEBP or BMP candidate photos. Each candidate must have a matching photo.

## Main files to edit

- `static/index.html` — screen layout, full-height UI, dropdown and preview behaviour.
- `app/default_templates/` — source HTML templates copied into the template store when the store is empty.
- `template_store/` — active templates loaded by the running application. Add or replace category HTML files here to update the live templates.
- `app/main.py` — API endpoints and preview context.
- `app/engine.py` — template rendering and PDF generation.

The category dropdown lists the HTML filenames (without `.html`). For example, `Attendance.html` appears as `Attendance`.

## Notes

- Certificates are generated as A4 landscape PDFs using Playwright.
- Generated batch files are stored under `jobs/`.
- The original project used a local `template_store`; this updated package includes the new branded templates in both the default and active template folders.
