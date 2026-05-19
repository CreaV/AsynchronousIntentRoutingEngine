import os

import uvicorn

from air_engine.cloud.app import app

if __name__ == "__main__":
    uvicorn.run(
        "air_engine.cloud.app:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level=os.getenv("UVICORN_LOG_LEVEL", "info").lower(),
    )
