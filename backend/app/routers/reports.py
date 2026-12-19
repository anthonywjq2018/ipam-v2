# -*- coding: utf-8 -*-
"""巡检报告自动化。

报告 = 周期内(默认最近 7 天)的运维快照:
  概览(设备/登记率/事件计数) + 新增/下线设备 + 离线超期 + IP 冲突 +
  改 IP 记录 + 各网段健康(占用率/登记率) + 采集状况。

生成方式:手动(POST /generate)或自动(独立线程按 interval_days 周期执行,
config.json report 节)。报告存 inspect_reports 表,可网页查看或导出
独立 HTML(浏览器打开可直接打印成 PDF)。
"""
import json
import threading
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import db as dbmod
from ..db import get_db
from ..deps import require_admin, require_db, require_operator, require_user
from ..errors import ApiError
from ..models import (ArpEntry, ArpEvent, CollectLog, InspectReport,
                      IpRecord, MacIpChange, PortEvent, Subnet, Switch)
from ..oui import vendor_of
from ..settings import load_config, save_config

router = APIRouter(prefix="/api/reports", tags=["reports"])


def _fmt(t):
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else None


def _parse(s):
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _conflict_items(db: Session) -> list:
    macs_by_ip = {}
    for ip, mac, sw in (db.query(ArpEntry.ip, ArpEntry.mac, Switch.name)
                        .join(Switch, ArpEntry.switch_id == Switch.id)
                        .filter(ArpEntry.online.is_(True)).all()):
        if mac:
            macs_by_ip.setdefault(ip, {}).setdefault(mac, set()).add(sw)
    return [{"ip": ip,
             "macs": [{"mac": m, "vendor": vendor_of(m), "switches": sorted(s)}
                      for m, s in sorted(macmap.items())]}
            for ip, macmap in sorted(macs_by_ip.items()) if len(macmap) > 1]


def build_report_content(db: Session, start: datetime, end: datetime,
                         overdue_days: int = 30) -> dict:
    """汇总周期 [start, end) 内的巡检数据(全部现查现算,不依赖历史报告)。"""
    from .governance import _build_rows

    rows, _ = _build_rows(db, end)
    devices = len(rows)
    registered = sum(1 for r in rows if r["registered"])
    online = sum(1 for r in rows if r["online"])
    new_devices = [r for r in rows
                   if _parse(r["first_seen"]) and start <= _parse(r["first_seen"]) < end]
    gone_devices = [r for r in rows if not r["online"]
                    and _parse(r["last_seen"]) and start <= _parse(r["last_seen"]) < end]
    overdue = [r for r in rows if not r["online"]
               and (r["offline_days"] or 0) >= overdue_days]

    evs = db.query(ArpEvent).filter(ArpEvent.occurred_at >= start,
                                    ArpEvent.occurred_at < end).all()
    online_events = sum(1 for e in evs if e.event == "online")
    offline_events = sum(1 for e in evs if e.event == "offline")

    mc = (db.query(MacIpChange)
          .filter(MacIpChange.occurred_at >= start, MacIpChange.occurred_at < end)
          .order_by(MacIpChange.occurred_at.desc()).limit(50).all())
    mc_pending = db.query(MacIpChange).filter(MacIpChange.confirmed.is_(False)).count()
    pev_cnt = db.query(PortEvent).filter(PortEvent.occurred_at >= start,
                                         PortEvent.occurred_at < end).count()

    conflicts = _conflict_items(db)

    logs = (db.query(CollectLog).filter(CollectLog.created_at >= start,
                                        CollectLog.created_at < end).all())
    by_sw = {}
    for lg in logs:
        d = by_sw.setdefault(lg.switch_id, {"ok": 0, "fail": 0, "last": None})
        d["ok" if lg.ok else "fail"] += 1
        d["last"] = lg.created_at if d["last"] is None else max(d["last"], lg.created_at)
    sw_names = {s.id: s.name for s in db.query(Switch).all()}
    collects = [{"switch": sw_names.get(sid, "#%s" % sid), **d, "last": _fmt(d["last"])}
                for sid, d in sorted(by_sw.items())]

    # 网段健康:占用率(ARP 历史 + 登记) + 登记率(登记设备 / ARP 设备)
    import ipaddress
    subnet_rows = []
    for sn in db.query(Subnet).order_by(Subnet.id).all():
        try:
            net = ipaddress.ip_network(sn.cidr)
        except ValueError:
            continue
        def _in(ip):
            try:
                return ipaddress.IPv4Address(ip) in net
            except ValueError:
                return False
        dev = [r for r in rows if r["subnet"] and r["subnet"]["id"] == sn.id]
        rec_ips = {ip for (ip,) in db.query(IpRecord.ip)
                   .filter(IpRecord.status != "free",
                           IpRecord.subnet_id == sn.id).all()}
        used_ips = {r["ip"] for r in dev} | rec_ips
        usable = (2 ** (24 - net.prefixlen)) * 254
        subnet_rows.append({
            "name": sn.name, "cidr": sn.cidr,
            "used": len(used_ips), "usable": usable,
            "occupancy": round(len(used_ips) * 100 / usable, 1) if usable else 0,
            "devices": len(dev),
            "registered": sum(1 for r in dev if r["registered"]),
            "rate": round(sum(1 for r in dev if r["registered"]) * 100 / len(dev), 1)
            if dev else 0,
        })

    def _brief(r):
        return {"ip": r["ip"], "mac": r["mac"], "vendor": r["vendor"],
                "online": r["online"],
                "switches": r["switches"][:2],
                "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                "offline_days": r["offline_days"],
                "registered": r["registered"],
                "hostname": (r["record"] or {}).get("hostname")}

    return {
        "period": {"start": _fmt(start), "end": _fmt(end), "days":
                   round((end - start).total_seconds() / 86400, 1)},
        "summary": {
            "devices": devices, "online": online, "offline": devices - online,
            "registered": registered,
            "rate": round(registered * 100 / devices, 1) if devices else 0,
            "new_devices": len(new_devices), "gone_devices": len(gone_devices),
            "overdue": len(overdue), "overdue_days": overdue_days,
            "conflicts": len(conflicts),
            "mac_changes": len(mc), "mac_pending": mc_pending,
            "port_events": pev_cnt,
            "online_events": online_events, "offline_events": offline_events,
            "collect_ok": sum(d["ok"] for d in by_sw.values()),
            "collect_fail": sum(d["fail"] for d in by_sw.values()),
        },
        "new_devices": [_brief(r) for r in
                        sorted(new_devices, key=lambda r: r["ip"])[:50]],
        "gone_devices": [_brief(r) for r in
                         sorted(gone_devices, key=lambda r: r["ip"])[:50]],
        "overdue": [_brief(r) for r in
                    sorted(overdue, key=lambda r: -(r["offline_days"] or 0))[:50]],
        "conflicts": conflicts[:20],
        "mac_changes": [{"mac": m.mac, "old_ip": m.old_ip, "new_ip": m.new_ip,
                         "vendor": vendor_of(m.mac), "switch_name": m.switch_name,
                         "occurred_at": _fmt(m.occurred_at),
                         "confirmed": bool(m.confirmed)} for m in mc],
        "subnets": subnet_rows,
        "collects": collects,
    }


