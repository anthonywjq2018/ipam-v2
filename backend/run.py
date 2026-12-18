# -*- coding: utf-8 -*-
"""启动脚本：python run.py（默认监听 0.0.0.0:8765，可用环境变量 IPAM_PORT 覆盖）"""
import copy
import os
from pathlib import Path

import uvicorn

LOG_DIR = Path(__file__).resolve().parent / "logs"


def _log_config() -> dict:
    """uvicorn 日志配置：在控制台输出之外，同时写入 backend/logs/ipam.log。

    start.bat 把服务放在隐藏窗口里运行，控制台输出没人看得到；不落盘的话，
    页面提示"服务器内部错误"时就无从排查。文件按 5MB × 3 份滚动。
    """
    cfg = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        cfg["formatters"]["plain"] = {
            "format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}
        cfg["handlers"]["file"] = {
            "class": "logging.handlers.RotatingFileHandler",
            "formatter": "plain",
            "filename": str(LOG_DIR / "ipam.log"),
            "maxBytes": 5 * 1024 * 1024, "backupCount": 3,
            "encoding": "utf-8",
        }
    except Exception:
        return cfg  # 日志目录不可写：退回只输出到控制台，不影响启动
    for name in ("uvicorn", "uvicorn.access"):
        cfg["loggers"][name]["handlers"].append("file")
    # 应用代码自身的日志（如未捕获异常的堆栈）挂在根 logger 上
    cfg["root"] = {"handlers": ["default", "file"], "level": "INFO"}
    if os.environ.get("IPAM_NO_CONSOLE"):
        # 在线升级后由执行器拉起时带这个变量：控制台输出没人看（只用来接住启动阶段的
        # 报错），访问日志都写文件，免得把那边的小文件撑大
        for name in ("uvicorn", "uvicorn.access"):
            cfg["loggers"][name]["handlers"] = ["file"]
        cfg["root"]["handlers"] = ["file"]
    return cfg


if __name__ == "__main__":
    host = os.environ.get("IPAM_HOST", "0.0.0.0")
    port = int(os.environ.get("IPAM_PORT", "8765"))
    # 把实际监听地址记下来：在线升级后，执行器要按同样的地址把服务重新拉起来
    os.environ["IPAM_BIND_HOST"] = host
    os.environ["IPAM_BIND_PORT"] = str(port)
    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        workers=1,
        log_level="info",
        log_config=_log_config(),
    )
