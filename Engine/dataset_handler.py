import os
import zipfile
import gdown
from dotenv import load_dotenv
from urllib.parse import urlparse

load_dotenv()


def _is_google_drive_url(url):
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    return parsed.scheme in ("http", "https") and (
        host == "drive.google.com" or host == "docs.google.com"
    )

def download_dataset(job_id, url=None):

    if url is None:
        url = os.getenv("DATASET_URL")

    if not url:
        raise ValueError("Dataset URL missing.")

    if not _is_google_drive_url(url):
        raise ValueError("Only Google Drive dataset URLs are allowed.")

    folder = f"workspace/job_{job_id}"
    os.makedirs(folder, exist_ok=True)

    file_path = f"{folder}/dataset"

    print("[DATASET] Downloading dataset...")

    # fuzzy=True allows normal Drive links
    downloaded_file = gdown.download(
        url,
        file_path,
        quiet=False,
        fuzzy=True
    )
    if not downloaded_file or not os.path.exists(downloaded_file):
        raise RuntimeError("Dataset download failed.")

    # Detect if zip file
    if zipfile.is_zipfile(downloaded_file):

        print("[DATASET] ZIP detected. Extracting...")

        with zipfile.ZipFile(downloaded_file, 'r') as z:
            z.extractall(folder)

        print("[DATASET] Extraction complete.")

    else:
        print("[DATASET] Not a ZIP file. Using directly.")

    return folder
