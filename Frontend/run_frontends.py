import subprocess
import sys
import time


def main():
    procs = [
        subprocess.Popen([sys.executable, "-m", "Frontend.researcher_app"]),
        subprocess.Popen([sys.executable, "-m", "Frontend.client_app"]),
    ]

    try:
        while True:
            alive = [p.poll() is None for p in procs]
            if not any(alive):
                break
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()


if __name__ == "__main__":
    main()
