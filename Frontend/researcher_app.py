import asyncio
import os
import requests
import flet as ft


BACKEND_URL = os.getenv("BACKEND_URL", "https://janusforge.zapdos.me").rstrip("/")


def fetch_jobs():
    r = requests.get(f"{BACKEND_URL}/dashboard/jobs", timeout=10)
    r.raise_for_status()
    return r.json().get("jobs", [])


def fetch_workers():
    r = requests.get(f"{BACKEND_URL}/dashboard/workers", timeout=10)
    r.raise_for_status()
    return r.json().get("workers", [])


def main(page: ft.Page):
    page.title = "GridCampus Researcher Dashboard"
    page.window_width = 1400
    page.window_height = 900
    page.scroll = ft.ScrollMode.AUTO

    status_text = ft.Text("Loading...", size=14)
    jobs_table = ft.DataTable(
        columns=[
            ft.DataColumn(ft.Text("Job ID")),
            ft.DataColumn(ft.Text("Status")),
            ft.DataColumn(ft.Text("Assigned To")),
            ft.DataColumn(ft.Text("Retries")),
            ft.DataColumn(ft.Text("Last Error")),
            ft.DataColumn(ft.Text("Dataset Size")),
            ft.DataColumn(ft.Text("VRAM")),
            ft.DataColumn(ft.Text("Created At")),
            ft.DataColumn(ft.Text("Last Heartbeat")),
        ],
        rows=[],
    )
    workers_table = ft.DataTable(
        columns=[
            ft.DataColumn(ft.Text("Worker ID")),
            ft.DataColumn(ft.Text("State")),
            ft.DataColumn(ft.Text("Online")),
            ft.DataColumn(ft.Text("Participating")),
            ft.DataColumn(ft.Text("Current Job")),
            ft.DataColumn(ft.Text("Credits")),
            ft.DataColumn(ft.Text("Jobs Run")),
            ft.DataColumn(ft.Text("CPU")),
            ft.DataColumn(ft.Text("RAM GB")),
            ft.DataColumn(ft.Text("GPU")),
            ft.DataColumn(ft.Text("VRAM GB")),
            ft.DataColumn(ft.Text("Last Seen")),
        ],
        rows=[],
    )

    summary = ft.Text("", size=14, weight=ft.FontWeight.W_600)

    def render_tables():
        try:
            jobs = fetch_jobs()
            workers = fetch_workers()
        except Exception as e:
            status_text.value = f"Backend error: {e}"
            page.update()
            return

        jobs_table.rows = [
            ft.DataRow(
                cells=[
                    ft.DataCell(ft.Text(str(j.get("id", ""))[:8])),
                    ft.DataCell(ft.Text(str(j.get("status", "")))),
                    ft.DataCell(ft.Text(str(j.get("assigned_to", ""))[:8] if j.get("assigned_to") else "-")),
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
                    ft.DataCell(ft.Text(str(w.get("current_job_id", "-"))[:8] if w.get("current_job_id") else "-")),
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

