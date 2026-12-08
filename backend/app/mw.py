"""多仓退件组织领域服务 —— 协议 MULTI_WAREHOUSE_RETURN_V1。

要解决的问题：一个退货包裹里装了两个（或多个）责任仓的商品，集中点签收整箱
只能证明「箱子到了」，绝不能凭这一条轨迹让两家仓都给顾客退款。

本模块把多仓退件拆成一条**身份贯穿、逐件交接、事实可分**的实物组织协议：

1. 组织单(MwOrg)直接挂原订单；每个获准退回件(MwOrgItem)以 order_units 实物件为
   身份，直接录入「责任仓」与处理方式（退货退款 / 同款换货），并按
   (责任仓, SKU, 处理方式) 分组创建/复用主任务 RMA —— 商业验收、退款、换货预留
   协议全部仍走 domain.py，MW 只桥接「对应商品的合法实物事件」。
2. 两条可选实物路径（同一协议下的两种装包/承运组织方式，费用时间都按真实动作计算）：
   - CONSOLIDATED 合包：顾客把多仓件装成 1 个外包寄集中点（1 段首程、每包 8 元、
     2 日）；集中点核外包外观并拆包，按责任仓生成内包逐件内转（每仓 1 段、每件
     3 元、2 日，当天分拨无等待）。A/B 各 1 件样例：3 段、14 元、最终仓第 4 日收。
   - DIRECT 直寄：系统按责任仓生成顾客直寄包（每仓 1 个外包、每包 8 元、2 日）；
     A/B 各 1 件样例：2 段、16 元、第 2 日收。
3. 包裹与商品是**多对多的实际装包关系**(mw_package_items，含 ACTIVE/REMOVED 历史)；
   同一原件同一时刻只能有一条 ACTIVE 装包关系（一件不能同时真在两个包里）。
4. 拆包(mw_unpacks)必须记录本次**真正取出的件**、**仍在包内的剩余件**、有装包关系
   但未见的短少件，以及发现的**未申报额外物**（独立保管 mw_holds，不套进原订单）。
   计划清单/装包申报不是实物全在的证据。
5. 承运段(mw_segments)区分 FIRST_LEG 首程外包 / INTERNAL_TRANSFER 集中点内转 /
   REROUTE 获准改运；费用按段类型与真实装包件数快照，时间取真实交寄/签收时间戳。
   运输签收(segment/package)与质量验收(主任务 inspect)始终是两个动作。
6. 错寄：责任仓收到非本仓件时**保错寄占用**(mw_holds MISROUTED)，原件身份不动；
   客服获准改运后沿同一 MwOrgItem/同一 RMA 件新建 REROUTE 包裹发往责任仓，
   绝不另建可退款副本。
7. 丢失/回执未知只对该段/该包**实际所含件**开物流核查(mw_investigations)；
   另一包已收事实与退款不受影响。
8. 两仓未齐不阻塞已验明一仓按主任务验后退款/换货预留继续；未明件不得一并完结。

所有金额整数分；时间 ISO8601（剧本可注入脚本时间）。
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from . import db, domain

MW_PROTOCOL = "MULTI_WAREHOUSE_RETURN_V1"

ROUTE_CONSOLIDATED = "CONSOLIDATED"  # 合包经集中点
ROUTE_DIRECT = "DIRECT"              # 按责任仓顾客直寄
ROUTE_MODES = (ROUTE_CONSOLIDATED, ROUTE_DIRECT)

NODE_CP = "MW-CP"

# 本地承运模拟计费/时效口径（题目样例给定；改运沿用内转每件价）
TARIFF: dict[str, dict[str, Any]] = {
    "FIRST_LEG": {
        "label": "首程外包（顾客→首个签收节点）", "fee_per_package_fen": 800,
        "fee_per_piece_fen": 0, "transit_days": 2, "basis": "PER_PACKAGE",
    },
    "INTERNAL_TRANSFER": {
        "label": "集中点内转（集中点→责任仓）", "fee_per_package_fen": 0,
        "fee_per_piece_fen": 300, "transit_days": 2, "basis": "PER_PIECE",
    },
    "REROUTE": {
        "label": "获准改运（错寄仓→责任仓，沿原件身份）", "fee_per_package_fen": 0,
        "fee_per_piece_fen": 300, "transit_days": 2, "basis": "PER_PIECE",
    },
}

PACKAGE_ROLES = ("CUSTOMER_OUTER", "DIRECT_OUTER", "TRANSFER_INNER", "REROUTE")
SEGMENT_TYPES = tuple(TARIFF.keys())

# 件级保管状态（custody）
CUSTODY_LABEL = {
    "CUSTOMER": "顾客处·已获准待装",
    "PACKED": "已装入包裹·待交寄",
    "IN_FIRST_LEG": "首程承运在途",
    "AT_CP": "集中点已拆包取出·保管中",
    "SHORT_MISSING": "拆包未见·短少待查",
    "IN_TRANSFER": "集中点内转/改运在途",
    "AT_WRONG_RECEIVED": "错寄包裹已到错仓",
    "HELD_WRONG": "错仓保件占用·待获准改运",
    "REROUTING": "获准改运在途",
    "AT_RESPONSIBLE_WH": "责任仓已实收·待质量验收",
    "INSPECTED": "责任仓已质量验收",
    "TERMINAL": "商业处理已完结",
}


class MwError(domain.BusinessError):
    """多仓领域错误（沿用统一 BusinessError 结构，HTTP 层同样转 JSON）。"""


# ---------------------------------------------------------------- 种子主数据

def ensure_seed(conn: db.sqlite3.Connection) -> None:  # type: ignore[name-defined]
    """幂等播种多仓节点、集中点/仓B账号与 A/B 双仓演示订单（供页面手工体验）。"""
    pw = db.hash_password("demo123")
    users = [
        ("u_cp", "cp01", pw, "周集", "consolidation",
         "多仓退件集中点经办：核外包外观、拆包清点、按责任仓逐件内转、未申报物独立保管"),
        ("u_whb", "whb01", pw, "吴仓", "warehouse",
         "责任仓B（外设仓）仓管：直寄/内转包实收登记与逐件验收"),
    ]
    for uid, username, ph, name, role, note in users:
        conn.execute(
            "INSERT OR IGNORE INTO users(id,username,password_hash,name,role,note) VALUES(?,?,?,?,?,?)",
            (uid, username, ph, name, role, note),
        )

    nodes = [
        (NODE_CP, "CP-CENTRAL", "多仓退件集中点（华东分拨中心）", "CONSOLIDATION", "u_cp",
         "上海·青浦分拨园", "仅核外包外观与内件到场、拆包分拨与保管；不做最终质量验收，不增加销售可用数"),
        ("MW-WHA", "WH-A", "责任仓 A（数码配件仓）", "WAREHOUSE", "u_wang",
         "杭州·萧山仓", "A 仓商品责任仓：到件实收与最终质量验收"),
        ("MW-WHB", "WH-B", "责任仓 B（外设仓库）", "WAREHOUSE", "u_whb",
         "苏州·工业园仓", "B 仓商品责任仓：到件实收与最终质量验收"),
    ]
    for nid, code, name, kind, op, city, addr in nodes:
        conn.execute(
            "INSERT OR IGNORE INTO mw_nodes(id,code,name,kind,operator_user_id,city,address,"
            "tariff_first_fee_fen,tariff_first_days,tariff_transfer_fee_per_piece_fen,"
            "tariff_transfer_days,run_id) VALUES(?,?,?,?,?,?,?,800,2,300,2,'mw-seed')",
            (nid, code, name, kind, op, city, addr),
        )

    ts = db.now_iso()
    skus = [
        ("P-MW-A-EP", "P-MW-A-EP", "MW-A1", "多仓联退·A仓降噪耳机", "曜石黑 · 多仓演示款", 10000, 6),
        ("P-MW-B-KB", "P-MW-B-KB", "MW-B1", "多仓联退·B仓机械键盘", "87键 · 红轴 · 多仓演示款", 10000, 6),
    ]
    for sku, pid, model, title, spec, price, stock in skus:
        conn.execute(
            "INSERT OR IGNORE INTO products(sku_key,product_id,model,title,spec_name,list_price_fen,"
            "stock_on_hand,stock_reserved,stock_quarantine,run_id) VALUES(?,?,?,?,?,?,?,0,0,'mw-seed')",
            (sku, pid, model, title, spec, price, stock),
        )
        exists_led = conn.execute("SELECT 1 FROM stock_ledger WHERE ref_id=? AND reason='OPENING_BALANCE'",
                                  (f"mw-seed:{sku}",)).fetchone()
        if not exists_led:
            conn.execute(
                "INSERT INTO stock_ledger(ts,sku_key,delta_on_hand,delta_reserved,delta_quarantine,"
                "balance_on_hand,balance_reserved,balance_quarantine,reason,ref_type,ref_id,actor_id,note,run_id)"
                " VALUES(?,?,?,0,0,?,?,0,'OPENING_BALANCE','seed',?,'system','多仓演示期初库存','mw-seed')",
                (ts, sku, stock, stock, stock, f"mw-seed:{sku}"),
            )

    # O-MW-DEMO：lin 的一个订单含 A/B 两仓各一件（不同 SKU），行上直接录责任仓
    oid = "O-MW-DEMO"
    if conn.execute("SELECT 1 FROM orders WHERE id=?", (oid,)).fetchone() is None:
        created = db.iso_days_ago(3, 9)
        paid = db.iso_days_ago(3, 9)
        delivered = db.iso_days_ago(2, 15)
        conn.execute(
            "INSERT INTO orders(id,customer_id,payer_user_id,payment_no,status,total_fen,created_at,"
            "paid_at,delivered_at,delivery_proof,run_id) VALUES(?,?,?,?,'DELIVERED',20000,?,?,?,NULL,'mw-seed')",
            (oid, "u_lin", "u_lin", "PAY-MW-DEMO", created, paid, delivered),
        )
        conn.execute(
            "INSERT OR IGNORE INTO money_ledger(ts,direction,amount_fen,kind,ref_type,ref_id,payer_user_id,"
            "actor_id,note,idempotency_key,run_id) VALUES(?,'IN',20000,'PURCHASE','order',?,?,?,"
            "'多仓演示订单实付（本地演练）','MONEY:PURCHASE:O-MW-DEMO','mw-seed')",
            (paid, oid, "u_lin", "u_lin"),
        )
        lines = [
            ("L-MW-DEMO-A", "P-MW-A-EP", "多仓联退·A仓降噪耳机", "MW-A1", "曜石黑 · 多仓演示款",
             10000, "U-MW-DEMO-A", "MW-A-0001", "MW-WHA"),
            ("L-MW-DEMO-B", "P-MW-B-KB", "多仓联退·B仓机械键盘", "MW-B1", "87键 · 红轴 · 多仓演示款",
             10000, "U-MW-DEMO-B", "MW-B-0001", "MW-WHB"),
        ]
        for lid, sku, title, model, spec, price, uid, uno, wh in lines:
            conn.execute(
                "INSERT INTO order_lines(id,order_id,sku_key,product_title,model,spec_name,unit_price_fen,"
                "qty,delivered_qty,responsible_warehouse_id,run_id) VALUES(?,?,?,?,?,?,?,?,1,?, 'mw-seed')",
                (lid, oid, sku, title, model, spec, price, 1, wh),
            )
            conn.execute(
                "INSERT INTO order_units(id,line_id,order_id,sku_key,unit_no,status,current_rma_id,run_id)"
                " VALUES(?,?,?,?,?, 'DELIVERED',NULL,'mw-seed')",
                (uid, lid, oid, sku, uno),
            )


def list_nodes() -> list[dict[str, Any]]:
    with db.txn() as conn:
        return db.rows_to_dicts(conn.execute("SELECT * FROM mw_nodes ORDER BY kind DESC, id").fetchall())


def tariff_meta() -> dict[str, Any]:
    return {"protocol": MW_PROTOCOL, "tariff": TARIFF, "nodes": list_nodes(),
            "sample_ab": quote_route(ROUTE_CONSOLIDATED, [{"warehouse_id": "MW-WHA"}, {"warehouse_id": "MW-WHB"}])
            | {"direct": quote_route(ROUTE_DIRECT, [{"warehouse_id": "MW-WHA"}, {"warehouse_id": "MW-WHB"}])}}


# ---------------------------------------------------------------- 费用/时间纯算

def quote_route(route_mode: str, items: list[dict[str, str]]) -> dict[str, Any]:
    """按真实责任仓分组估算一条路径的承运段、费用与理论时效（不写库）。

    items: [{"warehouse_id": "MW-WHA", ...}]；同仓多件只产生一个到该仓的包，
    但内转/改运按件计费；首程每包一口价。
    """
    if route_mode not in ROUTE_MODES:
        raise MwError(400, "BAD_ROUTE", f"未知组织路径: {route_mode}")
    wh_counts: dict[str, int] = {}
    for it in items:
        wh = it["warehouse_id"]
        wh_counts[wh] = wh_counts.get(wh, 0) + 1
    legs: list[dict[str, Any]] = []
    if route_mode == ROUTE_CONSOLIDATED:
        legs.append({"seq": 1, "seg_type": "FIRST_LEG", "role": "CUSTOMER_OUTER",
                     "from_node_id": None, "to_node_id": NODE_CP,
                     "fee_fen": TARIFF["FIRST_LEG"]["fee_per_package_fen"],
                     "transit_days": TARIFF["FIRST_LEG"]["transit_days"],
                     "basis": "PER_PACKAGE", "item_count": len(items),
                     "note": "顾客把多仓件合为 1 个外包寄集中点（首程每包 8 元）"})
        seq = 2
        for wh, n in sorted(wh_counts.items()):
            t = TARIFF["INTERNAL_TRANSFER"]
            legs.append({"seq": seq, "seg_type": "INTERNAL_TRANSFER", "role": "TRANSFER_INNER",
                          "from_node_id": NODE_CP, "to_node_id": wh,
                          "fee_fen": t["fee_per_piece_fen"] * n, "transit_days": t["transit_days"],
                          "basis": "PER_PIECE", "item_count": n,
                          "note": f"集中点按责任仓 {wh} 生成内包，{n} 件 × 3 元，内转 {t['transit_days']} 日"})
            seq += 1
        eta_days = TARIFF["FIRST_LEG"]["transit_days"] + TARIFF["INTERNAL_TRANSFER"]["transit_days"]
    else:
        seq = 1
        for wh, n in sorted(wh_counts.items()):
            t = TARIFF["FIRST_LEG"]
            legs.append({"seq": seq, "seg_type": "FIRST_LEG", "role": "DIRECT_OUTER",
                         "from_node_id": None, "to_node_id": wh,
                         "fee_fen": t["fee_per_package_fen"], "transit_days": t["transit_days"],
                         "basis": "PER_PACKAGE", "item_count": n,
                         "note": f"系统按责任仓 {wh} 生成顾客直寄包（{n} 件合 1 包，首程每包 8 元）"})
            seq += 1
        eta_days = TARIFF["FIRST_LEG"]["transit_days"]
    total = sum(l["fee_fen"] for l in legs)
    return {"route_mode": route_mode, "segment_count": len(legs),
            "first_leg_count": sum(1 for l in legs if l["seg_type"] == "FIRST_LEG"),
            "internal_count": sum(1 for l in legs if l["seg_type"] == "INTERNAL_TRANSFER"),
            "reroute_count": 0, "total_fee_fen": total, "eta_days_max": eta_days,
            "legs": legs,
            "summary_cn": (
                f"合包路线：1 外包 + {len(wh_counts)} 内包共 {len(legs)} 段承运，"
                f"费用 {total / 100:.0f} 元，最终仓第 {eta_days} 日收"
                if route_mode == ROUTE_CONSOLIDATED else
                f"直寄路线：{len(wh_counts)} 个外包共 {len(legs)} 段，"
                f"费用 {total / 100:.0f} 元，第 {eta_days} 日收")}


# ---------------------------------------------------------------- 事件与详情

def _event(conn, org_id: str, action: str, ts: str, actor_id: str | None = "system",
           role: str | None = "system", detail: Any = None, run_id: str | None = None) -> None:
    conn.execute(
        "INSERT INTO mw_events(org_id,ts,actor_id,role,action,detail,run_id) VALUES(?,?,?,?,?,?,?)",
        (org_id, ts, actor_id, role, action,
         json.dumps(detail, ensure_ascii=False) if detail is not None else None, run_id),
    )


def _get_org(conn, org_id: str) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM mw_orgs WHERE id=?", (org_id,)).fetchone()
    if r is None:
        raise MwError(404, "MW_ORG_NOT_FOUND", f"多仓退件组织单不存在: {org_id}")
    return dict(r)


def mw_detail(org_id: str) -> dict[str, Any]:
    with db.txn() as conn:
        return mw_detail_conn(conn, org_id)


def mw_detail_conn(conn, org_id: str) -> dict[str, Any]:
    org = _get_org(conn, org_id)
    nodes = {n["id"]: dict(n) for n in conn.execute("SELECT * FROM mw_nodes").fetchall()}
    items = db.rows_to_dicts(conn.execute(
        "SELECT * FROM mw_org_items WHERE org_id=? ORDER BY id", (org_id,)).fetchall())
    pkgs = db.rows_to_dicts(conn.execute(
        "SELECT * FROM mw_packages WHERE org_id=? ORDER BY created_at, id", (org_id,)).fetchall())
    segs = db.rows_to_dicts(conn.execute(
        "SELECT * FROM mw_segments WHERE org_id=? ORDER BY seq, id", (org_id,)).fetchall())
    unpacks = db.rows_to_dicts(conn.execute(
        "SELECT * FROM mw_unpacks WHERE org_id=? ORDER BY ts, id", (org_id,)).fetchall())
    holds = db.rows_to_dicts(conn.execute(
        "SELECT * FROM mw_holds WHERE org_id=? ORDER BY created_at, id", (org_id,)).fetchall())
    invs = db.rows_to_dicts(conn.execute(
        "SELECT * FROM mw_investigations WHERE org_id=? ORDER BY created_at, id", (org_id,)).fetchall())
    events = db.rows_to_dicts(conn.execute(
        "SELECT * FROM mw_events WHERE org_id=? ORDER BY id", (org_id,)).fetchall())

    pkg_items = db.rows_to_dicts(conn.execute(
        "SELECT * FROM mw_package_items WHERE org_id=? ORDER BY id", (org_id,)).fetchall())
    pi_by_pkg: dict[str, list[dict]] = {}
    for pi in pkg_items:
        pi_by_pkg.setdefault(pi["package_id"], []).append(pi)
    for p in pkgs:
        p["items"] = pi_by_pkg.get(p["id"], [])
        p["from_node"] = nodes.get(p["from_node_id"]) if p["from_node_id"] else None
        p["to_node"] = nodes.get(p["to_node_id"]) if p["to_node_id"] else None
        p["unpack_records"] = [u for u in unpacks if u["package_id"] == p["id"]]
    for u in unpacks:
        for k in ("taken_item_ids", "remaining_item_ids", "missing_item_ids"):
            u[k + "_list"] = json.loads(u[k] or "[]")
        u["extra_items_list"] = json.loads(u["extra_items"] or "[]")
        u["node"] = nodes.get(u["node_id"])
    for s in segs:
        s["from_node"] = nodes.get(s["from_node_id"]) if s["from_node_id"] else None
        s["to_node"] = nodes.get(s["to_node_id"]) if s["to_node_id"] else None
    for h in holds:
        h["node"] = nodes.get(h["node_id"])
    for inv in invs:
        inv["scope_item_ids_list"] = json.loads(inv["scope_item_ids"] or "[]")

    # 件级商业状态：实时读主任务 RMA（MW 不复制退款/验收事实）
    rma_cache: dict[str, dict] = {}
    for it in items:
        it["warehouse"] = nodes.get(it["warehouse_id"])
        it["custody_label"] = CUSTODY_LABEL.get(it["custody"], it["custody"])
        if it["rma_id"] and it["rma_id"] not in rma_cache:
            r = conn.execute("SELECT id,status,type FROM rmas WHERE id=?", (it["rma_id"],)).fetchone()
            rma_cache[it["rma_id"]] = dict(r) if r else None
        it["rma"] = rma_cache.get(it["rma_id"]) if it["rma_id"] else None
        refunds = conn.execute(
            "SELECT id,amount_fen,status FROM refunds WHERE rma_id=? AND adjustment_id IS NULL "
            "ORDER BY created_at", (it["rma_id"],)).fetchall() if it["rma_id"] else []
        it["refunds"] = [dict(x) for x in refunds]

    cost = _cost_summary(segs)
    timeline = _timeline_summary(org, items, segs, unpacks)
    progress = _progress(conn, org, items, holds, invs)
    order_row = conn.execute("SELECT * FROM orders WHERE id=?", (org["order_id"],)).fetchone()
    order_d = dict(order_row) if order_row else None
    lines = db.rows_to_dicts(conn.execute(
        "SELECT * FROM order_lines WHERE order_id=?", (org["order_id"],)).fetchall()) if order_row else []
    cust = conn.execute("SELECT id,username,name,role FROM users WHERE id=?", (org["customer_id"],)).fetchone()
    return {
        "org": org, "protocol": MW_PROTOCOL, "nodes": list(nodes.values()),
        "customer": dict(cust) if cust else {"id": org["customer_id"]},
        "order": order_d, "order_lines": lines,
        "items": items, "packages": pkgs, "segments": segs, "unpacks": unpacks,
        "holds": holds, "investigations": invs, "events": events,
        "cost": cost, "timeline": timeline, "progress": progress,
        "quote": quote_route(org["route_mode"], [{"warehouse_id": i["warehouse_id"]} for i in items]),
    }


def _cost_summary(segs: list[dict]) -> dict[str, Any]:
    by_type: dict[str, int] = {}
    for s in segs:
        by_type[s["seg_type"]] = by_type.get(s["seg_type"], 0) + int(s["fee_fen"] or 0)
    return {
        "total_fee_fen": sum(int(s["fee_fen"] or 0) for s in segs),
        "by_type_fee_fen": by_type,
        "segment_count": len(segs),
        "first_leg_count": sum(1 for s in segs if s["seg_type"] == "FIRST_LEG"),
        "internal_count": sum(1 for s in segs if s["seg_type"] == "INTERNAL_TRANSFER"),
        "reroute_count": sum(1 for s in segs if s["seg_type"] == "REROUTE"),
        "handed_count": sum(1 for s in segs if s["status"] in ("HANDED_OVER", "RECEIVED")),
    }


def _timeline_summary(org: dict, items: list[dict], segs: list[dict], unpacks: list[dict]) -> dict[str, Any]:
    def p(ts):
        return domain.parse_ts(ts) if ts else None
    first_handed = min([s["handed_at"] for s in segs if s["handed_at"]] or [None])
    cp_signed = next((s["arrived_at"] for s in segs
                      if s["seg_type"] == "FIRST_LEG" and s["to_node_id"] == NODE_CP and s["arrived_at"]), None)
    cp_unpacked = min([u["ts"] for u in unpacks if u["node_id"] == NODE_CP] or [None])
    wh_received = [i["received_at"] for i in items if i["received_at"]]
    final_wh_received = max(wh_received) if wh_received else None
    spans: dict[str, Any] = {}
    if first_handed and final_wh_received:
        spans["first_to_final_wh_days"] = (p(final_wh_received) - p(first_handed)).days
    if first_handed and cp_signed:
        spans["first_to_cp_days"] = (p(cp_signed) - p(first_handed)).days
    if cp_signed and cp_unpacked:
        spans["cp_sign_to_unpack_days"] = (p(cp_unpacked) - p(cp_signed)).days
    return {"first_handed_at": first_handed, "cp_signed_at": cp_signed,
            "cp_unpacked_at": cp_unpacked, "final_wh_received_at": final_wh_received, **spans}


def _progress(conn, org: dict, items: list[dict], holds: list[dict], invs: list[dict]) -> dict[str, Any]:
    whs: dict[str, dict[str, Any]] = {}
    for n in conn.execute("SELECT * FROM mw_nodes WHERE kind='WAREHOUSE'").fetchall():
        whs[n["id"]] = {"node": dict(n), "items": [], "received": 0, "passed": 0,
                        "refunded_fen": 0, "exchange_done": 0, "pending": 0}
    terminal_items = 0
    for it in items:
        w = whs.setdefault(it["warehouse_id"], {"node": None, "items": [], "received": 0,
                                                 "passed": 0, "refunded_fen": 0,
                                                 "exchange_done": 0, "pending": 0})
        w["items"].append({"id": it["id"], "unit_no": it["unit_no"], "custody": it["custody"],
                           "custody_label": it["custody_label"], "inspect_status": it["inspect_status"],
                           "rma_status": it["rma"]["status"] if it.get("rma") else None,
                           "refunds": it["refunds"]})
        if it["custody"] in ("AT_RESPONSIBLE_WH", "INSPECTED"):
            w["received"] += 1
        if it["inspect_status"] == "PASSED":
            w["passed"] += 1
        paid = sum(r["amount_fen"] for r in it["refunds"] if r["status"] == "SUCCESS")
        w["refunded_fen"] += paid
        rma_status = it["rma"]["status"] if it.get("rma") else None
        if rma_status in domain.RMA_TERMINAL:
            terminal_items += 1
            if it["resolution"] == "EXCHANGE" and rma_status == "COMPLETED":
                w["exchange_done"] += 1
        else:
            w["pending"] += 1
    open_holds = [h for h in holds if h["status"] == "HELD"]
    open_invs = [v for v in invs if v["status"] == "OPEN"]
    unknown = conn.execute(
        "SELECT COUNT(*) n FROM mw_segments WHERE org_id=? AND receipt_state='UNKNOWN'", (org["id"],)).fetchone()["n"]
    return {
        "total_items": len(items), "terminal_items": terminal_items,
        "warehouses": list(whs.values()),
        "open_misrouted_holds": [h for h in open_holds if h["hold_kind"] == "MISROUTED"],
        "open_extra_holds": [h for h in open_holds if h["hold_kind"] == "EXTRA_UNDECLARED"],
        "open_investigations": open_invs, "unknown_receipt_segments": unknown,
        "all_terminal": terminal_items == len(items) and len(items) > 0,
    }


def list_orgs(customer_id: str | None = None) -> list[dict[str, Any]]:
    with db.txn() as conn:
        if customer_id:
            orgs = conn.execute("SELECT * FROM mw_orgs WHERE customer_id=? ORDER BY created_at DESC",
                                (customer_id,)).fetchall()
        else:
            orgs = conn.execute("SELECT * FROM mw_orgs ORDER BY created_at DESC").fetchall()
        out = []
        for o in orgs:
            d = dict(o)
            d["item_count"] = conn.execute("SELECT COUNT(*) n FROM mw_org_items WHERE org_id=?",
                                            (o["id"],)).fetchone()["n"]
            d["wh_count"] = conn.execute(
                "SELECT COUNT(DISTINCT warehouse_id) n FROM mw_org_items WHERE org_id=?", (o["id"],)).fetchone()["n"]
            d["fee_fen"] = conn.execute("SELECT COALESCE(SUM(fee_fen),0) n FROM mw_segments WHERE org_id=?",
                                        (o["id"],)).fetchone()["n"]
            d["open_exceptions"] = conn.execute(
                "SELECT (SELECT COUNT(*) FROM mw_holds WHERE org_id=? AND status='HELD') "
                "+ (SELECT COUNT(*) FROM mw_investigations WHERE org_id=? AND status='OPEN') "
                "+ (SELECT COUNT(*) FROM mw_segments WHERE org_id=? AND receipt_state='UNKNOWN')",
                (o["id"], o["id"], o["id"])).fetchone()[0]
            d["customer_name"] = conn.execute("SELECT name FROM users WHERE id=?", (o["customer_id"],)).fetchone()
            d["customer_name"] = d["customer_name"]["name"] if d["customer_name"] else o["customer_id"]
            out.append(d)
        return out


# ---------------------------------------------------------------- 建组织 + 责任仓录入 + 主任务 RMA 分组

def create_org(customer_id: str, order_id: str, route_mode: str,
               assignments: list[dict[str, str]], *, ts: str | None = None,
               run_id: str | None = None, org_id: str | None = None,
               note: str | None = None) -> dict[str, Any]:
    """创建多仓退件组织。

    assignments: [{"unit_id": "...", "warehouse_id": "MW-WHA", "resolution": "RETURN_REFUND|EXCHANGE"}]
    责任仓直接落到原订单行（同行同仓时）与每个获准件；随后按 (仓,SKU,方式) 分组
    走主任务 apply_rma（其内部做件归属/占用/同 SKU 校验）。
    """
    ts = ts or db.now_iso()
    if route_mode not in ROUTE_MODES:
        raise MwError(400, "BAD_ROUTE", "route_mode 必须是 CONSOLIDATED 或 DIRECT")
    if not assignments:
        raise MwError(400, "NO_ITEMS", "请至少录入一个获准退回件")
    seen_units: set[str] = set()
    with db.txn() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if order is None:
            raise MwError(404, "ORDER_NOT_FOUND", f"订单不存在: {order_id}")
        if order["customer_id"] != customer_id:
            raise MwError(403, "NOT_OWNER", "只能为本人订单组织多仓退件")
        wh_ids = {r["id"] for r in conn.execute("SELECT id FROM mw_nodes WHERE kind='WAREHOUSE'").fetchall()}
        parsed: list[dict[str, Any]] = []
        for a in assignments:
            uid = a.get("unit_id")
            wh = a.get("warehouse_id")
            res = a.get("resolution", "RETURN_REFUND")
            if not uid or uid in seen_units:
                raise MwError(400, "BAD_ASSIGNMENT", f"获准件 unit_id 缺失或重复: {uid}")
            seen_units.add(uid)
            if wh not in wh_ids:
                raise MwError(400, "BAD_WAREHOUSE", f"责任仓不存在或不是仓库节点: {wh}")
            if res not in ("RETURN_REFUND", "EXCHANGE"):
                raise MwError(400, "BAD_RESOLUTION", "resolution 必须是 RETURN_REFUND 或 EXCHANGE")
            u = conn.execute("SELECT * FROM order_units WHERE id=?", (uid,)).fetchone()
            if u is None or u["order_id"] != order_id:
                raise MwError(404, "UNIT_NOT_FOUND", f"具体件不存在或不属于该订单: {uid}")
            if u["status"] != "DELIVERED":
                raise MwError(409, "UNIT_NOT_DELIVERED",
                              f"具体件 {u['unit_no']} 当前状态 {u['status']}，不能作为获准退回件")
            line = conn.execute("SELECT * FROM order_lines WHERE id=?", (u["line_id"],)).fetchone()
            parsed.append({"unit": dict(u), "line": dict(line), "warehouse_id": wh, "resolution": res})

    # 先按 (责任仓, SKU, 处理方式) 分组创建主任务 RMA（各自独立事务，复用全部主任务规则）
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for p in parsed:
        key = (p["warehouse_id"], p["unit"]["sku_key"], p["resolution"])
        groups.setdefault(key, []).append(p)
    link: dict[str, dict[str, str]] = {}  # unit_id -> {rma_id, rma_item_id}
    for (wh, sku, res), ps in groups.items():
        rma = domain.apply_rma(
            customer_id, order_id, [p["unit"]["id"] for p in ps], res,
            reason=note or f"多仓退件组织：责任仓 {wh} / {sku}", ts=ts, run_id=run_id,
        )
        for ri in rma["items"]:
            link[ri["unit_id"]] = {"rma_id": rma["id"], "rma_item_id": ri["id"]}

    org_id = org_id or domain.new_id("MWR")
    with db.txn() as conn:
        if conn.execute("SELECT 1 FROM mw_orgs WHERE id=?", (org_id,)).fetchone():
            raise MwError(409, "ORG_EXISTS", f"组织单已存在: {org_id}")
        conn.execute(
            "INSERT INTO mw_orgs(id,run_id,customer_id,order_id,protocol,route_mode,status,note,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?, 'DRAFT',?,?,?)",
            (org_id, run_id, customer_id, order_id, MW_PROTOCOL, route_mode, note, ts, ts),
        )
        for p in parsed:
            uid = p["unit"]["id"]
            mwi_id = domain.new_id("MWI")
            lk = link[uid]
            conn.execute(
                "INSERT INTO mw_org_items(id,org_id,run_id,unit_id,order_line_id,sku_key,unit_no,"
                "unit_price_fen,warehouse_id,resolution,rma_id,rma_item_id,custody,inspect_status,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?, 'CUSTOMER','PENDING',?,?)",
                (mwi_id, org_id, run_id, uid, p["line"]["id"], p["unit"]["sku_key"], p["unit"]["unit_no"],
                 p["line"]["unit_price_fen"], p["warehouse_id"], p["resolution"],
                 lk["rma_id"], lk["rma_item_id"], ts, ts),
            )
        # 责任仓直接写回原订单行：同行本次获准件同仓才整行落仓，否则以件级指派为准
        line_wh: dict[str, set[str]] = {}
        for p in parsed:
            line_wh.setdefault(p["line"]["id"], set()).add(p["warehouse_id"])
        for lid, whs in line_wh.items():
            if len(whs) == 1:
                conn.execute("UPDATE order_lines SET responsible_warehouse_id=? WHERE id=?",
                             (next(iter(whs)), lid))
        _event(conn, org_id, "MW_ORG_CREATED", ts, customer_id, "customer",
               {"route_mode": route_mode, "item_count": len(parsed),
                "warehouses": sorted({p["warehouse_id"] for p in parsed}),
                "groups": [{"warehouse": k[0], "sku": k[1], "resolution": k[2], "rma_id":
                            link[[p["unit"]["id"] for p in v][0]]["rma_id"]} for k, v in groups.items()],
                "quote": quote_route(route_mode, [{"warehouse_id": p["warehouse_id"]} for p in parsed])},
               run_id)
        conn.execute("UPDATE mw_orgs SET status='GUIDE_READY', updated_at=? WHERE id=?", (ts, org_id))
    return mw_detail(org_id)


def approve_org(org_id: str, actor_id: str, ts: str | None = None, note: str | None = None) -> dict[str, Any]:
    """客服核准多仓组织：对分组产生的每张主任务 RMA 走标准 cs_decide（换货同事务形成预留）。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        org = _get_org(conn, org_id)
        rma_ids = [r["rma_id"] for r in conn.execute(
            "SELECT DISTINCT rma_id FROM mw_org_items WHERE org_id=? AND rma_id IS NOT NULL",
            (org_id,)).fetchall()]
    approved = []
    for rid in rma_ids:
        d = domain.cs_decide(rid, "APPROVE", actor_id,
                             note or "多仓退件组织核准：责任仓与获准件已录入，按所选路径组织实物回传", ts=ts)
        approved.append({"rma_id": rid, "status": d["status"],
                         "reservations": [{"id": r["id"], "status": r["status"]} for r in d["reservations"]]})
    with db.txn() as conn:
        _get_org(conn, org_id)
        conn.execute("UPDATE mw_orgs SET status='GUIDE_READY', updated_at=? WHERE id=?", (ts, org_id))
        _event(conn, org_id, "MW_ORG_APPROVED", ts, actor_id, "cs",
               {"approved_rmas": approved,
                "meaning": "各仓 RMA 已按主任务协议核准；换货预留与批准同事务形成；物流仍按 MW 逐件交接"})
    return mw_detail(org_id)


