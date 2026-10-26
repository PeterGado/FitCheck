from fastapi import FastAPI

app = FastAPI(title="FitCheck", version="0.1.0")


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok"}