def generate_report(db: Session, days: int, source: str) -> InspectReport:
    end = datetime.now()
    start = end - timedelta(days=max(1, min(days, 90)))
    content = build_report_content(db, start, end)
    title = "巡检报告 {} ~ {}".format(start.strftime("%m-%d"), end.strftime("%m-%d"))
    rep = InspectReport(title=title, source=source, period_start=start,
                        period_end=end,
                        content=json.dumps(content, ensure_ascii=False))
    db.add(rep)
    db.commit()
    db.refresh(rep)
    return rep


# ---------------------------------------------------------------- 接口
@router.post("/generate")
def generate(days: int = 7, db: Session = Depends(get_db),
             _=Depends(require_db), me=Depends(require_operator)):
    rep = generate_report(db, days, "manual")
    return {"ok": True, "id": rep.id, "title": rep.title,
            "summary": json.loads(rep.content)["summary"]}


@router.get("")
def list_reports(page: int = 1, size: int = 20, db: Session = Depends(get_db),
                 _=Depends(require_db), me=Depends(require_user)):
    page = max(1, page)
    size = max(1, min(size, 100))
    q = db.query(InspectReport).order_by(InspectReport.id.desc())
    total = q.count()
    items = q.offset((page - 1) * size).limit(size).all()
    return {"total": total, "page": page, "pages": (total + size - 1) // size,
            "items": [{"id": r.id, "title": r.title, "source": r.source,
                       "period_start": _fmt(r.period_start),
                       "period_end": _fmt(r.period_end),
                       "created_at": _fmt(r.created_at)} for r in items]}


@router.get("/config")
def get_report_config(_=Depends(require_db), me=Depends(require_user)):
    cfg = load_config().get("report") or {}
    last = cfg.get("last_run")
    return {"enabled": bool(cfg.get("enabled")),
            "interval_days": cfg.get("interval_days") or 7,
            "keep": cfg.get("keep") or 12,
            "last_run": (_fmt(datetime.fromtimestamp(last)) if last else None)}


