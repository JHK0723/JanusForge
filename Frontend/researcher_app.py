import asyncio
from pathlib import Path
import os

import flet as ft
import requests
from supabase import create_client
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(REPO_ROOT / ".env")


BACKEND_URL = os.getenv("BACKEND_URL", "https://janusforge.zapdos.me").rstrip("/")


def fetch_jobs(backend_url: str):
    r = requests.get(f"{backend_url}/dashboard/jobs", timeout=10)
    r.raise_for_status()
    return r.json().get("jobs", [])


def fetch_workers(backend_url: str):
    r = requests.get(f"{backend_url}/dashboard/workers", timeout=10)
    r.raise_for_status()
    return r.json().get("workers", [])


def login_researcher(email: str, password: str) -> str:
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_anon_key = os.getenv("SUPABASE_ANON_KEY")

    if not supabase_url or not supabase_anon_key:
        raise ValueError("SUPABASE_URL and SUPABASE_ANON_KEY are required")

    client = create_client(supabase_url, supabase_anon_key)
    auth = client.auth.sign_in_with_password({"email": email, "password": password})

    if not auth or not auth.session:
        raise RuntimeError("Researcher login failed")

    return auth.session.access_token


def submit_job(
    backend_url: str, token: str, code_string: str, dataset_url: str, dataset_size: int
) -> dict:
    resp = requests.post(
        f"{backend_url.rstrip('/')}/submit_job",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "code_string": code_string,
            "dataset_url": dataset_url,
            "dataset_size": dataset_size,
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def main(page: ft.Page):
    page.title = "GridCampus Researcher Dashboard"
    page.window_width = 1400
    page.window_height = 900
    page.scroll = ft.ScrollMode.AUTO

    status_text = ft.Text("Loading...", size=14)
    submission_status = ft.Text("", size=14)

    backend_field = ft.TextField(label="Backend URL", value=BACKEND_URL, width=500)
    researcher_email_field = ft.TextField(
        label="Researcher Email", value=os.getenv("RESEARCHER_EMAIL", ""), width=320
    )
    researcher_password_field = ft.TextField(
        label="Researcher Password",
        value=os.getenv("RESEARCHER_PASSWORD", ""),
        password=True,
        can_reveal_password=True,
        width=320,
    )
    dataset_url_field = ft.TextField(
        label="Dataset URL (Google Drive)",
        value=os.getenv("DEMO_DATASET_URL", ""),
        width=900,
    )
    dataset_size_field = ft.TextField(label="Dataset Size", value="1", width=180)
    selected_code_file = ft.Text("Code file: none selected", size=13)

    selected_code_string = {"value": ""}

    jobs_table = ft.DataTable(
        columns=[
            ft.DataColumn(label=ft.Text("Job ID")),
            ft.DataColumn(label=ft.Text("Status")),
            ft.DataColumn(label=ft.Text("Assigned To")),
            ft.DataColumn(label=ft.Text("Retries")),
            ft.DataColumn(label=ft.Text("Last Error")),
            ft.DataColumn(label=ft.Text("Dataset Size")),
            ft.DataColumn(label=ft.Text("VRAM")),
            ft.DataColumn(label=ft.Text("Created At")),
            ft.DataColumn(label=ft.Text("Last Heartbeat")),
        ],
        rows=[],
    )
    workers_table = ft.DataTable(
        columns=[
            ft.DataColumn(label=ft.Text("Worker ID")),
            ft.DataColumn(label=ft.Text("State")),
            ft.DataColumn(label=ft.Text("Online")),
            ft.DataColumn(label=ft.Text("Participating")),
            ft.DataColumn(label=ft.Text("Current Job")),
            ft.DataColumn(label=ft.Text("Credits")),
            ft.DataColumn(label=ft.Text("Jobs Run")),
            ft.DataColumn(label=ft.Text("CPU")),
            ft.DataColumn(label=ft.Text("RAM GB")),
            ft.DataColumn(label=ft.Text("GPU")),
            ft.DataColumn(label=ft.Text("VRAM GB")),
            ft.DataColumn(label=ft.Text("Last Seen")),
        ],
        rows=[],
    )

    summary = ft.Text("", size=14, weight=ft.FontWeight.W_600)

    def on_pick_file(e):
        if not e.files:
            return

        file_path = e.files[0].path
        if not file_path:
            selected_code_file.value = "File picker did not return a local path"
            page.update()
            return

        try:
            code = Path(file_path).read_text(encoding="utf-8")
        except Exception as exc:
            selected_code_file.value = f"Failed to read file: {exc}"
            page.update()
            return

        selected_code_string["value"] = code
        selected_code_file.value = (
            f"Code file: {Path(file_path).name} ({len(code)} chars)"
        )
        page.update()

    picker = ft.FilePicker()
    picker.on_result = on_pick_file
    page.overlay.append(picker)

    def do_submit(_):
        backend_url = backend_field.value.strip().rstrip("/")
        email = researcher_email_field.value.strip()
        password = researcher_password_field.value
        dataset_url = dataset_url_field.value.strip()

        if not selected_code_string["value"]:
            submission_status.value = "Select a Python code file first"
            page.update()
            return

        if not backend_url or not email or not password or not dataset_url:
            submission_status.value = (
                "Backend URL, credentials, and dataset URL are required"
            )
            page.update()
            return

        try:
            dataset_size = int(dataset_size_field.value.strip())
        except Exception:
            submission_status.value = "Dataset size must be an integer"
            page.update()
            return

        submission_status.value = "Submitting job..."
        page.update()

        try:
            token = login_researcher(email, password)
            result = submit_job(
                backend_url=backend_url,
                token=token,
                code_string=selected_code_string["value"],
                dataset_url=dataset_url,
                dataset_size=dataset_size,
            )
            submission_status.value = f"Submitted: job_id={result.get('job_id')} vram={result.get('vram_tag')}"
        except Exception as exc:
            submission_status.value = f"Submit failed: {exc}"

        page.update()

    def render_tables():
        backend_url = backend_field.value.strip().rstrip("/")
        if not backend_url:
            status_text.value = "Backend URL missing"
            page.update()
            return

        try:
            jobs = fetch_jobs(backend_url)
            workers = fetch_workers(backend_url)
        except Exception as exc:
            status_text.value = f"Backend error: {exc}"
            page.update()
            return

        jobs_table.rows = [
            ft.DataRow(
                cells=[
                    ft.DataCell(ft.Text(str(j.get("id", ""))[:8])),
                    ft.DataCell(ft.Text(str(j.get("status", "")))),
                    ft.DataCell(
                        ft.Text(
                            str(j.get("assigned_to", ""))[:8]
                            if j.get("assigned_to")
                            else "-"
                        )
                    ),
                    ft.DataCell(ft.Text(str(j.get("retry_count", 0)))),
                    ft.DataCell(ft.Text(str(j.get("last_error", "-"))[:50])),
                    ft.DataCell(ft.Text(str(j.get("dataset_size", "")))),
                    ft.DataCell(ft.Text(str(j.get("vram_tag", "")))),
                    ft.DataCell(ft.Text(str(j.get("created_at", ""))[:19])),
                    ft.DataCell(ft.Text(str(j.get("last_heartbeat", "-"))[:19])),
                ]
            )
            for j in jobs
        ]

        workers_table.rows = [
            ft.DataRow(
                cells=[
                    ft.DataCell(ft.Text(str(w.get("worker_id", ""))[:8])),
                    ft.DataCell(ft.Text(str(w.get("state", "")))),
                    ft.DataCell(ft.Text(str(w.get("online", "")))),
                    ft.DataCell(ft.Text(str(w.get("participating", "")))),
                    ft.DataCell(
                        ft.Text(
                            str(w.get("current_job_id", "-"))[:8]
                            if w.get("current_job_id")
                            else "-"
                        )
                    ),
                    ft.DataCell(ft.Text(str(w.get("credits", 0)))),
                    ft.DataCell(ft.Text(str(w.get("total_jobs_run", 0)))),
                    ft.DataCell(ft.Text(str(w.get("cpu_cores", "-")))),
                    ft.DataCell(ft.Text(str(w.get("ram_gb", "-")))),
                    ft.DataCell(ft.Text(str(w.get("gpu_available", "-")))),
                    ft.DataCell(ft.Text(str(w.get("vram_gb", "-")))),
                    ft.DataCell(ft.Text(str(w.get("last_seen", "-"))[:19])),
                ]
            )
            for w in workers
        ]

        running = len([j for j in jobs if j.get("status") == "IN_PROGRESS"])
        pending = len([j for j in jobs if j.get("status") == "PENDING"])
        failed = len([j for j in jobs if j.get("status") == "FAILED"])
        online = len([w for w in workers if w.get("online")])
        summary.value = (
            f"Jobs: total={len(jobs)} running={running} pending={pending} failed={failed} | "
            f"Workers: total={len(workers)} online={online}"
        )
        status_text.value = "Auto-refresh: 3s"
        page.update()

    async def auto_refresh():
        while True:
            render_tables()
            await asyncio.sleep(3)

    page.add(
        ft.Column(
            controls=[
                ft.Text("Researcher Dashboard", size=28, weight=ft.FontWeight.BOLD),
                ft.Text(
                    "Submit jobs from local Python files and monitor worker/job state",
                    size=14,
                ),
                ft.Divider(),
                ft.Text("Job Submission", size=20, weight=ft.FontWeight.BOLD),
                backend_field,
                ft.Row(controls=[researcher_email_field, researcher_password_field]),
                dataset_url_field,
                ft.Row(
                    controls=[
                        dataset_size_field,
                        ft.ElevatedButton(
                            "Choose Python File",
                            on_click=lambda _: picker.pick_files(
                                dialog_title="Select Python training file",
                                allowed_extensions=["py"],
                                allow_multiple=False,
                            ),
                        ),
                        ft.ElevatedButton("Submit Job", on_click=do_submit),
                    ]
                ),
                selected_code_file,
                submission_status,
                ft.Divider(),
                summary,
                status_text,
                ft.Divider(),
                ft.Text("Worker Roster", size=20, weight=ft.FontWeight.BOLD),
                ft.Container(content=workers_table, padding=10),
                ft.Divider(),
                ft.Text("Jobs", size=20, weight=ft.FontWeight.BOLD),
                ft.Container(content=jobs_table, padding=10),
            ]
        )
    )

    page.run_task(auto_refresh)


if __name__ == "__main__":
    ft.app(target=main)
