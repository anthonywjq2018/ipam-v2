# -*- coding: utf-8 -*-
"""生成《Nebula IPAM 系统操作手册》Word 文档(docs/操作手册.docx)。
内容与 docs/操作手册.md 保持一致,面向日常使用人员。"""
from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

PRIMARY = RGBColor(0x0E, 0x74, 0x90)   # 青蓝主色
BODY = RGBColor(0x1E, 0x29, 0x3B)
MUTED = RGBColor(0x64, 0x74, 0x8B)

doc = Document()

# ---------- 全局默认字体 ----------
style = doc.styles["Normal"]
style.font.name = "Calibri"
style.font.size = Pt(10.5)
style.font.color.rgb = BODY
style.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
style.paragraph_format.line_spacing = 1.3
style.paragraph_format.space_after = Pt(4)

sec = doc.sections[0]
sec.top_margin = Cm(2.2)
sec.bottom_margin = Cm(2.0)
sec.left_margin = Cm(2.4)
sec.right_margin = Cm(2.0)


def set_east(run, name="Microsoft YaHei"):
    rPr = run.font.element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    rFonts.set(qn("w:eastAsia"), name)


def h1(text):
    p = doc.add_heading(level=1)
    r = p.add_run(text)
    r.font.size = Pt(16)
    r.font.bold = True
    r.font.color.rgb = PRIMARY
    r.font.name = "Calibri"
    set_east(r)
    p.paragraph_format.space_before = Pt(16)
    p.paragraph_format.space_after = Pt(8)
    return p


def h2(text):
    p = doc.add_heading(level=2)
    r = p.add_run(text)
    r.font.size = Pt(13)
    r.font.bold = True
    r.font.color.rgb = RGBColor(0x0F, 0x52, 0x6E)
    r.font.name = "Calibri"
    set_east(r)
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(4)
    return p


def para(text, bold=False, indent=True, size=10.5, color=None):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    if indent:
        p.paragraph_format.first_line_indent = Pt(21)
    r = p.add_run(text)
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.color.rgb = color or BODY
    set_east(r)
    return p


def bullet(text):
    p = doc.add_paragraph(style="List Bullet")
    r = p.add_run(text)
    r.font.size = Pt(10.5)
    r.font.color.rgb = BODY
    set_east(r)
    p.paragraph_format.space_after = Pt(2)
    return p


def shade(cell, hex_color):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:fill"), hex_color)
    tcPr.append(shd)


def add_table(headers, rows, widths=None):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    hdr = t.rows[0].cells
    for i, htxt in enumerate(headers):
        hdr[i].text = ""
        p = hdr[i].paragraphs[0]
        r = p.add_run(htxt)
        r.font.bold = True
        r.font.size = Pt(10)
        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        set_east(r)
        shade(hdr[i], "0E7490")
    for row in rows:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = ""
            p = cells[i].paragraphs[0]
            r = p.add_run(str(v))
            r.font.size = Pt(9.5)
            r.font.color.rgb = BODY
            set_east(r)
    if widths:
        for i, w in enumerate(widths):
            for row in t.rows:
                row.cells[i].width = Cm(w)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return t


def footer_page_number():
    footer = doc.sections[0].footer
    p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run()
    r.font.size = Pt(9)
    r.font.color.rgb = MUTED
    fld1 = OxmlElement("w:fldChar"); fld1.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText"); instr.text = "PAGE"
    fld2 = OxmlElement("w:fldChar"); fld2.set(qn("w:fldCharType"), "end")
    r._r.append(fld1); r._r.append(instr); r._r.append(fld2)


# ============================== 封面 ==============================
for _ in range(6):
    doc.add_paragraph()