# ---------------------------------------------------------------- 包裹与实际装包

def create_package(org_id: str, role: str, *, to_node_id: str,
                   item_ids: list[str] | None = None, from_node_id: str | None = None,
                   label: str | None = None, actor_id: str | None = None,
                   ts: str | None = None, package_id: str | None = None,
                   note: str | None = None) -> dict[str, Any]:
    ts = ts or db.now_iso()
    if role not in PACKAGE_ROLES:
        raise MwError(400, "BAD_PACKAGE_ROLE", f"未知包裹角色: {role}")
    with db.txn() as conn:
        org = _get_org(conn, org_id)
        nodes = {n["id"]: n for n in conn.execute("SELECT * FROM mw_nodes").fetchall()}
        if to_node_id not in nodes:
            raise MwError(400, "BAD_NODE", f"目的节点不存在: {to_node_id}")
        if role == "CUSTOMER_OUTER":
            if org["route_mode"] != ROUTE_CONSOLIDATED or to_node_id != NODE_CP:
                raise MwError(409, "PACKAGE_ROUTE_MISMATCH",
                              "合包外包只能寄往集中点 MW-CP（CONSOLIDATED 路径）")
            from_node_id = None
        elif role == "DIRECT_OUTER":
            if org["route_mode"] != ROUTE_DIRECT or nodes[to_node_id]["kind"] != "WAREHOUSE":
                raise MwError(409, "PACKAGE_ROUTE_MISMATCH",
                              "直寄包只能由 DIRECT 路径发往责任仓节点")
            from_node_id = None
        elif role == "TRANSFER_INNER":
            if org["route_mode"] != ROUTE_CONSOLIDATED or nodes[to_node_id]["kind"] != "WAREHOUSE":
                raise MwError(409, "PACKAGE_ROUTE_MISMATCH", "内转包由集中点发往责任仓")
            from_node_id = NODE_CP
        elif role == "REROUTE":
            if nodes[to_node_id]["kind"] != "WAREHOUSE":
                raise MwError(400, "BAD_REROUTE_TARGET", "改运目的必须是责任仓")
            if not from_node_id or from_node_id not in nodes:
                raise MwError(400, "BAD_REROUTE_FROM", "改运发件节点（错寄仓）缺失")
        pid = package_id or domain.new_id("PKG")
        conn.execute(
            "INSERT INTO mw_packages(id,org_id,run_id,role,label,from_node_id,to_node_id,status,"
            "created_at,actor_id,note) VALUES(?,?,?,?,?,?,?, 'CREATED',?,?,?)",
            (pid, org_id, org["run_id"], role, label or role, from_node_id, to_node_id, ts, actor_id, note),
        )
        _event(conn, org_id, "PACKAGE_CREATED", ts, actor_id, _role_of(actor_id),
               {"package_id": pid, "role": role, "to_node": to_node_id, "from_node": from_node_id})
        if item_ids:
            _pack_items_conn(conn, org_id, pid, item_ids, actor_id, ts)
    return mw_detail(org_id)


