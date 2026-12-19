# -*- coding: utf-8 -*-
"""主机监控(tcping):手动导入主机列表(IP/端口/名称),TCP 连接探测在线状态。

与交换机 ARP 采集互补——服务器 / 打印机 / camera 等不经采集交换机的设备,
只要 IP:端口 可达即判定在线。支持 CSV 批量导入(重复 IP+端口 更新名称)、
单条增删改、立即检测、定时检测(独立后台线程,config.json hosts_check 节)。
"""
import csv
import io
import ipaddress
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from fastapi import APIRouter, Depends, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db, get_session_factory
from ..deps import require_admin, require_db, require_operator, require_user
from ..errors import ApiError
from ..models import MonHost
from ..settings import load_config, save_config

router = APIRouter(prefix="/api/hosts", tags=["hosts"])

_TCP_TIMEOUT = 3.0
_MAX_WORKERS = 50


def _fmt(t):
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else None


def _tcping(ip: str, port: int, timeout: float = _TCP_TIMEOUT) -> bool:
    """TCP 连接探测:成功建立连接即在线。"""
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except Exception:
        return False


def check_mon_hosts(db: Session, ids=None) -> dict:
    """并发探测主机在线状态并落库。ids=None 时探测全部启用主机。"""
    q = db.query(MonHost).filter(MonHost.enabled.is_(True))
    if ids:
        q = q.filter(MonHost.id.in_(ids))
    hosts = q.all()
    now = datetime.now()
    if not hosts:
        return {"checked": 0, "online": 0}

    def _probe(h):
        return h.id, _tcping(h.ip, h.port)

    with ThreadPoolExecutor(max_workers=min(_MAX_WORKERS, max(1, len(hosts)))) as ex:
        results = dict(ex.map(_probe, hosts))
    online = 0
    for h in hosts:
        h.online = bool(results.get(h.id))
        h.last_check_at = now
        if h.online:
            h.last_seen_at = now
            online += 1
    db.commit()
    return {"checked": len(hosts), "online": online}


# ---------------------------------------------------------------- 接口
@router.get("")
def list_hosts(page: int = 1, size: int = 20, keyword: str = "",
               status: str = "all", db: Session = Depends(get_db),
               _=Depends(require_db), me=Depends(require_user)):
    page = max(1, page)
    size = max(1, min(size, 200))
    q = db.query(MonHost)
    kw = keyword.strip().lower()
    if kw:
        q = q.filter(MonHost.ip.like("%{}%".format(kw))
                     | MonHost.name.like("%{}%".format(kw)))
    if status == "up":
        q = q.filter(MonHost.online.is_(True))
    elif status == "down":
        q = q.filter(MonHost.online.is_(False))
    total = q.count()
    items = (q.order_by(MonHost.online.desc(), MonHost.ip)
             .offset((page - 1) * size).limit(size).all())
    return {"total": total, "page": page, "pages": (total + size - 1) // size,
            "summary": {
                "total": db.query(MonHost).count(),
                "online": db.query(MonHost).filter(MonHost.online.is_(True)).count(),
                "offline": db.query(MonHost).filter(MonHost.online.is_(False)).count(),
            },
            "items": [{
                "id": h.id, "ip": h.ip, "port": h.port, "name": h.name,
                "enabled": bool(h.enabled), "online": bool(h.online),
                "last_check_at": _fmt(h.last_check_at),
                "last_seen_at": _fmt(h.last_seen_at),
                "offline_hours": (round((datetime.now() - h.last_seen_at)
                                        .total_seconds() / 3600, 1)
                                  if (not h.online and h.last_seen_at) else None),
            } for h in items]}


@router.get("/template")
def host_template(_=Depends(require_db), me=Depends(require_user)):
    """导入模板下载。"""
    csv_data = "IP,端口,名称\n192.168.1.10,8080,业务服务器A\n192.168.1.11,9100,打印机-305\n"
    from urllib.parse import quote
    return Response(content="\ufeff" + csv_data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             "attachment; filename*=UTF-8''{}".format(
                                 quote("hosts-template.csv"))})


@router.post("/import")
async def import_hosts(file: UploadFile, db: Session = Depends(get_db),
                       _=Depends(require_db), me=Depends(require_operator)):
    """CSV 批量导入:列顺序 IP,端口,名称(首行表头可省略;名称可空)。
    相同 IP+端口视为更新(刷新名称);IP 合法且端口 1-65535 才收。"""
    raw = await file.read()
    if not raw:
        raise ApiError(400, "EMPTY_CSV", "CSV 文件为空")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("gbk", "replace")
        except Exception:
            raise ApiError(400, "BAD_CSV", "CSV 编码无法识别(请用 UTF-8)")
    rows = list(csv.reader(io.StringIO(text)))
    added, updated, failed = 0, 0, []
    # autoflush=False:查询看不到未落库的新增,用字典做本轮查重
    known = {(h.ip, h.port): h for h in db.query(MonHost).all()}
    for i, row in enumerate(rows, 1):
        cells = [c.strip() for c in row]
        if not any(cells):
            continue
        if i == 1 and "ip" in cells[0].lower():
            continue  # 表头
        if len(cells) < 2:
            failed.append({"line": i, "reason": "列数不足(需 IP,端口,名称)"})
            continue
        ip_s, port_s = cells[0], cells[1]
        name = cells[2] if len(cells) > 2 else ""
        try:
            ipaddress.IPv4Address(ip_s)
        except ValueError:
            failed.append({"line": i, "ip": ip_s, "reason": "IP 格式不正确"})
            continue
        try:
            port = int(port_s)
            if not (1 <= port <= 65535):
                raise ValueError
        except ValueError:
            failed.append({"line": i, "ip": ip_s, "reason": "端口需为 1-65535"})
            continue
        exist = known.get((ip_s, port))
        if exist is not None:
            exist.name = name
            exist.updated_at = datetime.now()
            updated += 1
        else:
            h = MonHost(ip=ip_s, port=port, name=name)
            db.add(h)
            known[(ip_s, port)] = h
            added += 1
    db.commit()
    return {"ok": added + updated, "added": added, "updated": updated,
            "failed": failed}


