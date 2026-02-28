import asyncio
import os
import threading
from pathlib import Path

import flet as ft
import requests
from dotenv import load_dotenv
from supabase import create_client
import json

from Engine.worker_service import WorkerService
from Frontend.session_store import (
    clear_worker_session,
    load_worker_session,
    save_worker_session,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(REPO_ROOT / ".env")

BACKEND_URL = os.getenv("BACKEND_URL", "https://janusforge.zapdos.me").rstrip("/")

PALETTE = {
    "bg": "#E9EDF2",
    "bg_alt": "#F6F8FA",
    "surface": "#FFFFFF",
    "surface_alt": "#F8FAFC",
    "border": "#D7DEE7",
    "border_strong": "#C6CFD9",
    "text": "#0B1220",
    "text_muted": "#4B5B6B",
    "text_subtle": "#6B7A8A",
    "primary": "#0F5EF6",
    "primary_dark": "#0B4FD0",
    "success": "#12824B",
    "info": "#0E7490",
    "danger": "#B42318",
}
RADIUS = 12


def fetch_jobs(backend_url: str):
    r = requests.get(f"{backend_url}/dashboard/jobs", timeout=10)
    r.raise_for_status()
    return r.json().get("jobs", [])


def fetch_workers(backend_url: str):
    r = requests.get(f"{backend_url}/dashboard/workers", timeout=10)
    r.raise_for_status()
    return r.json().get("workers", [])


def fetch_text_asset(url: str) -> str:
    r = requests.get(url, timeout=15)
    r.raise_for_status()
    return r.text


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


def _validate_worker_login(email: str, password: str) -> None:
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_anon_key = os.getenv("SUPABASE_ANON_KEY")

    if not supabase_url or not supabase_anon_key:
        raise ValueError("SUPABASE_URL and SUPABASE_ANON_KEY are required")

    client = create_client(supabase_url, supabase_anon_key)
    auth = client.auth.sign_in_with_password({"email": email, "password": password})
    if not auth or not auth.session:
        raise RuntimeError("Worker login failed")


def submit_job(
    backend_url: str,
    token: str,
    code_string: str,
    dataset_url: str,
    dataset_size: int,
    hpo_trials: int,
    hpo_direction: str,
) -> dict:
    resp = requests.post(
        f"{backend_url.rstrip('/')}/submit_job",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "code_string": code_string,
            "dataset_url": dataset_url,
            "dataset_size": dataset_size,
            "hpo_enabled": hpo_trials > 1,
            "hpo_n_trials": hpo_trials,
            "hpo_direction": hpo_direction,
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def _metric_card(
    title: str, value: str, accent: str = PALETTE["primary"]
) -> ft.Container:
    return ft.Container(
        content=ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Container(
                            width=6, height=6, bgcolor=accent, border_radius=6
                        ),
                        ft.Text(
                            title,
                            size=12,
                            color=PALETTE["text_subtle"],
                            weight=ft.FontWeight.W_500,
                        ),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Text(
                    value, size=22, color=PALETTE["text"], weight=ft.FontWeight.W_700
                ),
            ],
            spacing=6,
        ),
        bgcolor=PALETTE["surface"],
        border=ft.border.all(1, PALETTE["border"]),
        border_radius=RADIUS,
        padding=16,
        ink=True,
    )


def _section(title: str, subtitle: str, controls: list[ft.Control]) -> ft.Container:
    return ft.Container(
        content=ft.Column(
            controls=[
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Text(
                                title,
                                size=17,
                                weight=ft.FontWeight.W_600,
                                color=PALETTE["text"],
                            ),
                            ft.Container(
                                content=ft.Text(
                                    subtitle, size=12, color=PALETTE["text_subtle"]
                                ),
                                bgcolor=PALETTE["surface_alt"],
                                border=ft.border.all(1, PALETTE["border"]),
                                border_radius=20,
                                padding=ft.padding.symmetric(horizontal=10, vertical=4),
                            ),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    ),
                    padding=ft.padding.symmetric(horizontal=6, vertical=2),
                    bgcolor=PALETTE["surface"],
                ),
                ft.Container(height=6),
                *controls,
            ],
            spacing=10,
            tight=True,
        ),
        bgcolor=PALETTE["surface"],
        border=ft.border.all(1, PALETTE["border"]),
        border_radius=RADIUS,
        padding=18,
    )