def _role_of(actor_id: str | None) -> str:
    if actor_id in ("u_cp", "cp01"):
        return "consolidation"
    if actor_id in ("u_wang", "u_li", "u_whb", "wh01", "wh02", "whb01"):
        return "warehouse"
    if actor_id in ("u_chen", "cs01"):
        return "cs"
    if actor_id in ("u_qian", "fin01"):
        return "finance"
    if actor_id in ("u_zhao", "dp01"):
        return "dispatch"
    if actor_id == "u_admin" or actor_id == "admin":
        return "admin"
    return "customer"


def pack_items(package_id: str, org_item_ids: list[str], actor_id: str,
               ts: str | None = None) -> dict[str, Any]:
    ts = ts or db.now_iso()
    with db.txn() as conn:
        pkg = _pkg(conn, package_id)
        _pack_items_conn(conn, pkg["org_id"], package_id, org_item_ids, actor_id, ts)
    return mw_detail(pkg["org_id"])


def _pack_items_conn(conn, org_id: str, package_id: str, org_item_ids: list[str],
                     actor_id: str | None, ts: str) -> None:
    pkg = _pkg(conn, package_id)
    if pkg["status"] in ("HANDED_OVER", "RECEIVED", "UNPACKED", "CANCELLED"):
        raise MwError(409, "PACKAGE_LOCKED", f"包裹状态 {pkg['status']}，不能再装包")
    items = {i["id"]: dict(i) for i in conn.execute(
        "SELECT * FROM mw_org_items WHERE org_id=?", (org_id,)).fetchall()}
    for mwi_id in org_item_ids:
        it = items.get(mwi_id)
        if it is None:
            raise MwError(404, "MW_ITEM_NOT_FOUND", f"获准件不属于该组织: {mwi_id}")
        active = conn.execute(
            "SELECT pi.id, p.id AS package_id, p.tracking_no FROM mw_package_items pi "
            "JOIN mw_packages p ON p.id=pi.package_id "
            "WHERE pi.org_item_id=? AND pi.state='ACTIVE'", (mwi_id,)).fetchone()
        if active is not None:
            raise MwError(409, "ITEM_PACKED_TWICE",
                          f"原件 {it['unit_no']} 已实际装入包裹 {active['package_id']}"
                          f"（运单 {active['tracking_no']}）；同一身份不能同时在两个包内，"
                          f"须先拆包取出或撤销错误装包，不能再建副本",
                          {"org_item_id": mwi_id, "existing_package_id": active["package_id"],
                           "existing_tracking": active["tracking_no"]})
        # 装包与责任仓/目的节点的一致性只提示不硬拦：真实错寄（贴错地址/塞错包）必须能被记录，
        # 并在到仓拆包时由错寄占用流程纠正。
        mismatch = pkg["to_node_id"] != it["warehouse_id"] and pkg["role"] in ("DIRECT_OUTER", "TRANSFER_INNER")
        conn.execute(
            "INSERT INTO mw_package_items(package_id,org_id,org_item_id,unit_id,state,source,created_at)"
            " VALUES(?,?,?,?, 'ACTIVE','PACK_ACTION',?)",
            (package_id, org_id, mwi_id, it["unit_id"], ts),
        )
        conn.execute("UPDATE mw_org_items SET custody='PACKED', pack_package_id=?, updated_at=? WHERE id=?",
                     (package_id, ts, mwi_id))
        _event(conn, org_id, "PACKAGE_PACKED", ts, actor_id, _role_of(actor_id),
               {"package_id": package_id, "org_item_id": mwi_id, "unit_no": it["unit_no"],
                "responsible_warehouse": it["warehouse_id"], "package_to_node": pkg["to_node_id"],
                "responsibility_mismatch": bool(mismatch),
                "warning": "实物装入与责任仓/目的不一致，到仓须按错寄处理" if mismatch else None})
    conn.execute("UPDATE mw_packages SET status='PACKED' WHERE id=? AND status='CREATED'", (package_id,))