@router.post("/check")
def check_now(ids: str = "", db: Session = Depends(get_db),
              _=Depends(require_db), me=Depends(require_operator)):
    """立即检测:全部启用主机,或 ids=1,2,3 指定。"""
    id_list = [int(x) for x in ids.split(",") if x.strip().isdigit()] if ids else None
    r = check_mon_hosts(db, id_list)
    return {"ok": True, **r}


class HostBody(BaseModel):
    ip: str
    port: int = Field(ge=1, le=65535)
    name: str = ""
    enabled: bool = True


@router.post("")
def add_host(body: HostBody, db: Session = Depends(get_db),
             _=Depends(require_db), me=Depends(require_operator)):
    try:
        ipaddress.IPv4Address(body.ip.strip())
    except ValueError:
        raise ApiError(400, "BAD_IP", "IP 地址格式不正确")
    ip = body.ip.strip()
    if (db.query(MonHost).filter(MonHost.ip == ip, MonHost.port == body.port)
            .first()):
        raise ApiError(400, "DUP_HOST", "该 IP+端口 已存在")
    db.add(MonHost(ip=ip, port=body.port, name=body.name.strip(),
                   enabled=body.enabled))
    db.commit()
    return {"ok": True}


@router.put("/{hid}")
def update_host(hid: int, body: HostBody, db: Session = Depends(get_db),
                _=Depends(require_db), me=Depends(require_operator)):
    h = db.get(MonHost, hid)
    if h is None:
        raise ApiError(404, "NOT_FOUND", "主机不存在")
    dup = (db.query(MonHost)
           .filter(MonHost.ip == body.ip.strip(), MonHost.port == body.port,
                   MonHost.id != hid).first())
    if dup:
        raise ApiError(400, "DUP_HOST", "该 IP+端口 已存在")
    h.ip, h.port = body.ip.strip(), body.port
    h.name = body.name.strip()
    h.enabled = body.enabled
    h.updated_at = datetime.now()
    db.commit()
    return {"ok": True}


@router.delete("/{hid}")
def delete_host(hid: int, db: Session = Depends(get_db), _=Depends(require_db),
                me=Depends(require_operator)):
    h = db.get(MonHost, hid)
    if h is None:
        raise ApiError(404, "NOT_FOUND", "主机不存在")
    db.delete(h)
    db.commit()
    return {"ok": True}


@router.post("/clear")
def clear_hosts(db: Session = Depends(get_db), _=Depends(require_db),
                me=Depends(require_operator)):
    n = db.query(MonHost).delete()
    db.commit()
    return {"ok": True, "removed": n}


@router.get("/config")
def get_host_config(_=Depends(require_db), me=Depends(require_user)):
    cfg = load_config().get("hosts_check") or {}
    last = cfg.get("last_run")
    return {"enabled": bool(cfg.get("enabled")),
            "interval_min": cfg.get("interval_min") or 5,
            "last_run": (_fmt(datetime.fromtimestamp(last)) if last else None)}


class HostCheckConfigBody(BaseModel):
    enabled: bool = False
    interval_min: int = Field(default=5, ge=1, le=1440)


@router.post("/config")
def set_host_config(body: HostCheckConfigBody, _=Depends(require_db),
                    me=Depends(require_admin)):
    cfg = load_config()
    cfg["hosts_check"] = {**(cfg.get("hosts_check") or {}),
                          "enabled": body.enabled,
                          "interval_min": body.interval_min}
    if not body.enabled:
        cfg["hosts_check"]["last_run"] = 0
    save_config(cfg)
    return {"ok": True, "hosts_check": cfg["hosts_check"]}


# ---------------------------------------------------------------- 自动检测线程
_stop = threading.Event()
_thread = None


def start() -> None:
    global _thread
    stop()
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="ipam-hosts-check")
    _thread.start()


def stop() -> None:
    _stop.set()


def _loop() -> None:
    while not _stop.wait(60):
        try:
            cfg = (load_config().get("hosts_check") or {})
            if not cfg.get("enabled"):
                continue
            interval = max(1, int(cfg.get("interval_min") or 5)) * 60
            last = float(cfg.get("last_run") or 0)
            now = time.time()
            if last and now - last < interval:
                continue
            factory = get_session_factory()
            if factory is None:
                continue
            with factory() as db:
                check_mon_hosts(db)
            cfg2 = load_config()
            cfg2.setdefault("hosts_check", {})
            cfg2["hosts_check"]["last_run"] = time.time()
            save_config(cfg2)
        except Exception:
            pass  # 下一轮再试