p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = p.add_run("Nebula IPAM")
r.font.size = Pt(30); r.font.bold = True; r.font.color.rgb = PRIMARY
set_east(r)
p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = p.add_run("IP 地址管理系统 · 操作手册")
r.font.size = Pt(20); r.font.bold = True; r.font.color.rgb = BODY
set_east(r)
p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = p.add_run("—— 交换机采集 · IP 资产管理 · 监控告警 · 巡检报告 ——")
r.font.size = Pt(11); r.font.color.rgb = MUTED
set_east(r)
doc.add_paragraph(); doc.add_paragraph()
for line in ("适用版本:v1.16.0", "访问地址:http://localhost:8765",
             "管理员账号:admin(首次登录强制修改密码)",
             "编制日期:%s" % date.today().strftime("%Y 年 %m 月")):
    p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(line)
    r.font.size = Pt(10.5); r.font.color.rgb = MUTED
    set_east(r)
doc.add_paragraph()
p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = p.add_run("内部资料 · 请妥善保管")
r.font.size = Pt(9); r.font.color.rgb = MUTED
set_east(r)
# 封面结束换页
doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

# ============================== 目录 ==============================
p = doc.add_paragraph()
r = p.add_run("目  录")
r.font.size = Pt(16); r.font.bold = True; r.font.color.rgb = PRIMARY
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
set_east(r)
p = doc.add_paragraph()
r = p.add_run("(在 Word 中全选目录区域后按 F9,或右键「更新域」可刷新页码)")
r.font.size = Pt(9); r.font.italic = True; r.font.color.rgb = MUTED
set_east(r)
# TOC 域
tp = doc.add_paragraph()
run = tp.add_run()
f1 = OxmlElement("w:fldChar"); f1.set(qn("w:fldCharType"), "begin")
it = OxmlElement("w:instrText"); it.set(qn("xml:space"), "preserve")
it.text = 'TOC \\o "1-2" \\h \\z \\u'
f2 = OxmlElement("w:fldChar"); f2.set(qn("w:fldCharType"), "separate")
t3 = OxmlElement("w:t"); t3.text = "目录生成后显示于此(右键→更新域)"
f3 = OxmlElement("w:fldChar"); f3.set(qn("w:fldCharType"), "end")
for el in (f1, it, f2, t3, f3):
    run._r.append(el)
doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

# ============================== 1 启动与停止 ==============================
h1("一、启动与停止")
add_table(["操作", "方法"], [
    ["启动", "双击项目根目录 start.bat,提示「服务已启动」后窗口自动关闭"],
    ["停止", "双击 stop.bat"],
    ["换端口", "命令行运行 start.bat 9000(默认 8765)"],
], widths=[3.5, 12.5])
para("注意:不要通过直接关闭后台服务窗口的方式停止服务,请使用 stop.bat。"
     "服务意外停止时,重新运行 start.bat 即可,数据不会丢失。")

# ============================== 2 登录 ==============================
h1("二、登录")
bullet("浏览器打开系统地址,输入 admin 及密码登录。")
bullet("连续输错密码 5 次,账号锁定 10 分钟。")
bullet("修改密码:右上角头像 →「修改密码」(系统设置页也可操作)。")
\
bullet("角色:账号分 管理员 / 操作员 / 只读。管理员可用全部功能;操作员可以做采集、登记、批量操作、"
       "主机监控、巡检报告等日常维护,进不了系统设置(菜单最后一项是「修改密码」);"
       "只读用户只能查看与导出。单点登录新建的账号默认只读,由管理员在「用户与角色」里调整。")

# ============================== 3 仪表盘 ==============================
h1("三、仪表盘(首页总览)")
para("打开系统默认进入仪表盘,自上而下依次为:")
bullet("统计卡:子网数、交换机数、ARP 表项、IP 利用率。")
bullet("改 IP 提醒:同一网卡在两次采集之间更换了 IP(疑似私改 IP)。"
       "核实后点击「确认」消除该条;确认记录留档备查。")