class ReportConfigBody(BaseModel):
    enabled: bool = False
    interval_days: int = Field(default=7, ge=1, le=30)
    keep: int = Field(default=12, ge=1, le=52)


@router.post("/config")
def set_report_config(body: ReportConfigBody, _=Depends(require_db),
                      me=Depends(require_admin)):
    cfg = load_config()
    cfg["report"] = {**(cfg.get("report") or {}),
                     "enabled": body.enabled,
                     "interval_days": body.interval_days,
                     "keep": body.keep}
    if not body.enabled:
        cfg["report"]["last_run"] = 0
    save_config(cfg)
    return {"ok": True, "report": cfg["report"]}


@router.get("/{rid}")
def get_report(rid: int, db: Session = Depends(get_db), _=Depends(require_db),
               me=Depends(require_user)):
    rep = db.get(InspectReport, rid)
    if rep is None:
        raise ApiError(404, "NOT_FOUND", "报告不存在")
    return {"id": rep.id, "title": rep.title, "source": rep.source,
            "period_start": _fmt(rep.period_start), "period_end": _fmt(rep.period_end),
            "created_at": _fmt(rep.created_at),
            "content": json.loads(rep.content)}


@router.delete("/{rid}")
def delete_report(rid: int, db: Session = Depends(get_db), _=Depends(require_db),
                  me=Depends(require_operator)):
    rep = db.get(InspectReport, rid)
    if rep is None:
        raise ApiError(404, "NOT_FOUND", "报告不存在")
    db.delete(rep)
    db.commit()
    return {"ok": True}


@router.get("/{rid}/export")
def export_report_html(rid: int, db: Session = Depends(get_db),
                       _=Depends(require_db), me=Depends(require_user)):
    """导出独立 HTML(内联样式,浏览器打开可打印为 PDF)。"""
    rep = db.get(InspectReport, rid)
    if rep is None:
        raise ApiError(404, "NOT_FOUND", "报告不存在")
    data = json.loads(rep.content)
    html = _render_standalone_html(rep, data)
    from urllib.parse import quote
    from fastapi.responses import Response
    return Response(content=html, media_type="text/html; charset=utf-8",
                    headers={"Content-Disposition":
                             "attachment; filename*=UTF-8''{}".format(
                                 quote("inspect-{}.html".format(rep.id)))})