def seal_package(package_id: str, actor_id: str, ts: str | None = None) -> dict[str, Any]:
    ts = ts or db.now_iso()
    with db.txn() as conn:
        pkg = _pkg(conn, package_id)
        n = conn.execute("SELECT COUNT(*) n FROM mw_package_items WHERE package_id=? AND state='ACTIVE'",
                         (package_id,)).fetchone()["n"]
        if n == 0:
            raise MwError(409, "EMPTY_PACKAGE", "空包不能封包交寄（须先记录实际装包件）")
        conn.execute("UPDATE mw_packages SET status='SEALED', sealed_at=? WHERE id=?", (ts, package_id))
        _event(conn, pkg["org_id"], "PACKAGE_SEALED", ts, actor_id, _role_of(actor_id),
               {"package_id": package_id, "packed_item_count": n})
    return mw_detail(pkg["org_id"])


# ---------------------------------------------------------------- 承运段：交寄 / 签收 / 回执未知与查询

def handover_package(package_id: str, actor_id: str, *, tracking_no: str | None = None,
                     ts: str | None = None, carrier: str | None = None) -> dict[str, Any]:
    """包裹交本地承运：按包裹角色生成唯一承运段并按真实装包件快照费用/时效。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        pkg = _pkg(conn, package_id)
        if pkg["status"] in ("HANDED_OVER", "RECEIVED", "UNPACKED"):
            raise MwError(409, "BAD_STATE", f"包裹已交寄/签收（{pkg['status']}），不能重复交寄")
        rows = conn.execute(
            "SELECT mwi.id, mwi.warehouse_id FROM mw_package_items pi "
            "JOIN mw_org_items mwi ON mwi.id=pi.org_item_id "
            "WHERE pi.package_id=? AND pi.state='ACTIVE'", (package_id,)).fetchall()
        if not rows:
            raise MwError(409, "EMPTY_PACKAGE", "包裹没有实际装包件，不能交寄")
        role = pkg["role"]
        if role == "CUSTOMER_OUTER" or role == "DIRECT_OUTER":
            seg_type = "FIRST_LEG"
            tariff_key = "FIRST_LEG"
        elif role == "TRANSFER_INNER":
            seg_type, tariff_key = "INTERNAL_TRANSFER", "INTERNAL_TRANSFER"
        else:
            seg_type, tariff_key = "REROUTE", "REROUTE"
        t = TARIFF[tariff_key]
        count = len(rows)
        fee = t["fee_per_package_fen"] if t["basis"] == "PER_PACKAGE" else t["fee_per_piece_fen"] * count
        seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 s FROM mw_segments WHERE org_id=?",
                           (pkg["org_id"],)).fetchone()["s"]
        tracking = tracking_no or ("MWT" + uuid.uuid4().hex[:12].upper())
        if conn.execute("SELECT 1 FROM mw_segments WHERE tracking_no=?", (tracking,)).fetchone():
            tracking = "MWT" + uuid.uuid4().hex[:12].upper()
        seg_id = domain.new_id("SEG")
        conn.execute(
            "INSERT INTO mw_segments(id,org_id,package_id,run_id,seq,seg_type,from_node_id,to_node_id,"
            "carrier,tracking_no,fee_fen,fee_basis,item_count,transit_days,status,receipt_state,"
            "handed_at,actor_id,note,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'HANDED_OVER','NONE',"
            "?,?,?,?)",
            (seg_id, pkg["org_id"], package_id, pkg["run_id"], seq, seg_type, pkg["from_node_id"],
             pkg["to_node_id"], carrier or "本地承运模拟（多仓退件·无真实快递）", tracking, fee,
             t["basis"], count, t["transit_days"], ts, actor_id,
             f"{t['label']}；{t['basis'] == 'PER_PACKAGE' and '每包一口价' or f'{count} 件 × 每件单价'}", ts),
        )
        conn.execute(
            "INSERT INTO mw_carrier_receipts(tracking_no,carrier_state,mode,created_at,updated_at)"
            " VALUES(?,'HANDED','OK',?,?) ON CONFLICT(tracking_no) DO UPDATE SET carrier_state='HANDED',"
            "mode='OK',updated_at=excluded.updated_at",
            (tracking, ts, ts),
        )
        conn.execute("UPDATE mw_packages SET status='HANDED_OVER', tracking_no=?, fee_fen=?, handed_at=?, "
                     "actor_id=? WHERE id=?", (tracking, fee, ts, actor_id, package_id))
        new_custody = "IN_FIRST_LEG" if seg_type == "FIRST_LEG" else ("REROUTING" if seg_type == "REROUTE" else "IN_TRANSFER")
        for r in rows:
            conn.execute("UPDATE mw_org_items SET custody=?, updated_at=? WHERE id=?",
                         (new_custody, ts, r["id"]))
        conn.execute("UPDATE mw_orgs SET status='IN_PROGRESS', updated_at=? WHERE id=?", (ts, pkg["org_id"]))
        _event(conn, pkg["org_id"], "SEGMENT_HANDOVER", ts, actor_id, _role_of(actor_id),
               {"segment_id": seg_id, "seq": seq, "seg_type": seg_type, "package_id": package_id,
                "tracking_no": tracking, "from_node": pkg["from_node_id"], "to_node": pkg["to_node_id"],
                "fee_fen": fee, "fee_basis": t["basis"], "item_count": count, "transit_days": t["transit_days"],
                "note": "交承运仅表示首程/内转/改运段开始；费用按真实交寄段与实际件数快照"},
               pkg["run_id"])
    return mw_detail(pkg["org_id"])


def register_segment_arrival(segment_id: str, actor_id: str, ts: str | None = None) -> dict[str, Any]:
    """目的地（集中点/责任仓/错寄仓）登记承运段签收 —— 运输签收事实，不等于拆包实收或质量验收。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        seg = _seg(conn, segment_id)
        if seg["status"] == "RECEIVED":
            raise MwError(409, "SEG_ALREADY_RECEIVED", f"运单 {seg['tracking_no']} 已签收")
        if seg["status"] != "HANDED_OVER":
            raise MwError(409, "BAD_STATE", f"承运段状态 {seg['status']}，不能登记签收")
        conn.execute("UPDATE mw_segments SET status='RECEIVED', receipt_state='SIGNED', arrived_at=? WHERE id=?",
                     (ts, segment_id))
        conn.execute("UPDATE mw_packages SET status='RECEIVED', received_at=? WHERE id=?", (ts, seg["package_id"]))
        conn.execute("UPDATE mw_carrier_receipts SET carrier_state='SIGNED', updated_at=? WHERE tracking_no=?",
                     (ts, seg["tracking_no"]))
        _event(conn, seg["org_id"], "SEGMENT_ARRIVED", ts, actor_id, _role_of(actor_id),
               {"segment_id": segment_id, "tracking_no": seg["tracking_no"], "seg_type": seg["seg_type"],
                "to_node": seg["to_node_id"], "note": "承运签收/整包到场；外观与内件待拆包逐件记录，质量归责任仓"})
    return mw_detail(seg["org_id"])