def _build_worker_tab(page: ft.Page, auto_start: bool = False) -> ft.Control:
    service = WorkerService()
    action = {"value": "idle"}

    saved = load_worker_session()
    worker_email = os.getenv("WORKER_EMAIL", "").strip()
    backend_url = os.getenv("BACKEND_URL", "https://janusforge.zapdos.me").strip()
    email_default = (saved.get("email") or worker_email).strip()
    password_default = saved.get("password") or os.getenv("WORKER_PASSWORD", "")
    backend_default = (saved.get("backend_url") or backend_url).strip().rstrip("/")

    backend_field = ft.TextField(
        label="Backend URL",
        value=backend_default,
        width=620,
        border_radius=10,
        focused_border_color=PALETTE["primary"],
    )
    email_field = ft.TextField(
        label="Worker Email",
        value=email_default,
        width=620,
        border_radius=10,
        focused_border_color=PALETTE["primary"],
    )
    password_field = ft.TextField(
        label="Worker Password",
        value=password_default,
        password=True,
        can_reveal_password=True,
        width=620,
        border_radius=10,
        focused_border_color=PALETTE["primary"],
    )
    worker_email_label = ft.Text(
        f"Worker email (active): {worker_email or '(not set)'}",
        size=13,
        color=PALETTE["text_subtle"],
    )
    backend_label = ft.Text(
        f"Backend URL: {backend_default}",
        size=13,
        color=PALETTE["text_subtle"],
    )

    worker_identity = ft.Text("Worker ID: -", size=14, color=PALETTE["text"])
    connection_state = ft.Text(
        "Connection: Disconnected",
        size=16,
        weight=ft.FontWeight.W_600,
        color=PALETTE["text"],
    )
    current_job = ft.Text("Current job: -", size=14, color=PALETTE["text"])
    phase = ft.Text("Phase: INIT", size=14, color=PALETTE["text"])
    heartbeat = ft.Text("Last heartbeat: -", size=13, color=PALETTE["text_muted"])
    last_metric = ft.Text("Last metric: -", size=13, color=PALETTE["text_muted"])
    status_message = ft.Text("Status: Idle", size=13, color=PALETTE["text_muted"])
    hardware_text = ft.Text("", size=13, color=PALETTE["text_subtle"])
    connect_spinner = ft.ProgressRing(
        width=18, height=18, visible=False, stroke_width=2
    )

    connect_button = ft.ElevatedButton(
        text="Connect",
        icon=ft.Icons.PLAY_CIRCLE_OUTLINE,
        style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=10),
            padding=ft.padding.symmetric(horizontal=20, vertical=14),
            text_style=ft.TextStyle(size=14, weight=ft.FontWeight.W_600),
        ),
    )

    def refresh_button_label(state: dict | None = None):
        st = state or service.get_state()
        running = bool(st.get("running"))

        if action["value"] == "connecting" and not running:
            connect_button.text = "Connecting..."
            connect_button.icon = ft.Icons.HOURGLASS_TOP
            connect_button.disabled = True
            connect_spinner.visible = True
            return
        if action["value"] == "disconnecting" and running:
            connect_button.text = "Disconnecting..."
            connect_button.icon = ft.Icons.HOURGLASS_BOTTOM
            connect_button.disabled = True
            connect_spinner.visible = True
            return

        connect_spinner.visible = False
        connect_button.disabled = False
        if running:
            connect_button.text = "Disconnect"
            connect_button.icon = ft.Icons.POWER_SETTINGS_NEW
            connect_button.style = ft.ButtonStyle(
                bgcolor=PALETTE["danger"],
                color="#FFFFFF",
                shape=ft.RoundedRectangleBorder(radius=10),
                padding=ft.padding.symmetric(horizontal=20, vertical=14),
                text_style=ft.TextStyle(size=14, weight=ft.FontWeight.W_600),
            )
        else:
            connect_button.text = "Connect"
            connect_button.icon = ft.Icons.PLAY_CIRCLE_OUTLINE
            connect_button.style = ft.ButtonStyle(
                bgcolor=PALETTE["primary"],
                color="#FFFFFF",
                shape=ft.RoundedRectangleBorder(radius=10),
                padding=ft.padding.symmetric(horizontal=20, vertical=14),
                text_style=ft.TextStyle(size=14, weight=ft.FontWeight.W_600),
            )

    def run_start():
        try:
            service.start()
        except Exception as exc:
            status_message.value = f"Status: start failed ({exc})"
            action["value"] = "idle"
            refresh_button_label()
            page.update()

    def run_stop():
        try:
            service.stop()
        finally:
            action["value"] = "idle"
            refresh_button_label()
            page.update()

    def on_connect_click(_):
        st = service.get_state()
        running = bool(st.get("running"))

        if action["value"] in {"connecting", "disconnecting"}:
            return

        if running:
            action["value"] = "disconnecting"
            status_message.value = "Status: stopping gracefully..."
            refresh_button_label(st)
            page.update()
            threading.Thread(target=run_stop, daemon=True).start()
            return

        action["value"] = "connecting"
        status_message.value = "Status: connecting..."
        refresh_button_label(st)
        page.update()
        threading.Thread(target=run_start, daemon=True).start()

    connect_button.on_click = on_connect_click
    refresh_button_label()
    quick_refresh = ft.OutlinedButton(
        text="Refresh State",
        icon=ft.Icons.REFRESH,
        style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=10),
            color=PALETTE["text"],
            side=ft.BorderSide(1, PALETTE["border_strong"]),
        ),
    )

    def start_participation():
        st = service.get_state()
        if st.get("running"):
            return
        action["value"] = "connecting"
        status_message.value = "Status: connecting..."
        refresh_button_label(st)
        page.update()
        threading.Thread(target=run_start, daemon=True).start()

    worker_metrics = ft.Row(
        controls=[
            _metric_card("Connection", "Disconnected"),
            _metric_card("Phase", "INIT", accent=PALETTE["info"]),
            _metric_card("Current Job", "-", accent=PALETTE["success"]),
        ],
        wrap=True,
        spacing=12,
    )

    def render_state():
        st = service.get_state()
        worker_id = st.get("worker_id")
        running = bool(st.get("running"))

        worker_identity.value = f"Worker ID: {worker_id[:8] if worker_id else '-'}"
        connection_state.value = (
            f"Connection: {'Connected' if running else 'Disconnected'}"
        )
        current_job.value = f"Current job: {st.get('current_job_id') or '-'}"
        phase.value = f"Phase: {st.get('phase') or '-'}"
        hb = st.get("last_heartbeat")
        heartbeat.value = f"Last heartbeat: {hb if hb else '-'}"
        metric = st.get("last_metric")
        last_metric.value = f"Last metric: {metric if metric is not None else '-'}"
        status_message.value = f"Status: {st.get('message') or '-'}"

        hw = st.get("hardware", {})
        hardware_text.value = (
            f"Hardware | CPU: {hw.get('cpu_count')} | RAM: {hw.get('ram_gb')} GB | "
            f"GPU: {hw.get('gpu_available')} | VRAM: {hw.get('vram_gb')} GB"
        )

        worker_metrics.controls = [
            _metric_card("Connection", "Connected" if running else "Disconnected"),
            _metric_card("Phase", str(st.get("phase") or "-"), accent=PALETTE["info"]),
            _metric_card(
                "Current Job",
                str(st.get("current_job_id") or "-"),
                accent=PALETTE["success"],
            ),
        ]

        if action["value"] == "connecting" and running:
            action["value"] = "idle"
        if action["value"] == "disconnecting" and not running:
            action["value"] = "idle"

        refresh_button_label(st)
        page.update()

    quick_refresh.on_click = lambda _: render_state()

    def on_worker_login(_):
        nonlocal service
        email = email_field.value.strip()
        password = password_field.value
        selected_backend = backend_field.value.strip().rstrip("/")
        if not email or not password or not selected_backend:
            status_message.value = "Status: worker email, password, and backend URL are required"
            page.update()
            return

        status_message.value = "Status: validating worker login..."
        page.update()

        try:
            _validate_worker_login(email, password)
            save_worker_session(
                email=email, password=password, backend_url=selected_backend
            )
            os.environ["WORKER_EMAIL"] = email
            os.environ["WORKER_PASSWORD"] = password
            os.environ["BACKEND_URL"] = selected_backend
            previous = service
            if previous.get_state().get("running"):
                previous.stop(timeout=10)
            service = WorkerService()
            worker_email_label.value = f"Worker email (active): {email}"
            backend_label.value = f"Backend URL: {selected_backend}"
            status_message.value = "Status: worker login saved. Ready to connect."
        except Exception as exc:
            status_message.value = f"Status: worker login failed ({exc})"
        page.update()

    def on_clear_worker_login(_):
        nonlocal service
        try:
            if service.get_state().get("running"):
                service.stop(timeout=10)
        except Exception:
            pass
        clear_worker_session()
        os.environ.pop("WORKER_EMAIL", None)
        os.environ.pop("WORKER_PASSWORD", None)
        email_field.value = ""
        password_field.value = ""
        worker_email_label.value = "Worker email (active): (not set)"
        status_message.value = "Status: worker credentials cleared"
        action["value"] = "idle"
        try:
            service = WorkerService()
        except Exception:
            pass
        refresh_button_label()
        page.update()

    login_button = ft.ElevatedButton(
        text="Save Worker Login",
        icon=ft.Icons.LOGIN,
        on_click=on_worker_login,
        style=ft.ButtonStyle(
            bgcolor=PALETTE["primary"],
            color="#FFFFFF",
            shape=ft.RoundedRectangleBorder(radius=10),
            padding=ft.padding.symmetric(horizontal=18, vertical=12),
            text_style=ft.TextStyle(size=13, weight=ft.FontWeight.W_600),
        ),
    )
    clear_login_button = ft.TextButton(
        text="Clear Worker Login",
        icon=ft.Icons.DELETE_OUTLINE,
        on_click=on_clear_worker_login,
    )

    async def auto_refresh():
        while True:
            render_state()
            await asyncio.sleep(3)

    def on_close(_):
        try:
            service.stop(timeout=10)
        except Exception:
            pass

    page.on_close = on_close

    if auto_start:
        start_participation()

    page.run_task(auto_refresh)

    return ft.Container(
        content=ft.Column(
            controls=[
                _section(
                    "Worker Console",
                    "Connect this machine to the JanusForge worker network and monitor runtime state.",
                    [
                        backend_field,
                        email_field,
                        password_field,
                        ft.Row(controls=[login_button, clear_login_button], spacing=8),
                        ft.Divider(color=PALETTE["border"]),
                        worker_email_label,
                        ft.Row(
                            controls=[connect_button, connect_spinner, quick_refresh],
                            spacing=10,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        backend_label,
                        connection_state,
                        worker_identity,
                        current_job,
                        phase,
                        heartbeat,
                        last_metric,
                        status_message,
                        ft.Divider(color=PALETTE["border"]),
                        hardware_text,
                    ],
                ),
                worker_metrics,
            ],
            spacing=14,
        ),
        padding=ft.padding.only(top=4, bottom=8),
    )


def _build_researcher_tab(page: ft.Page) -> ft.Control:
    status_text = ft.Text("Loading...", size=13, color=PALETTE["text_subtle"])
    submission_status = ft.Text("", size=13, color=PALETTE["text_muted"])

    researcher_email_field = ft.TextField(
        label="Researcher Email",
        value=os.getenv("RESEARCHER_EMAIL", ""),
        width=320,
        border_radius=10,
        focused_border_color=PALETTE["primary"],
    )
    researcher_password_field = ft.TextField(
        label="Researcher Password",
        value=os.getenv("RESEARCHER_PASSWORD", ""),
        password=True,
        can_reveal_password=True,
        width=320,
        border_radius=10,
        focused_border_color=PALETTE["primary"],
    )
    dataset_url_field = ft.TextField(
        label="Dataset URL (Google Drive)",
        value=os.getenv("DEMO_DATASET_URL", ""),
        width=900,
        border_radius=10,
        focused_border_color=PALETTE["primary"],
    )
    dataset_size_field = ft.TextField(
        label="Dataset Size",
        value="1",
        width=180,
        border_radius=10,
        focused_border_color=PALETTE["primary"],
    )
    hpo_trials_field = ft.TextField(
        label="HPO Trials",
        value="1",
        width=180,
        border_radius=10,
        focused_border_color=PALETTE["primary"],
    )
    hpo_direction_field = ft.Dropdown(
        label="HPO Direction",
        width=200,
        value="maximize",
        options=[
            ft.dropdown.Option("maximize"),
            ft.dropdown.Option("minimize"),
        ],
    )
    selected_code_file = ft.Text(
        "Code file: none selected", size=13, color=PALETTE["text_subtle"]
    )
    selected_code_string = {"value": ""}

    jobs_table = ft.DataTable(
        columns=[
            ft.DataColumn(label=ft.Text("View")),
            ft.DataColumn(label=ft.Text("Job ID")),
            ft.DataColumn(label=ft.Text("Kind")),
            ft.DataColumn(label=ft.Text("Status")),
            ft.DataColumn(label=ft.Text("Progress")),
            ft.DataColumn(label=ft.Text("Assigned To")),
            ft.DataColumn(label=ft.Text("Retries")),
            ft.DataColumn(label=ft.Text("Last Error")),
            ft.DataColumn(label=ft.Text("Result")),
            ft.DataColumn(label=ft.Text("Dataset Size")),
            ft.DataColumn(label=ft.Text("VRAM")),
            ft.DataColumn(label=ft.Text("Created At")),
            ft.DataColumn(label=ft.Text("Last Heartbeat")),
        ],
        rows=[],
        heading_row_color=PALETTE["surface_alt"],
        data_row_min_height=40,
        data_row_max_height=46,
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
        heading_row_color=PALETTE["surface_alt"],
        data_row_min_height=40,
        data_row_max_height=46,
    )

    summary = ft.Text("", size=14, weight=ft.FontWeight.W_600, color=PALETTE["text"])
    refresh_ring = ft.ProgressRing(width=18, height=18, stroke_width=2, visible=False)
    stat_cards = ft.Row(
        controls=[
            _metric_card("Total Jobs", "0"),
            _metric_card("Running", "0", accent=PALETTE["info"]),
            _metric_card("Online Workers", "0", accent=PALETTE["success"]),
        ],
        wrap=True,
        spacing=12,
    )

    leaderboard_header = ft.Row(
        controls=[
            ft.Text(
                "Top Results",
                size=13,
                weight=ft.FontWeight.W_600,
                color=PALETTE["text"],
            ),
            ft.Text(
                "Completed jobs ranked by metric.",
                size=12,
                color=PALETTE["text_subtle"],
            ),
        ],
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
    )
    leaderboard_rows = ft.Column(spacing=6)

    selected_job_id = {"value": None}
    jobs_cache = {"value": []}
    log_url = {"value": None}

    result_metric = ft.Text("Metric: -", size=13, color=PALETTE["text"])
    result_status = ft.Text("Status: -", size=13, color=PALETTE["text"])
    result_best_params = ft.Text("Best params: -", size=13, color=PALETTE["text"])
    result_summary = ft.Text("Summary: -", size=13, color=PALETTE["text_muted"])
    result_error = ft.Text("Last error: -", size=12, color=PALETTE["text_subtle"])
    result_log_field = ft.TextField(
        value="",
        multiline=True,
        read_only=True,
        min_lines=6,
        max_lines=10,
        border_radius=10,
    )
    result_images = ft.Row(wrap=True, spacing=12)
    load_log_button = ft.OutlinedButton(
        "Load Log",
        icon=ft.Icons.DESCRIPTION_OUTLINED,
        style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=10),
            color=PALETTE["text"],
            side=ft.BorderSide(1, PALETTE["border_strong"]),
        ),
    )
    load_log_button.disabled = True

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

    picker = ft.FilePicker(on_result=on_pick_file)
    page.overlay.append(picker)

    def _parse_artifacts(value):
        if not value:
            return []
        if isinstance(value, list):
            return value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                return parsed if isinstance(parsed, list) else []
            except Exception:
                return []
        return []

    def _parse_summary(value):
        if not value:
            return None
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
        return None

    def _select_job(job_id: str, auto_load_log: bool = True):
        selected_job_id["value"] = job_id
        job = next((j for j in jobs_cache["value"] if j.get("id") == job_id), None)
        if not job:
            return

        metric = job.get("result_metric")
        result_metric.value = f"Metric: {metric if metric is not None else '-'}"
        result_status.value = f"Status: {job.get('status') or '-'}"

        summary_obj = _parse_summary(job.get("result_summary"))
        best_params = job.get("result_best_params")
        if not best_params and summary_obj:
            best_params = summary_obj.get("best_params")
        if isinstance(best_params, str):
            try:
                parsed_best = json.loads(best_params)
                if isinstance(parsed_best, dict):
                    best_params = parsed_best
            except Exception:
                pass

        if isinstance(best_params, dict) and best_params:
            pretty = ", ".join([f"{k}={v}" for k, v in best_params.items()])
            result_best_params.value = f"Best params: {pretty}"
        else:
            result_best_params.value = "Best params: -"

        if summary_obj and summary_obj.get("hpo_progress"):
            p = summary_obj["hpo_progress"]
            result_summary.value = (
                f"Summary: {summary_obj.get('status', 'running')} | "
                f"trials {p.get('terminal', 0)}/{p.get('total', 0)} "
                f"(ok={p.get('completed', 0)} failed={p.get('failed', 0)})"
            )
        else:
            result_summary.value = f"Summary: {job.get('result_summary') or '-'}"

        result_error.value = f"Last error: {job.get('last_error') or '-'}"

        artifacts = _parse_artifacts(job.get("result_artifacts"))
        images = [
            a for a in artifacts if str(a.get("content_type", "")).startswith("image/")
        ]
        result_images.controls = [
            ft.Container(
                content=ft.Image(
                    src=a.get("url", ""), width=300, height=200, fit=ft.ImageFit.CONTAIN
                ),
                bgcolor=PALETTE["surface_alt"],
                border=ft.border.all(1, PALETTE["border"]),
                border_radius=10,
                padding=8,
            )
            for a in images
        ]

        log_artifact = next(
            (
                a
                for a in artifacts
                if a.get("content_type") == "text/plain"
                or str(a.get("name", "")).lower().endswith((".log", ".txt"))
            ),
            None,
        )
        log_url["value"] = log_artifact.get("url") if log_artifact else None
        load_log_button.disabled = log_url["value"] is None
        result_log_field.value = "" if log_url["value"] else "No log available."
        if auto_load_log and log_url["value"]:
            _load_log(None)
        page.update()

    def _load_log(_):
        if not log_url["value"]:
            return
        try:
            text = fetch_text_asset(log_url["value"])
            result_log_field.value = text[:8000]
        except Exception as exc:
            result_log_field.value = f"Failed to load log: {exc}"
        page.update()

    load_log_button.on_click = _load_log

    def do_submit(_):
        email = researcher_email_field.value.strip()
        password = researcher_password_field.value
        dataset_url = dataset_url_field.value.strip()

        if not selected_code_string["value"]:
            submission_status.value = "Select a Python code file first"
            page.update()
            return

        if not email or not password or not dataset_url:
            submission_status.value = "Credentials and dataset URL are required"
            page.update()
            return

        try:
            dataset_size = int(dataset_size_field.value.strip())
        except Exception:
            submission_status.value = "Dataset size must be an integer"
            page.update()
            return

        try:
            hpo_trials = int(hpo_trials_field.value.strip())
            if hpo_trials < 1:
                raise ValueError
        except Exception:
            submission_status.value = "HPO trials must be an integer >= 1"
            page.update()
            return

        hpo_direction = str(hpo_direction_field.value or "maximize")

        submission_status.value = "Submitting job..."
        page.update()

        try:
            token = login_researcher(email, password)
            result = submit_job(
                backend_url=BACKEND_URL,
                token=token,
                code_string=selected_code_string["value"],
                dataset_url=dataset_url,
                dataset_size=dataset_size,
                hpo_trials=hpo_trials,
                hpo_direction=hpo_direction,
            )
            if result.get("job_kind") == "HPO_PARENT":
                submission_status.value = (
                    f"Submitted HPO parent: job_id={result.get('job_id')} "
                    f"study={result.get('study_name')} trials={result.get('hpo_n_trials')}"
                )
            else:
                submission_status.value = f"Submitted: job_id={result.get('job_id')} vram={result.get('vram_tag')}"
        except Exception as exc:
            submission_status.value = f"Submit failed: {exc}"

        page.update()

    def render_tables():
        refresh_ring.visible = True
        page.update()

        try:
            jobs = fetch_jobs(BACKEND_URL)
            workers = fetch_workers(BACKEND_URL)
        except Exception as exc:
            status_text.value = f"Backend error: {exc}"
            refresh_ring.visible = False
            page.update()
            return

        all_jobs = jobs
        jobs = [j for j in all_jobs if j.get("job_kind") != "HPO_TRIAL"]
        jobs_cache["value"] = jobs

        def _make_select_handler(job_id: str | None):
            if not job_id:
                return None
            return lambda e: _select_job(job_id)

        def _progress_text(item: dict) -> str:
            total = item.get("hpo_total_trials")
            if not total:
                return "-"
            completed = int(item.get("hpo_completed_trials") or 0)
            failed_count = int(item.get("hpo_failed_trials") or 0)
            terminal = completed + failed_count
            return f"{terminal}/{total}"

        jobs_table.rows = [
            ft.DataRow(
                cells=[
                    ft.DataCell(
                        ft.OutlinedButton(
                            "View",
                            icon=ft.Icons.VISIBILITY_OUTLINED,
                            on_click=_make_select_handler(j.get("id")),
                            style=ft.ButtonStyle(
                                shape=ft.RoundedRectangleBorder(radius=10),
                                color=PALETTE["text"],
                                side=ft.BorderSide(1, PALETTE["border_strong"]),
                            ),
                        )
                    ),
                    ft.DataCell(ft.Text(str(j.get("id", ""))[:8])),
                    ft.DataCell(ft.Text(str(j.get("job_kind", "SINGLE")))),
                    ft.DataCell(ft.Text(str(j.get("status", "")))),
                    ft.DataCell(ft.Text(_progress_text(j))),
                    ft.DataCell(
                        ft.Text(
                            str(j.get("assigned_to", ""))[:8]
                            if j.get("assigned_to")
                            else "-"
                        )
                    ),
                    ft.DataCell(ft.Text(str(j.get("retry_count", 0)))),
                    ft.DataCell(ft.Text(str(j.get("last_error", "-"))[:50])),
                    ft.DataCell(
                        ft.Text(
                            str(j.get("result_metric"))
                            if j.get("result_metric") is not None
                            else "-"
                        )
                    ),
                    ft.DataCell(ft.Text(str(j.get("dataset_size", "")))),
                    ft.DataCell(ft.Text(str(j.get("vram_tag", "")))),
                    ft.DataCell(ft.Text(str(j.get("created_at", ""))[:19])),
                    ft.DataCell(ft.Text(str(j.get("last_heartbeat", "-"))[:19])),
                ],
            )
            for j in jobs
        ]

        completed = [
            j
            for j in jobs
            if j.get("status") == "COMPLETED" and j.get("result_metric") is not None
        ]
        completed_sorted = sorted(
            completed, key=lambda item: item.get("result_metric") or 0.0, reverse=True
        )[:5]
        leaderboard_rows.controls = [
            ft.Container(
                content=ft.Row(
                    controls=[
                        ft.Text(
                            str(item.get("id", ""))[:8], size=12, color=PALETTE["text"]
                        ),
                        ft.Text(
                            f"metric={item.get('result_metric')}",
                            size=12,
                            color=PALETTE["text_subtle"],
                        ),
                        ft.Text(
                            str(item.get("completed_at", ""))[:19] or "-",
                            size=12,
                            color=PALETTE["text_subtle"],
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                padding=ft.padding.symmetric(horizontal=8, vertical=6),
                bgcolor=PALETTE["surface_alt"],
                border=ft.border.all(1, PALETTE["border"]),
                border_radius=8,
            )
            for item in completed_sorted
        ]
        if not leaderboard_rows.controls:
            leaderboard_rows.controls = [
                ft.Text(
                    "No completed jobs with metrics yet.",
                    size=12,
                    color=PALETTE["text_subtle"],
                )
            ]

        if selected_job_id["value"] and any(
            j.get("id") == selected_job_id["value"] for j in jobs
        ):
            _select_job(selected_job_id["value"], auto_load_log=False)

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

        stat_cards.controls = [
            _metric_card("Total Jobs", str(len(jobs))),
            _metric_card("Running", str(running), accent=PALETTE["info"]),
            _metric_card("Online Workers", str(online), accent=PALETTE["success"]),
        ]
        summary.value = (
            f"Jobs: total={len(jobs)} running={running} pending={pending} failed={failed} | "
            f"Workers: total={len(workers)} online={online}"
        )
        status_text.value = "Auto-refresh: 3s"
        refresh_ring.visible = False
        page.update()

    refresh_now_button = ft.OutlinedButton(
        "Refresh Dashboard",
        icon=ft.Icons.REFRESH,
        on_click=lambda _: render_tables(),
        style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=10),
            color=PALETTE["text"],
            side=ft.BorderSide(1, PALETTE["border_strong"]),
        ),
    )

    async def auto_refresh():
        while True:
            render_tables()
            await asyncio.sleep(3)

    page.run_task(auto_refresh)

    return ft.Container(
        content=ft.Column(
            controls=[
                _section(
                    "Researcher Dashboard",
                    "Submit single jobs or distributed HPO studies and monitor worker/job state.",
                    [
                        ft.Row(
                            controls=[
                                researcher_email_field,
                                researcher_password_field,
                            ],
                            wrap=True,
                        ),
                        dataset_url_field,
                        ft.Row(
                            controls=[
                                dataset_size_field,
                                hpo_trials_field,
                                hpo_direction_field,
                                ft.ElevatedButton(
                                    "Choose Python File",
                                    icon=ft.Icons.UPLOAD_FILE,
                                    on_click=lambda _: picker.pick_files(
                                        dialog_title="Select Python training file",
                                        allowed_extensions=["py"],
                                        allow_multiple=False,
                                    ),
                                    style=ft.ButtonStyle(
                                        bgcolor=PALETTE["primary_dark"],
                                        color="#FFFFFF",
                                        shape=ft.RoundedRectangleBorder(radius=10),
                                    ),
                                ),
                                ft.ElevatedButton(
                                    "Submit Job",
                                    icon=ft.Icons.SEND,
                                    on_click=do_submit,
                                    style=ft.ButtonStyle(
                                        bgcolor=PALETTE["primary"],
                                        color="#FFFFFF",
                                        shape=ft.RoundedRectangleBorder(radius=10),
                                    ),
                                ),
                            ],
                            wrap=True,
                        ),
                        selected_code_file,
                        submission_status,
                    ],
                ),
                stat_cards,
                _section(
                    "Result Leaderboard",
                    "Top completed jobs ranked by metric.",
                    [leaderboard_header, leaderboard_rows],
                ),
                _section(
                    "Job Results",
                    "Use View in the jobs table to load metrics, best params, logs, and plots.",
                    [
                        ft.Row(
                            controls=[
                                result_metric,
                                result_status,
                                result_best_params,
                                result_error,
                            ],
                            wrap=True,
                        ),
                        result_summary,
                        ft.Text("Plots", size=12, color=PALETTE["text_subtle"]),
                        result_images,
                        ft.Row(controls=[load_log_button], spacing=8),
                        result_log_field,
                    ],
                ),
                ft.Row(
                    controls=[
                        summary,
                        ft.Row(controls=[refresh_now_button, refresh_ring], spacing=8),
                    ],
                    wrap=True,
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                status_text,
                _section(
                    "Worker Roster",
                    "Connected workers and runtime capabilities.",
                    [
                        ft.Container(
                            content=ft.Row([workers_table], scroll=ft.ScrollMode.AUTO),
                            padding=4,
                        )
                    ],
                ),
                _section(
                    "Jobs",
                    "Live job execution states and assignment.",
                    [
                        ft.Container(
                            content=ft.Row([jobs_table], scroll=ft.ScrollMode.AUTO),
                            padding=4,
                        )
                    ],
                ),
            ],
            spacing=14,
            scroll=ft.ScrollMode.AUTO,
        ),
        padding=ft.padding.only(top=4, bottom=8),
    )


def main(
    page: ft.Page, default_tab: str = "researcher", auto_start_worker: bool = False
):
    page.title = "JanusForge Control Center"
    page.window_width = 1440
    page.window_height = 920
    page.scroll = ft.ScrollMode.AUTO
    page.padding = 0
    page.bgcolor = PALETTE["bg"]
    page.theme_mode = ft.ThemeMode.LIGHT
    page.theme = ft.Theme(
        color_scheme_seed=PALETTE["primary"],
        font_family="Segoe UI",
        visual_density=ft.VisualDensity.COMFORTABLE,
    )

    researcher_tab = _build_researcher_tab(page)
    worker_tab = _build_worker_tab(page, auto_start=auto_start_worker)

    selected_index = 1 if default_tab.lower() == "worker" else 0

    tabs = ft.Tabs(
        selected_index=selected_index,
        animation_duration=280,
        divider_color=PALETTE["border"],
        indicator_color=PALETTE["primary"],
        label_color=PALETTE["text"],
        unselected_label_color=PALETTE["text_subtle"],
        tabs=[
            ft.Tab(
                text="Researcher",
                icon=ft.Icons.SCIENCE_OUTLINED,
                content=researcher_tab,
            ),
            ft.Tab(
                text="Worker",
                icon=ft.Icons.COMPUTER_OUTLINED,
                content=worker_tab,
            ),
        ],
        expand=1,
    )

    backend_host = BACKEND_URL.replace("https://", "").replace("http://", "")

    page.add(
        ft.Container(
            expand=True,
            gradient=ft.LinearGradient(
                begin=ft.Alignment(-1, -1),
                end=ft.Alignment(1, 1),
                colors=[PALETTE["bg"], "#F5F7FA", "#EEF2F6"],
            ),
            content=ft.Container(
                padding=ft.padding.symmetric(horizontal=28, vertical=22),
                content=ft.Column(
                    controls=[
                        ft.Container(
                            content=ft.Row(
                                controls=[
                                    ft.Column(
                                        controls=[
                                            ft.Text(
                                                "JanusForge",
                                                size=28,
                                                weight=ft.FontWeight.W_700,
                                                color=PALETTE["text"],
                                            ),
                                            ft.Text(
                                                "Unified control center for researcher operations and worker participation.",
                                                size=13,
                                                color=PALETTE["text_subtle"],
                                            ),
                                        ],
                                        spacing=2,
                                    ),
                                    ft.Row(
                                        controls=[
                                            ft.Container(
                                                content=ft.Row(
                                                    controls=[
                                                        ft.Icon(
                                                            ft.Icons.CLOUD_OUTLINED,
                                                            size=16,
                                                            color=PALETTE[
                                                                "text_subtle"
                                                            ],
                                                        ),
                                                        ft.Text(
                                                            backend_host,
                                                            size=12,
                                                            color=PALETTE[
                                                                "text_subtle"
                                                            ],
                                                        ),
                                                    ],
                                                    spacing=6,
                                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                                ),
                                                border=ft.border.all(
                                                    1, PALETTE["border"]
                                                ),
                                                border_radius=20,
                                                padding=ft.padding.symmetric(
                                                    horizontal=12, vertical=6
                                                ),
                                                bgcolor=PALETTE["surface"],
                                            ),
                                            ft.Container(
                                                content=ft.Text(
                                                    "Enterprise",
                                                    size=12,
                                                    color=PALETTE["primary"],
                                                    weight=ft.FontWeight.W_600,
                                                ),
                                                border=ft.border.all(
                                                    1, PALETTE["border"]
                                                ),
                                                border_radius=20,
                                                padding=ft.padding.symmetric(
                                                    horizontal=12, vertical=6
                                                ),
                                                bgcolor=PALETTE["surface_alt"],
                                            ),
                                        ],
                                        spacing=10,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                ],
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            padding=ft.padding.only(bottom=10),
                        ),
                        tabs,
                    ],
                    spacing=12,
                    expand=True,
                ),
            ),
        )
    )


if __name__ == "__main__":
    ft.app(target=main)
