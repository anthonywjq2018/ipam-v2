# -*- coding: utf-8 -*-
"""启动脚本：python run.py（默认监听 0.0.0.0:8765，可用环境变量 IPAM_PORT 覆盖）"""
import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host=os.environ.get("IPAM_HOST", "0.0.0.0"),
        port=int(os.environ.get("IPAM_PORT", "8765")),
        workers=1,
        log_level="info",
    )
