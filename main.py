from fastapi import FastAPI, HTTPException, Depends
from contextlib import asynccontextmanager
from sqlalchemy import text
from sqlalchemy.orm import Session
from ai_task_manager.production import validate_settings, production, qwen_enabled, enabled
from ai_task_manager.database import get_db
from ai_task_manager.queue_config import redis_connection
from ai_task_manager.circuit_breaker import CircuitOpenError
from fastapi.responses import JSONResponse

@asynccontextmanager
async def lifespan(app):
    validate_settings()
    yield
from ai_task_manager.routers import tasks, users, ai, qa
# 创建一个对象，叫app, 创建 FastAPI 应用
app = FastAPI(lifespan=lifespan, docs_url=None if production() else "/docs", redoc_url=None if production() else "/redoc", openapi_url=None if production() else "/openapi.json")


@app.exception_handler(CircuitOpenError)
async def circuit_unavailable(request, error: CircuitOpenError):
    return JSONResponse(
        status_code=503,
        content={"detail": str(error), "code": error.code, "service": error.service},
        headers={"Retry-After": str(error.retry_after)},
    )

@app.get("/health/live", include_in_schema=False)
def live():
    return {"status": "alive"}

@app.get("/health/ready", include_in_schema=False)
def ready(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        redis_connection.ping()
    except Exception:
        raise HTTPException(503, "Dependencies are not ready") from None
    return {"status": "ready"}

@app.get("/capabilities")
def capabilities():
    return {"qwen_configured": qwen_enabled(), "ai_enabled": enabled("AI_ENABLED", True), "ai_requires_approval": production()}


# 安装 routers
# 把 tasks.py 里面那个 router 收集的所有 route，安装到这个 FastAPI app 上

app.include_router(tasks.router)
app.include_router(users.router)
app.include_router(ai.router)
app.include_router(qa.router)

# get
@app.get("/")  # 根路径
def root():
    return {"message": "Hello, World!! inteplan API",
            "status":"running",
            "version": "v4"
            }

@app.get("/about")
def about():
    return {
        "project":"inteplan",
        "version":1
    }