bullet("运行告警(左)与设备上下线通知(右)并排展示:")
para("运行告警 = 需要处理的事项:IP 冲突(红色)、已登记设备离线(橙色)、"
     "端口断开/恢复(24 小时内);显示绿色「一切正常」表示无事可处理;点击条目直达对应网格。",
     indent=True)
para("上下线通知 = 最近 24 小时设备上下线动态流水,每页 10 条,可翻页浏览。",
     indent=True)
bullet("子网占用排行与最近采集记录。")

# ============================== 4 交换机管理 ==============================
h1("四、交换机管理")
h2("4.1 添加交换机")
para("「交换机管理」→「＋ 添加交换机」→ 填写名称、IP、端口(默认 22)、"
     "厂商(华为 / H3C / 思科)、SSH 登录账号与密码 → 可先点「测试连接」→ 保存。"
     "交换机口令加密存储,界面永不回显。")
h2("4.2 采集")
bullet("手动采集:列表行「采集」按钮,或顶部「全部采集」。")
bullet("定时采集:系统设置 → 定时采集 → 启用并设置间隔(分钟)→ 保存;"
       "启用后立即执行一轮,之后按间隔自动采集。")
bullet("启动即采集:服务启动后自动补一轮(默认开启)。")
bullet("采集只执行 display / show 级只读命令,不改动交换机任何配置"
       "(每次采集依次读取 ARP 表、MAC 地址表、LLDP 邻居、LLDP 邻居详细信息、端口状态)。")
bullet("采集日志:行内「日志」按钮查看历史(成功 / 失败 / 耗时)。")
h2("4.3 端口视图与接线表")
para("行内「端口」按钮:查看每个端口的 up/down 状态、PVID、终端 MAC"
     "(对应 IP 与厂商)、LLDP 邻居(含邻居的管理地址与厂商)。")
para("端口备注:点击「用途备注」列直接输入文字,回车保存(如「301 室 AP」)。"
     "备注独立保存,采集刷新不会丢失;端口断开告警会附带备注显示。")
h2("4.4 网络拓扑(由 LLDP 邻居还原)")
para("系统根据采集到的 LLDP 邻居自动画出交换机之间的连接关系,"
     "入口在左侧菜单「网络拓扑」。")
bullet("看图:实线青色卡片 = 已纳管交换机;虚线紫色 = 未纳管的交换机 / 路由器;"
       "虚线橙色 = 无线 AP;虚线灰色 = 终端(摄像头、话机、打印机等)。"
       "连线上的文字是两端的端口号;实线 = 两端互相看到,虚线 = 只有一侧上报。"
       "多级网络从左到右分层排布;只有一个汇聚节点、邻居较多时排成环形"
       "(汇聚在中间,邻居沿四周排开),连线不会从别的卡片后面穿过。")
bullet("操作:拖动空白处平移,滚轮缩放,「适应窗口」回到全览;节点可拖动摆放;"
       "悬停节点会高亮它与相邻的设备,悬停连线只亮这一条和它的两端;"
       "鼠标停一会儿会显示设备提示卡(类型、管理地址、端口数、最近采集);"
       "右上角「⟳ 刷新」重新计算。手动平移 / 缩放过之后,窗口大小变化不会再自动跳回全览。")
bullet("只看交换机:右上角「显示终端」去掉勾选,可以先把终端(PC、摄像头等)藏起来,"
       "只看交换机之间的连线;重新勾选恢复,设置会记住。")
bullet("点节点:已纳管交换机 → 打开端口视图;未纳管设备 → 打开详情"
       "(类型、厂商、管理地址及来源、被哪台交换机的哪个端口看到、下挂终端清单,"
       "终端 IP 可点击直达网格)。")
bullet("下方的「发现的未纳管设备」表:可按类型筛选,按名称 / 地址 / MAC 搜索。")
bullet("加入管理:厂商为华为 / H3C / 思科的交换机,点「＋ 加入管理」——"
       "名称、管理地址、厂商、连接位置已自动填好,只需补 SSH 账号密码 →「添加」→"
       "回到「交换机管理」点「采集」。系统不会自动登录新发现的设备。")
