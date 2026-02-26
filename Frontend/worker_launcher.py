import os
from pathlib import Path

import flet as ft
from supabase import create_client
from dotenv import load_dotenv

from Frontend import unified_app
from Frontend.session_store import (
    clear_worker_session,
    load_worker_session,
    save_worker_session,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(REPO_ROOT / ".env")


def _validate_worker_login(email: str, password: str) -> None:
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_anon_key = os.getenv("SUPABASE_ANON_KEY")

    if not supabase_url or not supabase_anon_key:
        raise ValueError(
            "SUPABASE_URL and SUPABASE_ANON_KEY are required in environment"
        )

    client = create_client(supabase_url, supabase_anon_key)
    auth = client.auth.sign_in_with_password({"email": email, "password": password})
    if not auth or not auth.session:
        raise RuntimeError("Worker login failed")


def main(page: ft.Page):
    page.title = "JanusForge Worker Launcher"
    page.window_width = 720
    page.window_height = 560
    page.scroll = ft.ScrollMode.AUTO

    saved = load_worker_session()

    backend_default = (
        saved.get("backend_url")
        or os.getenv("BACKEND_URL")
        or "https://janusforge.zapdos.me"
    ).strip()
    email_default = (saved.get("email") or "").strip()
    password_default = saved.get("password") or ""

    backend_field = ft.TextField(label="Backend URL", value=backend_default, width=650)
    email_field = ft.TextField(label="Worker Email", value=email_default, width=650)
    password_field = ft.TextField(
        label="Worker Password",
        value=password_default,
        password=True,
        can_reveal_password=True,
        width=650,
    )
    status_text = ft.Text("", size=13)

    def clear_saved(_):
        clear_worker_session()
        status_text.value = "Saved worker credentials cleared"
        page.update()

    def launch(_):
        email = email_field.value.strip()
        password = password_field.value
        backend_url = backend_field.value.strip().rstrip("/")

        if not email or not password or not backend_url:
            status_text.value = "Email, password, and backend URL are required"
            page.update()
            return

        status_text.value = "Validating worker login..."
        page.update()

        try:
            _validate_worker_login(email, password)
            save_worker_session(email=email, password=password, backend_url=backend_url)
            os.environ["WORKER_EMAIL"] = email
            os.environ["WORKER_PASSWORD"] = password
            os.environ["BACKEND_URL"] = backend_url
        except Exception as exc:
            status_text.value = f"Login failed: {exc}"
            page.update()
            return

        page.clean()
        unified_app.main(page, default_tab="worker", auto_start_worker=True)

    page.add(
        ft.Column(
            controls=[
                ft.Text("Worker Launcher", size=28, weight=ft.FontWeight.BOLD),
                ft.Text(
                    "Sign in once, save worker credentials locally, then auto-launch worker runtime + client UI.",
                    size=14,
                ),
                ft.Divider(),
                backend_field,
                email_field,
                password_field,
                ft.Row(
                    controls=[
                        ft.ElevatedButton("Start Worker", on_click=launch),
                        ft.TextButton("Clear Saved Credentials", on_click=clear_saved),
                    ]
                ),
                status_text,
            ]
        )
    )


if __name__ == "__main__":
    ft.app(target=main)