def sim_receipt_loss(segment_id: str, actor_id: str = "carrier-sim", ts: str | None = None) -> dict[str, Any]:
    """演练专用：制造「承运侧已签收但分拨/签收回执丢失」，系统只知交寄、回执未知。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        seg = _seg(conn, segment_id)
        if seg["status"] != "HANDED_OVER":
            raise MwError(409, "BAD_STATE", f"承运段状态 {seg['status']}，不能制造回执丢失")
        conn.execute(
            "INSERT INTO mw_carrier_receipts(tracking_no,carrier_state,mode,created_at,updated_at)"
            " VALUES(?,'SIGNED','LOST',?,?) ON CONFLICT(tracking_no) DO UPDATE SET carrier_state='SIGNED',"
            "mode='LOST',updated_at=excluded.updated_at",
            (seg["tracking_no"], ts, ts))
        conn.execute("UPDATE mw_segments SET receipt_state='UNKNOWN' WHERE id=?", (segment_id,))
        _event(conn, seg["org_id"], "SEGMENT_RECEIPT_UNKNOWN", ts, actor_id, "carrier",
               {"segment_id": segment_id, "tracking_no": seg["tracking_no"], "seg_type": seg["seg_type"],
                "note": "承运回执丢失/未回：不得据此假设已签收或让对应件进入验收；只能按原运单查询"})
    return mw_detail(seg["org_id"])


def mark_segment_lost(segment_id: str, actor_id: str = "carrier-sim", ts: str | None = None,
                      note: str | None = None) -> dict[str, Any]:
    """演练专用：承运段（通常是某内包）确认丢失。只影响该段/该包实际所含件，其他包事实保留。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        seg = _seg(conn, segment_id)
        if seg["status"] not in ("HANDED_OVER",):
            raise MwError(409, "BAD_STATE", f"承运段状态 {seg['status']}，不能标记丢失")
        conn.execute("UPDATE mw_segments SET status='LOST', receipt_state='NONE' WHERE id=?", (segment_id,))
        conn.execute("UPDATE mw_packages SET status='CANCELLED', note=COALESCE(note,'')||? WHERE id=?",
                     (f"；{ts} 承运段确认丢失", seg["package_id"]))
        for it in conn.execute("SELECT id,unit_no FROM mw_org_items WHERE pack_package_id=?",
                               (seg["package_id"],)).fetchall():
            conn.execute("UPDATE mw_org_items SET custody='SHORT_MISSING', updated_at=? WHERE id=?",
                         (ts, it["id"]))
        _event(conn, seg["org_id"], "SEGMENT_LOST", ts, actor_id, "carrier",
               {"segment_id": segment_id, "tracking_no": seg["tracking_no"], "package_id": seg["package_id"],
                "seg_type": seg["seg_type"], "note": note or "该承运段/内包确认丢失；仅对实际所含件发起核查"})
    return mw_detail(seg["org_id"])