bullet("管理地址后的标签表示地址来源:LLDP = 邻居自己上报;ARP = 用邻居的 Chassis MAC"
       "在 ARP 表里查到;推断 = 按 MAC 前缀和所在端口推测,建议核实。"
       "显示「未发现」说明该设备的地址不在已采集交换机的 ARP 表里。")
bullet("下挂终端:邻居交换机上联口学到的 MAC,经 ARP 表换成 IP,"
       "即这台邻居交换机下面挂了哪些终端。")
bullet("锐捷等其他厂商的设备能被发现,但暂不支持采集,没有「加入管理」按钮。")

# ============================== 5 子网管理与网格 ==============================
h1("五、子网管理与 IP 网格")
bullet("子网一般由采集自动发现并创建(按 VLAN 命名),也可手动添加"
       "(名称 + 网段 + 网关)。")
bullet("点击任一子网进入 16×16 网格视图,每个格子代表一个 IP 地址:"
       "绿色=在线占用,蓝色=已登记,黄色=已保留,红色=离线,灰色=空闲;"
       "紫色框=网关;红色框加感叹号=IP 冲突。")
bullet("悬停查看详情:MAC、厂商、VLAN、接口、来源交换机、首次发现 / 最近采集时间。")
bullet("点击空白或已登记格子可填写登记信息(主机名、描述、房间号、使用人等),"
       "保存即完成登记。")
bullet("清除离线地址(使用人离职、设备撤走后格子变红):点开该格子,点 ARP 框右上角"
       "「清除此地址」,再点「确认清除」。会删除该地址的离线记录、登记信息和上下线历史,"
       "格子恢复为空闲;不可恢复,请先确认设备确实不再使用。只对离线地址开放,"
       "在线地址不显示该按钮。")
bullet("顶部下拉可按交换机 / VLAN 跳转到对应网段;搜索框支持临时过滤 IP。")
bullet("「导出 CSV」导出该网段全量数据;「导入登记 CSV」批量登记"
       "(留空的字段不会覆盖已有值)。")
bullet("批量操作:网格页「批量操作」粘贴 IP 列表,批量登记 / 保留 / 释放;"
       "逐条返回失败原因。释放只删除登记,不清除 ARP 历史。")
bullet("CSV 导入会先预览新增 / 更新 / 失败行,点「确认导入」才写入。")

# ============================== 6 数据治理 ==============================
h1("六、数据治理(提升登记率)")
para("打开侧边栏「数据治理」页面:")
bullet("顶部统计:设备总数、已登记数、登记率、离线超期数量;下方为各子网登记率进度条。")
bullet("设备明细表:未登记设备排在最前。点击「主机名 / 使用人 / 处室单位」等单元格"
       "直接输入内容,回车保存后自动标记为已登记——这是补录登记最快的方式。")
bullet("筛选:按子网、登记状态、在线状态、关键词(IP / MAC / 主机名 / 使用人)。")
bullet("「筛离线超期」:一键列出离线超过阈值(7~90 天可选)的僵尸地址。")
bullet("「导出当前清单 CSV」:导出带 MAC / 厂商 / 交换机等线索的核对模板,"
       "可分发给各处室线下填写后再录入。")

# ============================== 7 巡检报告 ==============================
h1("七、巡检报告")
bullet("手动生成:右上角「⟳ 生成本周报告」,一键生成并自动打开查看。")
bullet("自动生成:启用后按周期(默认 7 天)自动生成,保留最近 N 份。")
bullet("报告内容:概览统计、本期新增设备、本期下线设备、离线超期、IP 冲突、"
       "改 IP 记录、各网段健康(占用率 + 登记率)、采集成功率。")
