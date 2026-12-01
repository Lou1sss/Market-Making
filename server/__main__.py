import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "server.app:app",
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8000")),
        ws_max_size=64 * 1024,
        ws_ping_interval=20,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )
