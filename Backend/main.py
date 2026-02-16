from fastapi import FastAPI

app = FastAPI(
    title="JanusForge Backend",
    version="1.0"
)

@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "janusforge-backend"
    }