def _render_standalone_html(rep, d) -> str:
    import html as _html

    def e(v):
        """HTML 转义:报告含用户可控字段(主机名/备注等),防注入。"""
        return _html.escape("" if v is None else str(v))

    s = d["summary"]
    rows = lambda items, cols: "".join(
        "<tr>" + "".join("<td>{}</td>".format(e(v)) for v in
                         (cols(x) if callable(cols) else [x.get(c, "") for c in cols]))
        + "</tr>" for x in items) or '<tr><td colspan="9" style="color:#999;text-align:center;padding:14px">无</td></tr>'
    subnet_html = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}({}%)</td><td>{}</td><td>{}</td></tr>".format(
            e(x["name"]), e(x["cidr"]), x["used"], x["occupancy"],
            x["devices"], x["registered"])
        for x in d["subnets"])
    conflict_html = "".join(
        "<tr><td>{}</td><td>{}</td></tr>".format(
            e(x["ip"]), e(";".join("{}({})".format(m["vendor"], m["mac"])
                                   for m in x["macs"])))
        for x in d["conflicts"])
    css = ("body{font-family:'Microsoft YaHei',sans-serif;margin:32px;color:#1e293b}"
           "h1{font-size:22px;border-bottom:2px solid #22d3ee;padding-bottom:8px}"
           "h2{font-size:16px;margin:22px 0 8px;color:#0e7490}"
           "table{border-collapse:collapse;width:100%;font-size:12.5px;margin-bottom:8px}"
           "td,th{border:1px solid #cbd5e1;padding:5px 9px;text-align:left}"
           "th{background:#f1f5f9}.cards{display:flex;gap:10px;flex-wrap:wrap}"
           ".c{border:1px solid #cbd5e1;border-radius:8px;padding:8px 14px;min-width:120px}"
           ".c b{display:block;font-size:20px}.muted{color:#64748b;font-size:12px}")
    cards = "".join('<div class="c"><b>{}</b>{}<span class="muted">{}</span></div>'.format(
        e(v), k, sub) for k, v, sub in [
        (s["devices"], "设备总数", "在线 {} · 离线 {}".format(s["online"], s["offline"])),
        (str(s["rate"]) + "%", "登记率", "已登记 {} 台".format(s["registered"])),
        (s["new_devices"], "本期新增", "下线 {}".format(s["gone_devices"])),
        (s["conflicts"], "IP 冲突", "当前在线冲突"),
        (s["mac_changes"], "改 IP 记录", "待确认 {}".format(s["mac_pending"])),
        (s["port_events"], "端口变化", "上下线 {}/{} 次".format(
            s["online_events"], s["offline_events"])),
    ])
    dev_row = lambda x: [x["ip"], "在线" if x["online"] else "离线",
                         x["vendor"] or "", x["hostname"] or "",
                         (x["last_seen"] or "")[:16],
                         ("离线{}天".format(round(x["offline_days"]))
                          if x["offline_days"] is not None else "")]
    return """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>{title}</title><style>{css}</style></head><body>
<h1>Nebula IPAM · {title}</h1>
<p class="muted">统计周期:{ps} ~ {pe}(共 {days} 天) · 生成时间:{created} · 来源:{src}</p>
<h2>概览</h2><div class="cards">{cards}</div>
<h2>本期新增设备({n1})</h2><table><tr><th>IP</th><th>在线</th><th>厂商</th><th>主机名</th><th>最近在线</th><th>状态</th></tr>{new_rows}</table>
<h2>本期下线设备({n2})</h2><table><tr><th>IP</th><th>在线</th><th>厂商</th><th>主机名</th><th>最近在线</th><th>状态</th></tr>{gone_rows}</table>
<h2>离线超期 ≥{od} 天({n3})</h2><table><tr><th>IP</th><th>在线</th><th>厂商</th><th>主机名</th><th>最近在线</th><th>状态</th></tr>{od_rows}</table>
<h2>IP 冲突({nc})</h2><table><tr><th>IP</th><th>占用设备(MAC·厂商)</th></tr>{conflict_rows}</table>
<h2>各网段健康</h2><table><tr><th>子网</th><th>网段</th><th>占用</th><th>ARP 设备</th><th>已登记</th><th>登记率</th></tr>{subnet_rows}</table>
<h2>采集状况(成功 {ok} / 失败 {fail})</h2><table><tr><th>交换机</th><th>成功</th><th>失败</th><th>最近采集</th></tr>{collect_rows}</table>
</body></html>""".format(
        title=rep.title, css=css, ps=d["period"]["start"], pe=d["period"]["end"],
        days=d["period"]["days"], created=_fmt(rep.created_at),
        src="自动" if rep.source == "auto" else "手动", cards=cards,
        n1=len(d["new_devices"]), n2=len(d["gone_devices"]),
        n3=len(d["overdue"]), nc=len(d["conflicts"]), od=s["overdue_days"],
        new_rows=rows(d["new_devices"], dev_row),
        gone_rows=rows(d["gone_devices"], dev_row),
        od_rows=rows(d["overdue"], dev_row),
        conflict_rows=conflict_html or '<tr><td colspan="2" style="color:#999;text-align:center;padding:14px">无冲突</td></tr>',
        subnet_rows=subnet_html or '<tr><td colspan="6" style="color:#999;text-align:center;padding:14px">无子网</td></tr>',
        collect_rows="".join(
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                e(c["switch"]), c["ok"], c["fail"], c["last"]) for c in d["collects"])
        or '<tr><td colspan="4" style="color:#999;text-align:center;padding:14px">本期无采集</td></tr>',
        ok=s["collect_ok"], fail=s["collect_fail"])


# ---------------------------------------------------------------- 自动线程
_stop = threading.Event()
_thread = None


def start() -> None:
    global _thread
    stop()
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="ipam-report")
    _thread.start()


def stop() -> None:
    _stop.set()


def _loop() -> None:
    while not _stop.wait(60):
        try:
            cfg = (load_config().get("report") or {})
            if not cfg.get("enabled"):
                continue
            interval = max(1, int(cfg.get("interval_days") or 7)) * 86400
            last = float(cfg.get("last_run") or 0)
            now = time.time()
            if last and now - last < interval:
                continue
            from .db import get_session_factory
            factory = get_session_factory()
            if factory is None:
                continue
            with factory() as db:
                generate_report(db, int(cfg.get("interval_days") or 7), "auto")
                _prune(int(cfg.get("keep") or 12), db)
            cfg2 = load_config()
            cfg2.setdefault("report", {})
            cfg2["report"]["last_run"] = time.time()
            save_config(cfg2)
        except Exception:
            pass


def _prune(keep: int, db: Session) -> None:
    autos = (db.query(InspectReport)
             .filter(InspectReport.source == "auto")
             .order_by(InspectReport.id.desc()).all())
    for r in autos[max(1, min(keep, 52)):]:
        db.delete(r)
    db.commit()