bullet("导出 HTML:下载独立报告文件,浏览器打开后按 Ctrl+P 可打印成 PDF 存档。")

# ============================== 7A 主机监控 ==============================
h1("七A、主机监控(tcping)")
para("打开侧边栏「主机监控」——用于监控不经过采集交换机的设备"
     "(服务器、打印机、摄像头等),只要 IP:端口 能建立 TCP 连接即判定在线:")
bullet("导入主机:点「⬇ 模板」下载 CSV 模板(IP, 端口, 名称),填好后"
       "「⬆ 导入 CSV」批量添加;相同 IP+端口重复导入时自动更新名称;"
       "导入结果弹窗显示新增 / 更新 / 失败行明细。")
bullet("检测:点「⟳ 立即检测」全部探测一遍;行内「检测」单台探测;"
       "启用定时检测(默认 5 分钟一轮)后自动保持状态刷新。")
bullet("列表:在线(绿)/ 离线(红,显示离线时长)、最近检测时间、最近在线时间;"
       "可按状态筛选、按 IP / 名称搜索;点名称直接改名;单台删除或清空全部。")
para("建议:常用服务端口选业务端口(如 Web 80/443、SSH 22、数据库 3306、"
     "打印 9100),端口通即代表服务存活,比单纯 ping 更准确。")

# ============================== 8 备份与恢复 ==============================
h1("八、备份与恢复(系统设置页)")
bullet("手动备份:「⬇ 导出备份文件」下载整库备份 zip"
       "(含交换机、子网、ARP、登记、账号与加密密钥)。")
bullet("恢复:「⬆ 从备份文件恢复…」选择 zip → 确认。覆盖前系统自动留存"
       "当前状态快照,支持从快照再恢复回去;也可直接点击文件列表中的「恢复」。")
bullet("恢复的是备份当时的账号与登录密钥:如果备份来自另一台服务器,"
       "恢复完成后需要用备份里的账号密码重新登录。")
bullet("提示「数据库文件正被其他操作占用」:有其他操作正在使用数据库,等几秒再点一次。"
       "恢复失败时页面会给出具体原因(备份包损坏、不属于本系统等),当前数据不受影响。")
bullet("自动备份:启用后按间隔自动备份到服务器 backend/backups/ 目录,保留最近 N 份。")
para("重要:备份包内含加密密钥,请妥善保管,勿外传。", bold=True)

\
# ============================== 8A 版本升级 ==============================
h1("八A、版本升级(系统设置页)")
para("v1.15.2 起支持在页面里直接升级,不需要再导出备份、到新版本里导入。", bold=True)
bullet("升级包(两种都行):双击 release.bat 生成版本目录,把整个目录压缩成一个 zip;"
       "或在源项目上运行 python tools/make_upgrade.py,"
       "直接得到 版本/<项目名>/ipam-v<版本号>-upgrade.zip。")
para("步骤(系统设置 → 版本升级):")
add_table(["步骤", "说明"], [
    ["1. 上传", "点「⬆ 上传升级包…」选择或拖入 zip"],
    ["2. 查看版本与说明", "页面显示升级包的版本号、升级说明、文件校验与签名结果、数据库检查;"
                      "确认后点「是,继续(先备份)」"],
    ["3. 自动备份后确认", "系统自动备份当前数据(备份列表里类型为「升级前备份」);"
                      "核对后点「确认升级到新版本号」"],
    ["4. 等待", "服务自行停止、替换程序文件、重新启动,约 1 分钟;完成后页面自动刷新。"
             "期间不要关闭或刷新页面"],
], widths=[4.0, 12.0])
para("结果:")
bullet("成功:页面提示升级完成,「版本升级」卡片与「系统信息」显示新版本;数据库、配置、登录态都不变。")
bullet("新版本没起来:系统自动换回旧文件并重新启动,页面显示「已恢复上一版本」和新版本的报错原文。")
bullet("回退:点卡片上的「回退到上一版本」把程序换回升级之前的那一份(回退前同样自动备份)。"
       "它只换程序文件;如果新版本改过数据库结构,回退后数据异常时,用「升级前备份」恢复。")
