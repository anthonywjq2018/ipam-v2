# -*- coding: utf-8 -*-
"""开发环境演示启动（使用 8765 端口避开本机打印服务）。"""
import uvicorn

if __name__ == "__main__":
    uvicorn.run("app.main:app", host="127.0.0.1", port=8765, log_level="warning")