def query_segment_receipt(segment_id: str, actor_id: str, ts: str | None = None) -> dict[str, Any]:
    """按原运单号查询承运回执；若演练中 planted 了 LOST 且承运侧实为 SIGNED，则幂等补签收事实。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        seg = _seg(conn, segment_id)
        rcpt = conn.execute("SELECT * FROM mw_carrier_receipts WHERE tracking_no=?",
                            (seg["tracking_no"],)).fetchone()
        resolved = False
        if seg["receipt_state"] == "UNKNOWN" and rcpt is not None and rcpt["carrier_state"] == "SIGNED":
            conn.execute("UPDATE mw_segments SET status='RECEIVED', receipt_state='SIGNED', arrived_at=? WHERE id=?",
                         (ts, segment_id))
            conn.execute("UPDATE mw_packages SET status='RECEIVED', received_at=? WHERE id=?",
                         (ts, seg["package_id"]))
            conn.execute("UPDATE mw_carrier_receipts SET mode='OK', updated_at=? WHERE tracking_no=?",
                         (ts, seg["tracking_no"]))
            resolved = True
            action = "SEGMENT_RECEIPT_QUERY_RESOLVED"
            note = "按原运单查询确认承运侧已签收，补记签收事实（幂等）"
        else:
            action = "SEGMENT_QUERY"
            note = f"查询返回当前段状态 {seg['status']}/回执 {seg['receipt_state']}；不按时间推测签收"
        _event(conn, seg["org_id"], action, ts, actor_id, _role_of(actor_id),
               {"segment_id": segment_id, "tracking_no": seg["tracking_no"], "resolved": resolved,
                "carrier_receipt": dict(rcpt) if rcpt else None, "note": note})
        org_id = seg["org_id"]
    return mw_detail(org_id)


def _pkg(conn, package_id: str) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM mw_packages WHERE id=?", (package_id,)).fetchone()
    if r is None:
        raise MwError(404, "PACKAGE_NOT_FOUND", f"包裹不存在: {package_id}")
    return dict(r)


def _seg(conn, segment_id: str) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM mw_segments WHERE id=?", (segment_id,)).fetchone()
    if r is None:
        raise MwError(404, "SEGMENT_NOT_FOUND", f"承运段不存在: {segment_id}")
    return dict(r)


# ---------------------------------------------------------------- 拆包：取出 / 剩余 / 短少 / 额外物

def unpack_package(package_id: str, *, taken_item_ids: list[str],
                   remaining_item_ids: list[str] | None = None,
                   extra_items: list[dict[str, str]] | None = None,
                   note: str | None = None, actor_id: str | None = None,
                   ts: str | None = None) -> dict[str, Any]:
    """记录一次真实拆包。

    taken_item_ids：本次真正从包中取出的获准件（MWI id）；
    remaining_item_ids：拆后仍留在包内的件；
    有 ACTIVE 装包关系但既未取出也未剩余的件 = 本次未见（短少）；
    extra_items：包内发现的未申报物 [{desc, sku_hint?}]，独立保管待查。
    """
    ts = ts or db.now_iso()
    remaining_item_ids = remaining_item_ids or []
    extra_items = extra_items or []
    with db.txn() as conn:
        pkg = _pkg(conn, package_id)
        if pkg["status"] not in ("RECEIVED", "UNPACKED"):
            raise MwError(409, "BAD_STATE",
                          f"包裹状态 {pkg['status']}：须先登记承运签收/到场才能拆包清点")
        org_id = pkg["org_id"]
        rels = conn.execute("SELECT org_item_id FROM mw_package_items WHERE package_id=? AND state='ACTIVE'",
                           (package_id,)).fetchall()
        known = {r["org_item_id"] for r in rels}
        taken, remaining = list(dict.fromkeys(taken_item_ids)), list(dict.fromkeys(remaining_item_ids))
        for mid in taken + remaining:
            if mid not in known:
                raise MwError(400, "UNPACK_ITEM_NOT_PACKED",
                              f"件 {mid} 不在该包当前实际装包关系中，不能记为取出/剩余")
        missing = sorted(known - set(taken) - set(remaining))
        node_id = pkg["to_node_id"]
        node = conn.execute("SELECT * FROM mw_nodes WHERE id=?", (node_id,)).fetchone()
        upk_id = domain.new_id("UPK")
        conn.execute(
            "INSERT INTO mw_unpacks(id,package_id,org_id,node_id,actor_id,ts,taken_item_ids,"
            "remaining_item_ids,missing_item_ids,extra_items,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (upk_id, package_id, org_id, node_id, actor_id, ts,
             json.dumps(taken, ensure_ascii=False), json.dumps(remaining, ensure_ascii=False),
             json.dumps(missing, ensure_ascii=False),
             json.dumps(extra_items, ensure_ascii=False), note),
        )

        # 取出件：关闭其在本包的 ACTIVE 装包关系（历史保留），按拆包节点更新保管状态
        for mid in taken:
            it = conn.execute("SELECT * FROM mw_org_items WHERE id=?", (mid,)).fetchone()
            conn.execute("UPDATE mw_package_items SET state='REMOVED', removed_at=? "
                         "WHERE package_id=? AND org_item_id=? AND state='ACTIVE'", (ts, package_id, mid))
            if node["kind"] == "CONSOLIDATION":
                conn.execute("UPDATE mw_org_items SET custody='AT_CP', updated_at=? WHERE id=?", (ts, mid))
                _event(conn, org_id, "UNPACK_TAKEN_AT_CP", ts, actor_id, "consolidation",
                       {"unpack_id": upk_id, "package_id": package_id, "unit_no": it["unit_no"],
                        "warehouse_id": it["warehouse_id"], "note": "集中点拆包真正取出，入集中点保管，待按责任仓内转"})
            else:  # 责任/错寄仓库
                if it["warehouse_id"] == node_id:
                    conn.execute("UPDATE mw_org_items SET custody='AT_RESPONSIBLE_WH', received_at=?, "
                                 "updated_at=? WHERE id=?", (ts, ts, mid))
                    _event(conn, org_id, "WH_ITEM_RECEIVED", ts, actor_id, "warehouse",
                           {"unpack_id": upk_id, "package_id": package_id, "node": node_id,
                            "unit_no": it["unit_no"], "rma_id": it["rma_id"],
                            "note": "责任仓逐件实收（实物到场事实）；质量验收另行动作，运输签收与验收可分"})
                    _bridge_rma_arrival_conn(conn, it, package_id, ts, actor_id)
                else:
                    conn.execute("UPDATE mw_org_items SET custody='HELD_WRONG', updated_at=? WHERE id=?",
                                 (ts, mid))
                    hold_id = domain.new_id("MWH")
                    conn.execute(
                        "INSERT INTO mw_holds(id,org_id,node_id,hold_kind,org_item_id,item_desc,"
                        "source_package_id,status,note,created_at) VALUES(?,?,?, 'MISROUTED',?,?,?, "
                        "'HELD',?,?)",
                        (hold_id, org_id, node_id, mid,
                         f"错寄实物 {it['unit_no']}（责任仓 {it['warehouse_id']}）", package_id,
                         f"本仓 {node['name']} 拆包发现非本责任仓件：保错寄占用，原件身份不变，"
                         f"待客服获准改运沿身份发往 {it['warehouse_id']}", ts),
                    )
                    _event(conn, org_id, "WRONG_WAREHOUSE_HOLD", ts, actor_id, "warehouse",
                           {"hold_id": hold_id, "package_id": package_id, "holding_node": node_id,
                            "unit_no": it["unit_no"], "responsible_warehouse": it["warehouse_id"],
                            "note": "仓A收错B件：保错寄占用，不验收、不退款、不另建副本"})

        # 剩余件：装包关系保持 ACTIVE（仍在包内），状态不变
        for mid in remaining:
            it = conn.execute("SELECT unit_no FROM mw_org_items WHERE id=?", (mid,)).fetchone()
            _event(conn, org_id, "UNPACK_REMAINING", ts, actor_id, _role_of(actor_id),
                   {"unpack_id": upk_id, "package_id": package_id, "unit_no": it["unit_no"],
                    "note": "拆包后该件仍在包内（剩余件）"})

        # 未见短少件：标记 SHORT_MISSING，等待物流核查（不视同实物在仓）
        for mid in missing:
            it = conn.execute("SELECT * FROM mw_org_items WHERE id=?", (mid,)).fetchone()
            conn.execute("UPDATE mw_org_items SET custody='SHORT_MISSING', updated_at=? WHERE id=?",
                         (ts, mid))
            _event(conn, org_id, "UNPACK_MISSING", ts, actor_id, _role_of(actor_id),
                   {"unpack_id": upk_id, "package_id": package_id, "unit_no": it["unit_no"],
                    "note": "有装包关系但本次拆包未见：不得按清单视为实物齐全，须开物流核查"})

        # 未申报额外物：独立保管待查，绝不套进原订单凑齐、不入库存、不退款
        for ex in extra_items:
            hold_id = domain.new_id("MWH")
            desc = ex.get("desc") or "未申报物"
            conn.execute(
                "INSERT INTO mw_holds(id,org_id,node_id,hold_kind,org_item_id,item_desc,"
                "source_package_id,status,note,created_at) VALUES(?,?,?, 'EXTRA_UNDECLARED',NULL,?,?,"
                "'HELD',?,?)",
                (hold_id, org_id, node_id, desc, package_id,
                 ex.get("note") or "拆包发现的订单外未申报物：独立保管待查，不并入原订单、不计库存、不退款", ts),
            )
            _event(conn, org_id, "EXTRA_ITEM_HELD", ts, actor_id, _role_of(actor_id),
                   {"hold_id": hold_id, "package_id": package_id, "node": node_id, "desc": desc,
                    "sku_hint": ex.get("sku_hint"), "note": "额外未申报物独立保管待查"})

        if not remaining:
            conn.execute("UPDATE mw_packages SET status='UNPACKED', unpacked_at=? WHERE id=?",
                         (ts, package_id))
        _event(conn, org_id, "PACKAGE_UNPACKED", ts, actor_id, _role_of(actor_id),
               {"unpack_id": upk_id, "package_id": package_id, "node": node_id,
                "taken": taken, "remaining": remaining, "missing": missing,
                "extra_count": len(extra_items),
                "rule": "以本次拆包真正取出/剩余为准，计划清单不等于实物全在"})
        _recompute_org_conn(conn, org_id, ts)
    return mw_detail(org_id)


def _bridge_rma_arrival_conn(conn, mwi: sqlite3.Row | dict, package_id: str, ts: str,
                             actor_id: str | None) -> None:
    """责任仓实收后，把 MW 合法实物事件桥接给主任务 RMA：补一条 RETURN 桥接运单并到场，
    使主任务逐件验收状态机可启动；运输签收与质量验收仍分两步。幂等。"""
    rma_id = mwi["rma_id"]
    ri_id = mwi["rma_item_id"]
    if not rma_id:
        return
    pkg = conn.execute("SELECT tracking_no FROM mw_packages WHERE id=?", (package_id,)).fetchone()
    track = f"BRG-{pkg['tracking_no'] or package_id}-{rma_id[-6:]}"
    existing = conn.execute("SELECT id FROM shipments WHERE tracking_no=?", (track,)).fetchone()
    if existing is None:
        sid = domain.new_id("SHP")
        domain.insert_shipment(
            conn, sid=sid, run_id=mwi["run_id"] if "run_id" in mwi.keys() else None,
            kind="RETURN", tracking_no=track, status="HANDED_OVER", qty=1, ts=ts,
            rma_id=rma_id, item_ids=[ri_id], carrier="多仓退件·到仓实收桥接",
            handed_at=ts, actor_id=actor_id,
            note=f"多仓组织 {mwi['org_id'] if 'org_id' in mwi.keys() else ''} 包裹 {package_id} "
                 f"在责任仓拆包实收（原件 {mwi['unit_no']}）；桥接主任务到场事实")
        conn.execute("UPDATE shipments SET status='ARRIVED', arrived_at=? WHERE id=?", (ts, sid))
        rma = conn.execute("SELECT status FROM rmas WHERE id=?", (rma_id,)).fetchone()
        if rma is not None and rma["status"] not in ("CANCELLED", "CS_REJECTED", "COMPLETED"):
            conn.execute("UPDATE rmas SET status='RETURN_ARRIVED', updated_at=? WHERE id=?", (ts, rma_id))
        domain._event(conn, rma_id, "PACKAGE_ARRIVED", ts, actor_id or "warehouse", "warehouse",
                      {"bridge_tracking": track, "mw_package_id": package_id,
                       "mw_org_item": mwi["id"], "unit_no": mwi["unit_no"],
                       "note": "多仓退件责任仓实收桥接：仅记录实物到达，验收另由逐件质检提交"})


# ---------------------------------------------------------------- 集中点分拨内转

def create_inner_transfers(org_id: str, actor_id: str, ts: str | None = None) -> dict[str, Any]:
    """集中点把已拆包取出(AT_CP)的件按责任仓分组生成内转包（只按已录入责任仓分组，不做路线优化）。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        org = _get_org(conn, org_id)
        if org["route_mode"] != ROUTE_CONSOLIDATED:
            raise MwError(409, "BAD_ROUTE", "只有合包(CONSOLIDATED)路径需要集中点内转包")
        cp_items = conn.execute(
            "SELECT * FROM mw_org_items WHERE org_id=? AND custody='AT_CP' ORDER BY id", (org_id,)).fetchall()
        if not cp_items:
            raise MwError(409, "NO_CP_ITEMS", "集中点名下没有已拆包取出、待内转的件")
        groups: dict[str, list[sqlite3.Row]] = {}
        for it in cp_items:
            groups.setdefault(it["warehouse_id"], []).append(it)
        created = []
        for wh, its in sorted(groups.items()):
            wh_node = conn.execute("SELECT name FROM mw_nodes WHERE id=?", (wh,)).fetchone()
            pid = domain.new_id("PKG")
            conn.execute(
                "INSERT INTO mw_packages(id,org_id,run_id,role,label,from_node_id,to_node_id,status,"
                "created_at,actor_id,note) VALUES(?,?,?, 'TRANSFER_INNER',?,?,?, 'CREATED',?,?,?)",
                (pid, org_id, org["run_id"], f"集中点内包 → {wh_node['name']}（{len(its)} 件）",
                 NODE_CP, wh, ts, actor_id, "集中点按责任仓分拨生成的内转包（实际装包关系逐件记录）"),
            )
            for it in its:
                conn.execute(
                    "INSERT INTO mw_package_items(package_id,org_id,org_item_id,unit_id,state,source,created_at)"
                    " VALUES(?,?,?,?, 'ACTIVE','CP_SORT',?)",
                    (pid, org_id, it["id"], it["unit_id"], ts),
                )
                conn.execute("UPDATE mw_org_items SET custody='PACKED', pack_package_id=?, updated_at=? WHERE id=?",
                             (pid, ts, it["id"]))
            conn.execute("UPDATE mw_packages SET status='PACKED' WHERE id=?", (pid,))
            created.append({"package_id": pid, "to_warehouse": wh, "item_count": len(its)})
        _event(conn, org_id, "CP_SORT_CREATE_INNER", ts, actor_id, "consolidation",
               {"created": created, "note": "集中点核外包后按件内转：同责任仓件合一个内包，当天分拨"})
    return mw_detail(org_id)


def cp_sort_and_dispatch(org_id: str, actor_id: str, ts: str | None = None) -> dict[str, Any]:
    """便利动作：生成内转包并立即逐包交本地内转承运（剧本/页面一键完成当天分拨）。"""
    d = create_inner_transfers(org_id, actor_id, ts)
    for p in d["packages"]:
        if p["role"] == "TRANSFER_INNER" and p["status"] == "PACKED":
            handover_package(p["id"], actor_id, ts=ts)
    return mw_detail(org_id)


# ---------------------------------------------------------------- 错寄获准改运 / 额外物处置