bullet("升级记录:卡片上的「升级记录」列出最近 50 次升级与回退"
       "(时间、操作人、版本、升级包、升级前备份与结果)。")
para("注意:")
bullet("只能升到相同或更高的版本(相同版本 = 重新安装一遍程序文件);升级包不完整、被改动过、"
       "多出清单里没有的文件、带可执行文件或脚本时会拒收并说明原因。")
bullet("开始升级前会先检查数据库(能否连上、核心表是否齐全、有没有待执行的迁移),不通过就不替换程序文件。"
       "使用 MySQL 时,升级前备份优先导出可直接导入的 mysql-dump.sql(另有一份 JSON);"
       "这份备份不能在页面里恢复,要在服务器上运行 "
       "python tools/restore_mysql_backup.py backend/backups/pre-upgrade-….zip,"
       "所以升级前建议先用数据库自己的工具再备份一次。")
bullet("做升级前备份、以及确认升级后到服务停止的几秒钟里,其他人的保存操作会提示"
       "「系统正在升级/维护,暂时禁止写入」,登录和查询不受影响;服务重新启动后自动恢复。")
bullet("升级包签名(可选):「签名设置」里填入发布机的公钥,可勾选「强制要求签名升级包」,"
       "之后只有用对应私钥签过的包才能上传。发布机用 python tools/make_upgrade_key.py 生成密钥对,"
       "生成升级包时加 --sign-key 私钥文件。私钥只放在发布机。")
bullet("v1.15.2 之前的版本没有这个入口,最后一次仍需按老办法(部署新目录 → 导出备份 → 恢复)。")
bullet("过程日志:服务器 backend\\logs\\upgrade.log。执行器中途被终止(如断电)时,"
       "把 backend\\data\\upgrade\\<编号>\\old\\ 里的文件拷回安装目录覆盖回去,再运行 start.bat。")

# ============================== 8B 用户角色与操作审计 ==============================
h1("八B、用户角色与操作审计(系统设置页)")
bullet("角色:管理员 / 操作员 / 只读。系统设置(备份恢复、存储切换、字段管理、定时采集、"
       "用户与角色、版本升级)仅管理员可用;操作员和只读用户的菜单里没有「系统设置」,"
       "最后一项是「修改密码」。")
bullet("用户与角色:把账号改为管理员 / 操作员 / 只读,不能降级最后一个管理员。"
       "单点登录新建的账号默认只读;升级到 v1.16.0 之前已有的账号升级后都是管理员,"
       "需要的话在这里调整。")
bullet("操作审计:记录登录、交换机 / 子网 / 字段变更、批量操作、备份恢复、存储切换、用户角色、"
       "升级与回退,每条有操作人和来源地址,可按动作和关键词查询。")
bullet("数据库结构版本:「系统信息」的「数据库迁移」一行显示当前结构版本(有待执行的迁移时会标出);"
       "启动时自动按序执行待执行的迁移(旧库的账号自动补上角色),"
       "升级前的数据库检查也会列出待执行的迁移。")

# ============================== 9 切换数据库 ==============================
h1("九、切换数据库(SQLite ↔ MySQL)")
para("系统设置 → 数据存储方案 →「切换到 MySQL」:")
add_table(["步骤", "说明"], [
    ["1. 填写连接信息", "MySQL 地址 / 端口 / 账号 / 密码 / 库名(默认 ipam,可自动创建)"],
    ["2. 测试连接", "点击「测试连接」确认可达与权限"],
    ["3. 勾选数据迁移", "勾选「同时迁移当前 SQLite 的全部业务数据」(默认勾选,推荐)"],
    ["4. 保存切换", "自动建库建表 + 全量复制 + 校验(秒级);失败自动留在 SQLite"],
], widths=[4.5, 11.5])
para("说明:MySQL 不可用时系统自动回退 SQLite 保证可用;"
     "切换回 SQLite 时数据回到切换前的状态。")

