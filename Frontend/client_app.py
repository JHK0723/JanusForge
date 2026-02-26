import asyncio
import os
import threading
import flet as ft

from Engine.worker_service import WorkerService


def main(page: ft.Page, auto_start: bool = False):
    page.title = "GridCampus Worker Client"
    page.window_width = 900
    page.window_height = 700
    page.scroll = ft.ScrollMode.AUTO

    service = WorkerService()

    worker_email = os.getenv("WORKER_EMAIL", "(not set)")
    backend_url = os.getenv("BACKEND_URL", "https://janusforge.zapdos.me")

    worker_identity = ft.Text("Worker ID: -", size=14)
    connection_state = ft.Text(
        "Connection: Disconnected", size=16, weight=ft.FontWeight.W_600
    )
    current_job = ft.Text("Current job: -", size=16)
    phase = ft.Text("Phase: INIT", size=16)
    heartbeat = ft.Text("Last heartbeat: -", size=14)
    last_metric = ft.Text("Last metric: -", size=14)
    status_message = ft.Text("Status: Idle", size=14)
    toggle = ft.Switch(label="Participate in network", value=False)

    hardware_text = ft.Text("", size=14)

    def run_start():
        try:
            service.start()
        except Exception as e:
            status_message.value = f"Status: start failed ({e})"
            toggle.value = False
            page.update()

    def run_stop():
        service.stop()

    def on_toggle(e):
        if e.control.value:
            status_message.value = "Status: connecting..."
            page.update()
            threading.Thread(target=run_start, daemon=True).start()
        else:
            status_message.value = "Status: stopping gracefully..."
            page.update()
            threading.Thread(target=run_stop, daemon=True).start()

    toggle.on_change = on_toggle

    def start_participation():
        if toggle.value:
            return
        toggle.value = True
        status_message.value = "Status: connecting..."
        page.update()
        threading.Thread(target=run_start, daemon=True).start()

    def render_state():
        st = service.get_state()
        worker_id = st.get("worker_id")
        worker_identity.value = f"Worker ID: {worker_id[:8] if worker_id else '-'}"
        connection_state.value = (
            f"Connection: {'Connected' if st.get('running') else 'Disconnected'}"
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

        desired = bool(st.get("participating"))
        if toggle.value != desired:
            toggle.value = desired

        page.update()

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

    page.add(
        ft.Column(
            controls=[
                ft.Text("Worker Client", size=28, weight=ft.FontWeight.BOLD),
                ft.Text(f"Worker email (env): {worker_email}", size=14),
                ft.Text(f"Backend URL: {backend_url}", size=14),
                ft.Divider(),
                toggle,
                connection_state,
                worker_identity,
                current_job,
                phase,
                heartbeat,
                last_metric,
                status_message,
                ft.Divider(),
                hardware_text,
            ]
        )
    )

    if auto_start:
        start_participation()

    page.run_task(auto_refresh)


if __name__ == "__main__":
    ft.app(target=main)