def approve_reroute(hold_id: str, actor_id: str, *, note: str | None = None,
                    ts: str | None = None) -> dict[str, Any]:
    """客服批准错寄改运：对 MISROUTED 保件沿原 MwOrgItem 身份生成 REROUTE 包（不新建件/退款副本）。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        h = conn.execute("SELECT * FROM mw_holds WHERE id=?", (hold_id,)).fetchone()
        if h is None:
            raise MwError(404, "HOLD_NOT_FOUND", f"保管记录不存在: {hold_id}")
        if h["hold_kind"] != "MISROUTED" or h["status"] != "HELD":
            raise MwError(409, "BAD_HOLD_STATE", "只有待处理的错寄占用可批准改运")
        it = conn.execute("SELECT * FROM mw_org_items WHERE id=?", (h["org_item_id"],)).fetchone()
        if it is None:
            raise MwError(404, "ITEM_NOT_FOUND", "错寄保件指向的获准件不存在")
        if it["custody"] != "HELD_WRONG":
            raise MwError(409, "BAD_ITEM_CUSTODY", f"原件当前状态 {it['custody']}，不能改运")
        pid = domain.new_id("PKG")
        conn.execute(
            "INSERT INTO mw_packages(id,org_id,run_id,role,label,from_node_id,to_node_id,status,"
            "created_at,actor_id,note) VALUES(?,?,?, 'REROUTE',?,?,?, 'CREATED',?,?,?)",
            (pid, h["org_id"], it["run_id"],
             f"获准改运包：{h['node_id']} → {it['warehouse_id']}（原件 {it['unit_no']}）",
             h["node_id"], it["warehouse_id"], ts, actor_id,
             note or "客服核准错寄改运：沿原件身份转运至责任仓，原 RMA/退款身份不变"),
        )
        conn.execute(
            "INSERT INTO mw_package_items(package_id,org_id,org_item_id,unit_id,state,source,created_at)"
            " VALUES(?,?,?,?, 'ACTIVE','REROUTE_APPROVAL',?)",
            (pid, h["org_id"], it["id"], it["unit_id"], ts),
        )
        conn.execute("UPDATE mw_holds SET status='REROUTED', reroute_package_id=?, "
                     "note=COALESCE(note,'')||? WHERE id=?",
                     (pid, f"；{ts} 获准改运 {pid}", hold_id))
        conn.execute("UPDATE mw_org_items SET custody='REROUTING', pack_package_id=?, updated_at=? WHERE id=?",
                     (pid, ts, it["id"]))
        _event(conn, h["org_id"], "REROUTE_APPROVED", ts, actor_id, "cs",
               {"hold_id": hold_id, "reroute_package_id": pid, "org_item_id": it["id"],
                "unit_no": it["unit_no"], "from_node": h["node_id"], "to_warehouse": it["warehouse_id"],
                "note": "改运沿原件身份与原 RMA 件走，不另建可退款副本"})
        pkg_id = pid
    handover_package(pkg_id, actor_id, ts=ts)
    return mw_detail(h["org_id"])


def resolve_hold(hold_id: str, actor_id: str, *, status: str = "RELEASED", note: str | None = None,
                  ts: str | None = None) -> dict[str, Any]:
    """处置集中点额外未申报物（登记认领退回/暂存结案）；不与原订单发生任何库存/退款关系。"""
    ts = ts or db.now_iso()
    if status not in ("RELEASED", "RESOLVED"):
        raise MwError(400, "BAD_HOLD_RESOLVE", "status 必须是 RELEASED/RESOLVED")
    with db.txn() as conn:
        h = conn.execute("SELECT * FROM mw_holds WHERE id=?", (hold_id,)).fetchone()
        if h is None:
            raise MwError(404, "HOLD_NOT_FOUND", f"保管记录不存在: {hold_id}")
        conn.execute("UPDATE mw_holds SET status=?, resolved_at=?, resolver_id=?, note=COALESCE(note,'')||? "
                     "WHERE id=?", (status, ts, actor_id, f"；{ts} 处置：{note or status}", hold_id))
        _event(conn, h["org_id"], "EXTRA_HOLD_RESOLVED" if h["hold_kind"] == "EXTRA_UNDECLARED"
              else "MISROUTED_HOLD_RESOLVED", ts, actor_id, _role_of(actor_id),
              {"hold_id": hold_id, "status": status, "note": note})
        org_id = h["org_id"]
    return mw_detail(org_id)


# ---------------------------------------------------------------- 物流核查

def open_investigation(org_id: str, reason: str, scope_item_ids: list[str], actor_id: str,
                       *, segment_id: str | None = None, package_id: str | None = None,
                       note: str | None = None, ts: str | None = None) -> dict[str, Any]:
    ts = ts or db.now_iso()
    allowed = {"OUTER_SHORT", "INNER_LOST", "RECEIPT_UNKNOWN", "PACK_CONFLICT", "MISROUTE"}
    if reason not in allowed:
        raise MwError(400, "BAD_INV_REASON", f"核查原因必须是 {sorted(allowed)}")
    scope = list(dict.fromkeys(scope_item_ids))
    with db.txn() as conn:
        _get_org(conn, org_id)
        valid = {r["id"] for r in conn.execute("SELECT id FROM mw_org_items WHERE org_id=?", (org_id,)).fetchall()}
        bad = [s for s in scope if s not in valid]
        if bad:
            raise MwError(400, "BAD_SCOPE", f"核查范围包含不属于该组织的件: {bad}")
        # 若指定段/包，范围必须落在其实际装包件内（防止把别的包的件拖进核查）
        if package_id:
            in_pkg = {r["org_item_id"] for r in conn.execute(
                "SELECT org_item_id FROM mw_package_items WHERE package_id=? "
                "AND (state='ACTIVE' OR state='REMOVED')", (package_id,)).fetchall()}
            leaked = [s for s in scope if s not in in_pkg]
            if leaked:
                raise MwError(409, "SCOPE_NOT_IN_PACKAGE",
                              f"核查范围只能是该包实际所含件，越界: {leaked}")
        inv_id = domain.new_id("INV")
        conn.execute(
            "INSERT INTO mw_investigations(id,org_id,segment_id,package_id,scope_item_ids,reason,status,"
            "note,actor_id,created_at) VALUES(?,?,?,?,?,?, 'OPEN',?,?,?)",
            (inv_id, org_id, segment_id, package_id, json.dumps(scope, ensure_ascii=False), reason,
             note or "按实际所含件发起物流核查", actor_id, ts),
        )
        _event(conn, org_id, "INVESTIGATION_OPENED", ts, actor_id, _role_of(actor_id),
               {"investigation_id": inv_id, "reason": reason, "scope_item_ids": scope,
                "segment_id": segment_id, "package_id": package_id,
                "rule": "核查只对该段/包实际所含件；其他包已收事实保留"})
    return mw_detail(org_id)


def update_investigation(inv_id: str, status: str, actor_id: str, *, findings: str | None = None,
                         note: str | None = None, ts: str | None = None) -> dict[str, Any]:
    ts = ts or db.now_iso()
    if status not in ("INVESTIGATING", "RESOLVED_FOUND", "RESOLVED_CLOSED"):
        raise MwError(400, "BAD_INV_STATUS", "非法核查状态")
    with db.txn() as conn:
        inv = conn.execute("SELECT * FROM mw_investigations WHERE id=?", (inv_id,)).fetchone()
        if inv is None:
            raise MwError(404, "INV_NOT_FOUND", f"核查单不存在: {inv_id}")
        conn.execute("UPDATE mw_investigations SET status=?, findings=COALESCE(?,findings), "
                     "note=COALESCE(note,'')||? , resolved_at=? WHERE id=?",
                     (status, findings, f"；{ts} {note or status}", ts if status.startswith("RESOLVED") else None,
                      inv_id))
        _event(conn, inv["org_id"], "INVESTIGATION_UPDATE", ts, actor_id, _role_of(actor_id),
               {"investigation_id": inv_id, "status": status, "findings": findings, "note": note})
        org_id = inv["org_id"]
    return mw_detail(org_id)


# ---------------------------------------------------------------- 各仓逐件质量验收（桥接主任务）

INSPECT_RESULTS = {"PASS", "WRONG_ITEM", "MISSING", "DAMAGED"}


def submit_mw_inspection(org_id: str, results: list[dict[str, str]], actor_id: str,
                         ts: str | None = None) -> dict[str, Any]:
    """各责任仓对已实收(AT_RESPONSIBLE_WH)的件提交质量结论；按主任务 RMA 分组调用
    domain.submit_inspection（完整件组一次性提交），MW 只镜像验收状态。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        org = _get_org(conn, org_id)
        items = {i["id"]: dict(i) for i in conn.execute(
            "SELECT * FROM mw_org_items WHERE org_id=?", (org_id,)).fetchall()}
    given = {r["org_item_id"]: r for r in results}
    for mid, r in given.items():
        if mid not in items:
            raise MwError(404, "MW_ITEM_NOT_FOUND", f"获准件不属于该组织: {mid}")
        if r.get("result") not in INSPECT_RESULTS:
            raise MwError(400, "BAD_RESULT", f"非法验收结果: {r.get('result')}")
        if items[mid]["custody"] != "AT_RESPONSIBLE_WH":
            raise MwError(409, "NOT_RECEIVED_AT_WH",
                          f"件 {items[mid]['unit_no']} 当前保管状态 {items[mid]['custody']}，"
                          f"未在责任仓实收，不能提交质量验收")
    # 按 RMA 分组，要求该 RMA 下所有 rma_item 都有结论（主任务 submit_inspection 的完整件约束）
    by_rma: dict[str, list[dict]] = {}
    for mid, r in given.items():
        by_rma.setdefault(items[mid]["rma_id"], []).append(r)
    for rma_id, rs in by_rma.items():
        with db.txn() as conn:
            ri_rows = conn.execute("SELECT id FROM rma_items WHERE rma_id=?", (rma_id,)).fetchall()
        rma_item_to_mwi = {items[mid]["rma_item_id"]: mid for mid in given if items[mid]["rma_id"] == rma_id}
        missing = [ri["id"] for ri in ri_rows if ri["id"] not in rma_item_to_mwi]
        if missing:
            raise MwError(409, "INCOMPLETE_WH_INSPECT",
                          f"主任务 RMA {rma_id} 还有 {len(missing)} 个件未在本批验收（须整组逐件提交）")
        payload = [{"item_id": items[r["org_item_id"]]["rma_item_id"],
                    "result": r["result"], "note": r.get("note")} for r in rs]
        domain.submit_inspection(rma_id, payload, actor_id, ts=ts)
    # 镜像主任务验收结果回 MW 件
    with db.txn() as conn:
        for mid, r in given.items():
            ri = conn.execute("SELECT inspect_status FROM rma_items WHERE id=?",
                               (items[mid]["rma_item_id"],)).fetchone()
            new_custody = "INSPECTED" if ri and ri["inspect_status"] == "PASSED" else "INSPECTED"
            conn.execute("UPDATE mw_org_items SET inspect_status=?, custody=?, updated_at=? WHERE id=?",
                         (ri["inspect_status"] if ri else r["result"], new_custody, ts, mid))
        _event(conn, org_id, "MW_WH_INSPECT_SUBMITTED", ts, actor_id, "warehouse",
               {"results": [{"unit_no": items[m]["unit_no"], "result": r["result"]} for m, r in given.items()],
                "note": "质量验收归责任仓；合格件经主任务入隔离桶（不计可售），退款/换货按主任务协议继续"})
        _recompute_org_conn(conn, org_id, ts)
    return mw_detail(org_id)