# ============================== 10 FAQ ==============================
h1("十、常见问题(FAQ)")
add_table(["现象", "处理方法"], [
    ["打不开页面", "运行 start.bat;确认端口未被占用(可用 start.bat 9000 换端口)"],
    ["登录失效被弹回登录页", "服务重启过,重新登录即可"],
    ["采集失败", "交换机行「日志」查看原因(网络不通 / 账号密码错 / SSH 被禁);先「测试连接」"],
    ["网格里地址一直显示离线", "设备确实下线;悬停查看「最近在线」时间。确认不再使用(如使用人离职)后,"
     "点开格子点「清除此地址」恢复为空闲"],
    ["数据误删或损坏", "系统设置 → 备份与恢复 → 从最近的 auto-* 备份恢复"],
    ["页面提示「服务器内部错误」", "打开服务器上的 backend\\logs\\ipam.log 翻到末尾,"
     "把报错内容连同操作步骤发给维护人员"],
    ["图例显示与实际不符", "点击网格页「⟳ 刷新」重新拉取数据"],
    ["拓扑页提示「暂无 LLDP 邻居数据」",
     "交换机未开启 LLDP(华为 lldp enable / H3C lldp global enable / 思科 lldp run),开启后采集一次"],
    ["邻居的「管理地址」显示未发现",
     "该设备地址不在已采集交换机的 ARP 表里;「加入管理」时手工填写"],
    ["发现的交换机没有「加入管理」按钮",
     "只支持华为 / H3C / 思科;其他厂商(如锐捷)与终端设备只展示、不采集"],
\
    ["上传升级包提示「不是发布包」或「不完整」",
     "用 make_upgrade.py 生成的升级包,或把 release.bat 生成的版本目录整个压缩成一个 zip 再上传,"
     "不要只压其中一部分"],
    ["升级后提示「已恢复上一版本」",
     "新版本一启动就退出了,系统已自动换回旧版本,数据没有变动。弹窗里有报错原文,"
     "完整过程见 backend\\logs\\upgrade.log;处理后在同一页面重新上传"],
    ["升级后想回到上一版本",
     "系统设置 → 版本升级 →「回退到上一版本」;只换程序文件,数据异常时用「升级前备份」恢复"],
    ["升级时页面长时间转圈",
     "到服务器上查看 backend\\logs\\upgrade.log 停在哪一步;服务没在运行时,"
     "把 backend\\data\\upgrade\\<编号>\\old\\ 里的文件拷回安装目录后运行 start.bat"],
\
    ["升级时提示「数据库检查没有通过」",
     "没有替换任何文件。按提示处理(恢复数据库连接,或在系统设置里明确切回 SQLite)后重新上传"],
    ["上传升级包提示「未签名」",
     "这个包没有用你的私钥签名。没有开启「强制要求签名」时可以继续,开启后会被拒收;"
     "生成升级包时加上 --sign-key 私钥文件"],
], widths=[5.0, 11.0])

# ============================== 11 日常建议 ==============================
h1("十一、日常使用建议")
add_table(["频率", "事项"], [
    ["每天", "扫一眼仪表盘告警区(绿色即可放心);处理改 IP 提醒"],
    ["每周", "查看一份巡检报告;在数据治理页补录登记(目标登记率 ≥ 80%)"],
    ["每月", "核对离线超期清单并回收地址;导出一份备份保存到其他位置"],
    ["新设备 / 交接", "网格页点击格子登记 → 数据治理页核对 → 自动纳入下周报告"],
], widths=[3.5, 12.5])

footer_page_number()

out = str(Path(__file__).resolve().parent / "操作手册.docx")
doc.save(out)
print("saved:", out)