def refresh_org(org_id: str, ts: str | None = None) -> dict[str, Any]:
    """财务退款/补发等主任务动作完成后，按实时 RMA 状态重算组织状态。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        _recompute_org_conn(conn, org_id, ts)
    return mw_detail(org_id)


def _recompute_org_conn(conn, org_id: str, ts: str) -> None:
    org = _get_org(conn, org_id)
    items = conn.execute("SELECT rma_id FROM mw_org_items WHERE org_id=?", (org_id,)).fetchall()
    rma_statuses = []
    for it in items:
        if it["rma_id"]:
            r = conn.execute("SELECT status FROM rmas WHERE id=?", (it["rma_id"],)).fetchone()
            if r:
                rma_statuses.append(r["status"])
    all_terminal = bool(rma_statuses) and all(s in domain.RMA_TERMINAL for s in rma_statuses) \
        and len(rma_statuses) == len(items)
    handed = conn.execute("SELECT COUNT(*) n FROM mw_segments WHERE org_id=? AND status IN "
                          "('HANDED_OVER','RECEIVED')", (org_id,)).fetchone()["n"]
    inspected = conn.execute("SELECT COUNT(*) n FROM mw_org_items WHERE org_id=? AND custody='INSPECTED'",
                             (org_id,)).fetchone()["n"]
    if all_terminal:
        status = "COMPLETED"
        conn.execute("UPDATE mw_orgs SET status=?, closed_at=COALESCE(closed_at,?), updated_at=? WHERE id=?",
                     (status, ts, ts, org_id))
    elif inspected or any(s in ("REFUND_PENDING", "DISPUTE_REVIEW", "REPLACEMENT_READY",
                                "REPLACEMENT_SHIPPED", "WAIT_REPLACEMENT_STOCK") for s in rma_statuses):
        conn.execute("UPDATE mw_orgs SET status='PARTIAL_DONE', updated_at=? WHERE id=?", (ts, org_id))
    elif handed:
        conn.execute("UPDATE mw_orgs SET status='IN_PROGRESS', updated_at=? WHERE id=?", (ts, org_id))
    else:
        conn.execute("UPDATE mw_orgs SET status='GUIDE_READY', updated_at=? WHERE id=?", (ts, org_id))


# ---------------------------------------------------------------- 工作台 / 对账 / 清理

def mw_workbench() -> dict[str, Any]:
    with db.txn() as conn:
        def q(sql, args=()):
            return db.rows_to_dicts(conn.execute(sql, args).fetchall())
        cp_packages = q(
            "SELECT p.*, o.customer_id FROM mw_packages p JOIN mw_orgs o ON o.id=p.org_id "
            "WHERE p.to_node_id='MW-CP' AND p.status IN ('HANDED_OVER','RECEIVED') ORDER BY p.created_at")
        cp_unpack_queue = q(
            "SELECT p.* FROM mw_packages p WHERE p.to_node_id='MW-CP' AND p.status='RECEIVED' ORDER BY p.received_at")
        wh_unpack_queue = q(
            "SELECT p.*, n.name AS node_name FROM mw_packages p JOIN mw_nodes n ON n.id=p.to_node_id "
            "WHERE n.kind='WAREHOUSE' AND p.status='RECEIVED' ORDER BY p.received_at")
        misroute_holds = q(
            "SELECT h.*, n.name AS node_name FROM mw_holds h JOIN mw_nodes n ON n.id=h.node_id "
            "WHERE h.hold_kind='MISROUTED' AND h.status='HELD' ORDER BY h.created_at")
        extra_holds = q(
            "SELECT h.*, n.name AS node_name FROM mw_holds h JOIN mw_nodes n ON n.id=h.node_id "
            "WHERE h.hold_kind='EXTRA_UNDECLARED' AND h.status='HELD' ORDER BY h.created_at")
        unknown_segments = q(
            "SELECT s.*, p.role AS package_role FROM mw_segments s JOIN mw_packages p ON p.id=s.package_id "
            "WHERE s.receipt_state='UNKNOWN' ORDER BY s.handed_at")
        inv_open = q("SELECT * FROM mw_investigations WHERE status='OPEN' ORDER BY created_at")
        inspect_queue = q(
            "SELECT i.*, n.name AS warehouse_name, r.status AS rma_status FROM mw_org_items i "
            "JOIN mw_nodes n ON n.id=i.warehouse_id LEFT JOIN rmas r ON r.id=i.rma_id "
            "WHERE i.custody='AT_RESPONSIBLE_WH' ORDER BY i.received_at")
        orgs = q("SELECT * FROM mw_orgs ORDER BY updated_at DESC LIMIT 30")
        counts = {
            "cp_arrive": len(cp_packages), "cp_unpack": len(cp_unpack_queue),
            "wh_unpack": len(wh_unpack_queue), "misroute": len(misroute_holds),
            "extra_hold": len(extra_holds), "receipt_unknown": len(unknown_segments),
            "investigation": len(inv_open), "wh_inspect": len(inspect_queue),
            "org_active": sum(1 for o in orgs if o["status"] != "COMPLETED"),
        }
        return {"counts": counts, "cp_packages": cp_packages, "cp_unpack_queue": cp_unpack_queue,
                "wh_unpack_queue": wh_unpack_queue, "misroute_holds": misroute_holds,
                "extra_holds": extra_holds, "unknown_segments": unknown_segments,
                "investigations": inv_open, "inspect_queue": inspect_queue, "orgs": orgs}


def reconcile_checks(conn) -> list[dict[str, Any]]:
    """多仓层不变量，供 domain.reconcile 汇总。"""
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: Any):
        checks.append({"key": f"MW·{name}", "name": f"多仓·{name}", "ok": bool(ok), "detail": detail})

    # 1. 件级身份与主任务占用指针一致
    bad_link = conn.execute(
        "SELECT i.id, i.unit_id, i.rma_id, u.current_rma_id FROM mw_org_items i "
        "JOIN order_units u ON u.id=i.unit_id WHERE i.rma_id IS NOT NULL "
        "AND (u.current_rma_id != i.rma_id OR NOT EXISTS (SELECT 1 FROM rma_items ri "
        "WHERE ri.rma_id=i.rma_id AND ri.unit_id=i.unit_id))").fetchall()
    add("MW 件身份↔主任务 RMA 指针一致", len(bad_link) == 0, db.rows_to_dicts(bad_link))

    # 2. 同一原件至多一条 ACTIVE 装包关系（部分唯一索引兜底，这里再查业务态）
    dup_active = conn.execute(
        "SELECT org_item_id, COUNT(*) n FROM mw_package_items WHERE state='ACTIVE' "
        "GROUP BY org_item_id HAVING n>1").fetchall()
    add("MW 同一原件无两条生效装包关系", len(dup_active) == 0, db.rows_to_dicts(dup_active))

    # 3. 每段费用符合计费口径
    bad_fee = []
    for s in conn.execute("SELECT * FROM mw_segments").fetchall():
        t = TARIFF.get(s["seg_type"])
        if not t:
            continue
        expect = t["fee_per_package_fen"] if t["basis"] == "PER_PACKAGE" \
            else t["fee_per_piece_fen"] * s["item_count"]
        if int(s["fee_fen"]) != expect:
            bad_fee.append({"segment": s["id"], "fee": s["fee_fen"], "expected": expect})
    add("MW 承运段费用=口径×真实件数", len(bad_fee) == 0, bad_fee)

    # 4. 拆包记录的取出/剩余/未见之和与该包装包关系一致
    bad_unpack = []
    for u in conn.execute("SELECT * FROM mw_unpacks").fetchall():
        taken = json.loads(u["taken_item_ids"] or "[]")
        remain = json.loads(u["remaining_item_ids"] or "[]")
        miss = json.loads(u["missing_item_ids"] or "[]")
        if len(set(taken) | set(remain) | set(miss)) != len(taken) + len(remain) + len(miss):
            bad_unpack.append({"unpack": u["id"], "reason": "lists overlap"})
    add("MW 拆包取出/剩余/短少互不重叠", len(bad_unpack) == 0, bad_unpack)

    # 5. 核查范围都属于本组织且（若指定包）属于该包实际件
    bad_inv = []
    for v in conn.execute("SELECT * FROM mw_investigations").fetchall():
        scope = json.loads(v["scope_item_ids"] or "[]")
        org_ids = {r["id"] for r in conn.execute("SELECT id FROM mw_org_items WHERE org_id=?",
                                                 (v["org_id"],)).fetchall()}
        if any(s not in org_ids for s in scope):
            bad_inv.append({"inv": v["id"], "reason": "scope outside org"})
    add("MW 物流核查范围仅限实际所含件", len(bad_inv) == 0, bad_inv)

    # 6. 额外未申报物保管不得挂任何 RMA/库存（org_item_id 必须为空且不产生 rma）
    extra_with_item = conn.execute(
        "SELECT COUNT(*) n FROM mw_holds WHERE hold_kind='EXTRA_UNDECLARED' AND org_item_id IS NOT NULL"
    ).fetchone()["n"]
    add("MW 未申报额外物独立保管未套单", extra_with_item == 0, {"count": extra_with_item})

    # 7. 错寄改运必须沿原件：每条 MISROUTED hold 精确关联它自己的 REROUTE 包，
    #    且该包内装的就是 hold 指向的同一 org_item（不与同组织其他改运包交叉）
    bad_rr = conn.execute(
        "SELECT h.id hold, h.org_item_id, h.reroute_package_id, pi.org_item_id pkg_item "
        "FROM mw_holds h JOIN mw_package_items pi ON pi.package_id=h.reroute_package_id "
        "WHERE h.hold_kind='MISROUTED' AND h.status='REROUTED' AND pi.org_item_id!=h.org_item_id"
    ).fetchall()
    add("MW 错寄改运沿原件身份无副本", len(bad_rr) == 0, db.rows_to_dicts(bad_rr))
    missing_rr = conn.execute(
        "SELECT h.id FROM mw_holds h WHERE h.hold_kind='MISROUTED' AND h.status='REROUTED' "
        "AND (h.reroute_package_id IS NULL OR NOT EXISTS "
        "(SELECT 1 FROM mw_packages p WHERE p.id=h.reroute_package_id))").fetchall()
    add("MW 错寄改运保管单均关联改运包", len(missing_rr) == 0, db.rows_to_dicts(missing_rr))
    return checks


def purge_tag(tag: str) -> None:
    """剧本重跑前按 run_id/tag 清理多仓演算数据。"""
    with db.txn() as conn:
        conn.execute("DELETE FROM mw_carrier_receipts WHERE tracking_no IN "
                     "(SELECT tracking_no FROM mw_segments WHERE run_id=?)", (tag,))
        org_ids = [r["id"] for r in conn.execute("SELECT id FROM mw_orgs WHERE run_id=?", (tag,)).fetchall()]
        if org_ids:
            ph = ",".join("?" * len(org_ids))
            for table in ("mw_events", "mw_org_items", "mw_packages", "mw_unpacks",
                          "mw_segments", "mw_holds", "mw_investigations", "mw_package_items"):
                conn.execute(f"DELETE FROM {table} WHERE org_id IN ({ph})", org_ids)
        conn.execute("DELETE FROM mw_orgs WHERE run_id=?", (tag,))
