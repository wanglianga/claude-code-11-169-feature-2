"""SQLite 数据层：连接、事务、Schema 与演示种子数据。

所有金额均以「整数分」存储；所有库存数量按 SKU（商品+规格的精确键）记账。
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.environ.get("AFTERSALES_DB", str(PROJECT_ROOT / "data" / "aftersales.db")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

CST = timezone(timedelta(hours=8))


def now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def iso_days_ago(days: int, hour: int = 10) -> str:
    return (datetime.now(CST) - timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


def hash_password(pw: str) -> str:
    return hashlib.sha256(("aftersales-demo-salt::" + pw).encode("utf-8")).hexdigest()


SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    note TEXT
);

-- SKU = 商品型号 + 规格 的精确键；同型号不同规格是不同 SKU，库存绝不混用
CREATE TABLE IF NOT EXISTS products (
    sku_key TEXT PRIMARY KEY,
    product_id TEXT NOT NULL,
    model TEXT NOT NULL,
    title TEXT NOT NULL,
    spec_name TEXT NOT NULL,
    list_price_fen INTEGER NOT NULL,
    stock_on_hand INTEGER NOT NULL DEFAULT 0,   -- 可售新件在库（含已预留部分）
    stock_reserved INTEGER NOT NULL DEFAULT 0,   -- 已形成承诺的换货替换预留（未出库）
    stock_quarantine INTEGER NOT NULL DEFAULT 0,  -- 退回合格件隔离保管桶（不可直接售）
    run_id TEXT DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    payer_user_id TEXT NOT NULL,                  -- 原付款人快照
    payment_no TEXT,
    status TEXT NOT NULL,                         -- WAIT_STOCK|PAID|DELIVERED|CANCELLED
    total_fen INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    paid_at TEXT,
    delivered_at TEXT,                            -- 未知交付日期时为 NULL（须补证，禁止用下单日替代）
    delivery_proof TEXT,
    run_id TEXT DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS order_lines (
    id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    product_title TEXT NOT NULL,
    model TEXT NOT NULL,
    spec_name TEXT NOT NULL,
    unit_price_fen INTEGER NOT NULL,             -- 整数分实付单价快照
    qty INTEGER NOT NULL,
    delivered_qty INTEGER NOT NULL DEFAULT 0,    -- 已交付量
    run_id TEXT DEFAULT 'seed'
);

-- 同一具体件（实物单件）；售后占用以 unit 为粒度
CREATE TABLE IF NOT EXISTS order_units (
    id TEXT PRIMARY KEY,
    line_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    unit_no TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DELIVERED',    -- DELIVERED|IN_RMA|RETURNED_QUARANTINE|PENDING_STOCK
    current_rma_id TEXT,
    run_id TEXT DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS rmas (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    customer_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    payer_user_id TEXT NOT NULL,
    type TEXT NOT NULL,                          -- RETURN_REFUND | EXCHANGE
    reason TEXT,
    status TEXT NOT NULL,
    cs_actor_id TEXT,
    cs_decided_at TEXT,
    cs_note TEXT,
    delivery_known INTEGER DEFAULT 1,
    proof_text TEXT,
    proof_submitted_at TEXT,
    commitment_protocol TEXT DEFAULT 'APPROVE_RESERVE_V1',
    customer_decision TEXT,                       -- WAIT_RESTOCK | SWITCH_REFUND
    decision_at TEXT,
    converted_to_refund INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancelled_at TEXT,
    cancel_actor_id TEXT,
    cancel_reason TEXT,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS rma_items (
    id TEXT PRIMARY KEY,
    rma_id TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    unit_no TEXT NOT NULL,
    unit_price_fen INTEGER NOT NULL,
    inspect_status TEXT NOT NULL DEFAULT 'PENDING', -- PENDING|PASSED|WRONG_ITEM|MISSING|DAMAGED
    inspect_note TEXT,
    discrepancy_note TEXT,
    inspect_actor_id TEXT,
    inspected_at TEXT,
    refund_eligible INTEGER NOT NULL DEFAULT 0,
    review_status TEXT NOT NULL DEFAULT 'NONE',   -- NONE|PENDING|CONFIRMED|OVERTURNED
    reviewer_id TEXT,
    reviewed_at TEXT,
    review_note TEXT,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS rma_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rma_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    actor_id TEXT,
    role TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS shipments (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    kind TEXT NOT NULL,                          -- RETURN | REPLACEMENT | SALE_DELIVERY
    rma_id TEXT,
    order_id TEXT,
    carrier TEXT NOT NULL DEFAULT '本地演练承运（无真实快递）',
    tracking_no TEXT UNIQUE,
    status TEXT NOT NULL,                        -- CREATED|HANDED_OVER|ARRIVED|DELIVERED|CANCELLED
    item_ids TEXT,                               -- JSON 数组
    qty INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    handed_at TEXT,
    arrived_at TEXT,
    delivered_at TEXT,
    actor_id TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS reservations (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    rma_id TEXT NOT NULL,
    rma_item_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,                        -- ACTIVE|WAITING|RELEASED|CONSUMED
    created_at TEXT NOT NULL,
    activated_at TEXT,
    released_at TEXT,
    consumed_at TEXT
);

CREATE TABLE IF NOT EXISTS stock_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    delta_on_hand INTEGER NOT NULL DEFAULT 0,
    delta_reserved INTEGER NOT NULL DEFAULT 0,
    delta_quarantine INTEGER NOT NULL DEFAULT 0,
    balance_on_hand INTEGER NOT NULL,
    balance_reserved INTEGER NOT NULL,
    balance_quarantine INTEGER NOT NULL,
    reason TEXT NOT NULL,
    ref_type TEXT,
    ref_id TEXT,
    actor_id TEXT,
    note TEXT,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS waitlist (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    sku_key TEXT NOT NULL,
    kind TEXT NOT NULL,                          -- EXCHANGE | SALE
    ref_id TEXT NOT NULL,                        -- reservation.id 或 order.id
    rma_id TEXT,
    qty INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,                        -- WAITING|ALLOCATED|CANCELLED
    created_at TEXT NOT NULL,
    allocated_at TEXT
);

CREATE TABLE IF NOT EXISTS refunds (
    id TEXT PRIMARY KEY,                        -- 退款号（支付结果未知时按此号查询）
    run_id TEXT,
    rma_id TEXT NOT NULL,
    adjustment_id TEXT,
    payer_user_id TEXT NOT NULL,                -- 始终退给原付款人
    amount_fen INTEGER NOT NULL,
    status TEXT NOT NULL,                       -- DRAFT|PAYING|SUCCESS|UNKNOWN|FAILED|CANCELLED
    idempotency_key TEXT UNIQUE NOT NULL,
    gateway_ref TEXT,
    pay_mode TEXT,
    created_at TEXT NOT NULL,
    submitted_at TEXT,
    paid_at TEXT,
    query_count INTEGER NOT NULL DEFAULT 0,
    last_query_at TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS money_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    direction TEXT NOT NULL,                    -- IN | OUT
    amount_fen INTEGER NOT NULL,
    kind TEXT NOT NULL,                         -- PURCHASE|REFUND|ADJUST_REFUND
    ref_type TEXT,
    ref_id TEXT,
    payer_user_id TEXT,
    actor_id TEXT,
    note TEXT,
    idempotency_key TEXT UNIQUE,
    run_id TEXT
);

-- 本地支付演练网关的「网关侧」交易记录：模拟回执丢失但网关已实际处理
CREATE TABLE IF NOT EXISTS sim_gateway_txn (
    ref_no TEXT PRIMARY KEY,
    amount_fen INTEGER NOT NULL,
    state TEXT NOT NULL,                        -- SUCCESS|FAILED|PENDING
    mode TEXT NOT NULL,                         -- SUCCESS|LOST|FAILED
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_cases (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    rma_id TEXT NOT NULL,
    rma_item_id TEXT NOT NULL,
    discrepancy_type TEXT NOT NULL,
    original_actor_id TEXT NOT NULL,            -- 原经办（复核人不得为同一人）
    status TEXT NOT NULL,                       -- PENDING|REVIEWED
    decision TEXT,                             -- CONFIRM|OVERTURN
    reviewer_id TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);

-- 获准调整：真实付款/出库/库存更正只能经由审批后的调整执行，不覆写历史
CREATE TABLE IF NOT EXISTS adjustments (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    kind TEXT NOT NULL,                         -- RESHELF|INVENTORY_CORRECTION|MONEY_ADJUST|MISCOUNT_BLOCKED_DEMO
    ref_type TEXT,
    ref_id TEXT,
    payload TEXT,                               -- JSON
    status TEXT NOT NULL,                       -- PROPOSED|APPROVED|REJECTED|EXECUTED|BLOCKED
    proposer_id TEXT,
    proposed_at TEXT,
    approver_id TEXT,
    approved_at TEXT,
    execute_actor_id TEXT,
    executed_at TEXT,
    note TEXT,
    result TEXT
);

-- ============================================================
-- 多仓退件组织 MULTI_WAREHOUSE_RETURN_V1
-- 一个订单的退回件分属多个责任仓：组织单(MWR) + 获准件(责任仓) +
-- 真实包裹(多对多装包关系) + 承运段(外包首程/集中点内转/获准改运) +
-- 拆包记录(本次取出/剩余/未见/额外物) + 保管与物流核查 + 跨段事件。
-- 商业验收/退款/换货预留仍走 rmas/rma_items/domain 主任务，MW 只把
-- 「对应商品的合法实物事件」桥接给主任务；运输签收与质量验收始终可分。
-- ============================================================
CREATE TABLE IF NOT EXISTS mw_nodes (
    id TEXT PRIMARY KEY,                          -- MW-CP | MW-WHA | MW-WHB
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,                           -- CONSOLIDATION | WAREHOUSE
    operator_user_id TEXT,                        -- 该节点默认经办账号
    city TEXT,
    address TEXT,
    tariff_first_fee_fen INTEGER NOT NULL DEFAULT 800,       -- 首程：每包 8 元
    tariff_first_days INTEGER NOT NULL DEFAULT 2,            -- 首程：2 日
    tariff_transfer_fee_per_piece_fen INTEGER NOT NULL DEFAULT 300, -- 内转/改运：每件 3 元
    tariff_transfer_days INTEGER NOT NULL DEFAULT 2,         -- 内转：2 日
    run_id TEXT DEFAULT 'mw-seed'
);

CREATE TABLE IF NOT EXISTS mw_orgs (
    id TEXT PRIMARY KEY,                          -- MWR-...
    run_id TEXT,
    customer_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    protocol TEXT NOT NULL DEFAULT 'MULTI_WAREHOUSE_RETURN_V1',
    route_mode TEXT NOT NULL,                     -- CONSOLIDATED(合包经集中点) | DIRECT(按责任仓直寄)
    status TEXT NOT NULL DEFAULT 'DRAFT',         -- DRAFT|GUIDE_READY|IN_PROGRESS|PARTIAL_DONE|COMPLETED
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS mw_org_items (
    id TEXT PRIMARY KEY,                          -- MWI-... 获准退回件（身份粒度=order_units 实物件）
    org_id TEXT NOT NULL,
    run_id TEXT,
    unit_id TEXT NOT NULL,                        -- order_units.id，贯穿装包/拆包/内转/验收的原件身份
    order_line_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    unit_no TEXT NOT NULL,
    unit_price_fen INTEGER NOT NULL,
    warehouse_id TEXT NOT NULL,                   -- 责任仓 mw_nodes.id（直接录入原订单行/获准件）
    resolution TEXT NOT NULL,                     -- RETURN_REFUND | EXCHANGE（走主任务对应协议）
    rma_id TEXT,                                  -- 按 责任仓+SKU+处理方式 分组创建的主任务售后单
    rma_item_id TEXT,
    custody TEXT NOT NULL DEFAULT 'CUSTOMER',
    -- CUSTOMER|PACKED|IN_FIRST_LEG|AT_CP|SHORT_MISSING|IN_TRANSFER|AT_WRONG_RECEIVED
    -- HELD_WRONG|REROUTING|AT_RESPONSIBLE_WH|INSPECTED|TERMINAL
    pack_package_id TEXT,
    received_at TEXT,
    inspect_status TEXT NOT NULL DEFAULT 'PENDING',
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS mw_packages (
    id TEXT PRIMARY KEY,                          -- PKG-...
    org_id TEXT NOT NULL,
    run_id TEXT,
    role TEXT NOT NULL,                           -- CUSTOMER_OUTER|DIRECT_OUTER|TRANSFER_INNER|REROUTE
    label TEXT,
    from_node_id TEXT,                            -- NULL 表示顾客寄出
    to_node_id TEXT NOT NULL,                     -- 目的节点（集中点或某责任仓）
    status TEXT NOT NULL DEFAULT 'CREATED',        -- CREATED|PACKED|SEALED|HANDED_OVER|RECEIVED|UNPACKED|CANCELLED
    tracking_no TEXT UNIQUE,
    fee_fen INTEGER NOT NULL DEFAULT 0,           -- 该包已发生承运段费用快照
    created_at TEXT NOT NULL,
    sealed_at TEXT,
    handed_at TEXT,
    received_at TEXT,
    unpacked_at TEXT,
    actor_id TEXT,
    note TEXT
);

-- 包裹↔商品是多对多的实际装包关系；同一原件同一时刻只允许一条 ACTIVE 关系，
-- 拆包取出后关系置 REMOVED（历史保留），改运时可与新包裹建立新关系。
CREATE TABLE IF NOT EXISTS mw_package_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id TEXT NOT NULL,
    org_id TEXT NOT NULL,
    org_item_id TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'ACTIVE',          -- ACTIVE | REMOVED
    source TEXT NOT NULL DEFAULT 'PACK_ACTION',
    created_at TEXT NOT NULL,
    removed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_mw_pkgitem_active
    ON mw_package_items(org_item_id) WHERE state='ACTIVE';

CREATE TABLE IF NOT EXISTS mw_unpacks (
    id TEXT PRIMARY KEY,                          -- UPK-...
    package_id TEXT NOT NULL,
    org_id TEXT NOT NULL,
    node_id TEXT NOT NULL,                        -- 拆包地点节点
    actor_id TEXT,
    ts TEXT NOT NULL,
    taken_item_ids TEXT NOT NULL DEFAULT '[]',    -- 本次真正取出的件（MWI id JSON）
    remaining_item_ids TEXT NOT NULL DEFAULT '[]',-- 拆后仍在包内的剩余件
    missing_item_ids TEXT NOT NULL DEFAULT '[]',  -- 有装包关系但本次未见的件（短少）
    extra_items TEXT NOT NULL DEFAULT '[]',       -- 未申报额外物 [{desc,sku_hint?}]
    note TEXT
);

CREATE TABLE IF NOT EXISTS mw_segments (
    id TEXT PRIMARY KEY,                          -- SEG-...
    org_id TEXT NOT NULL,
    package_id TEXT NOT NULL,
    run_id TEXT,
    seq INTEGER NOT NULL,
    seg_type TEXT NOT NULL,                      -- FIRST_LEG|INTERNAL_TRANSFER|REROUTE
    from_node_id TEXT,                            -- NULL=顾客
    to_node_id TEXT NOT NULL,
    carrier TEXT NOT NULL DEFAULT '本地承运模拟（多仓退件·无真实快递）',
    tracking_no TEXT UNIQUE,
    fee_fen INTEGER NOT NULL DEFAULT 0,
    fee_basis TEXT,                               -- PER_PACKAGE | PER_PIECE
    item_count INTEGER NOT NULL DEFAULT 1,
    transit_days INTEGER NOT NULL DEFAULT 2,
    status TEXT NOT NULL DEFAULT 'CREATED',       -- CREATED|HANDED_OVER|RECEIVED|CANCELLED|LOST
    receipt_state TEXT NOT NULL DEFAULT 'NONE',   -- NONE|UNKNOWN|SIGNED
    handed_at TEXT,
    arrived_at TEXT,
    actor_id TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);

-- 本地承运回执模拟网关：可制造「承运侧已签收但回执丢失」，与支付网关同构
CREATE TABLE IF NOT EXISTS mw_carrier_receipts (
    tracking_no TEXT PRIMARY KEY,
    carrier_state TEXT NOT NULL,                  -- HANDED|IN_TRANSIT|SIGNED
    mode TEXT NOT NULL DEFAULT 'OK',              -- OK|LOST
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mw_holds (
    id TEXT PRIMARY KEY,                          -- MWH-...
    org_id TEXT NOT NULL,
    node_id TEXT NOT NULL,                        -- 保管/占用节点
    hold_kind TEXT NOT NULL,                      -- EXTRA_UNDECLARED|MISROUTED
    org_item_id TEXT,                             -- 错寄时指向真实原件；额外未申报物为 NULL
    reroute_package_id TEXT,                      -- 错寄获准改运时对应的 REROUTE 包裹
    item_desc TEXT,
    source_package_id TEXT,
    status TEXT NOT NULL DEFAULT 'HELD',          -- HELD|REROUTED|RELEASED|RESOLVED
    note TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolver_id TEXT
);

CREATE TABLE IF NOT EXISTS mw_investigations (
    id TEXT PRIMARY KEY,                          -- INV-... 物流核查单
    org_id TEXT NOT NULL,
    segment_id TEXT,
    package_id TEXT,
    scope_item_ids TEXT NOT NULL DEFAULT '[]',    -- 核查范围仅限该段/包实际所含件
    reason TEXT NOT NULL,                         -- OUTER_SHORT|INNER_LOST|RECEIPT_UNKNOWN|PACK_CONFLICT
    status TEXT NOT NULL DEFAULT 'OPEN',          -- OPEN|INVESTIGATING|RESOLVED_FOUND|RESOLVED_CLOSED
    note TEXT,
    findings TEXT,
    actor_id TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS mw_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    actor_id TEXT,
    role TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    run_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_mw_events_org ON mw_events(org_id);
CREATE INDEX IF NOT EXISTS idx_mw_items_org ON mw_org_items(org_id);
CREATE INDEX IF NOT EXISTS idx_mw_pkgs_org ON mw_packages(org_id);
CREATE INDEX IF NOT EXISTS idx_mw_seg_org ON mw_segments(org_id);
CREATE INDEX IF NOT EXISTS idx_mw_holds_org ON mw_holds(org_id);

CREATE TABLE IF NOT EXISTS drill_runs (
    id TEXT PRIMARY KEY,
    scenario_key TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    ok INTEGER NOT NULL DEFAULT 0,
    trace TEXT,
    checks TEXT,
    summary TEXT
);

CREATE INDEX IF NOT EXISTS idx_rma_items_rma ON rma_items(rma_id);
CREATE INDEX IF NOT EXISTS idx_rma_items_unit ON rma_items(unit_id);
CREATE INDEX IF NOT EXISTS idx_events_rma ON rma_events(rma_id);
CREATE INDEX IF NOT EXISTS idx_ledger_sku ON stock_ledger(sku_key);
CREATE INDEX IF NOT EXISTS idx_waitlist_sku ON waitlist(sku_key, status);
CREATE INDEX IF NOT EXISTS idx_reservations_rma ON reservations(rma_id);
CREATE INDEX IF NOT EXISTS idx_refunds_rma ON refunds(rma_id);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=20, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=20000")
    return conn


@contextmanager
def txn(conn: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
    own = conn is None
    c = conn or connect()
    try:
        c.execute("BEGIN IMMEDIATE")
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        if own:
            c.close()


def _migrate(c: sqlite3.Connection) -> None:
    """对既有库做增量列迁移（CREATE TABLE IF NOT EXISTS 不会给老表补列）。"""
    cols = {r["name"] for r in c.execute("PRAGMA table_info(order_lines)").fetchall()}
    if "responsible_warehouse_id" not in cols:
        c.execute("ALTER TABLE order_lines ADD COLUMN responsible_warehouse_id TEXT")
    mw_hold_cols = {r["name"] for r in c.execute("PRAGMA table_info(mw_holds)").fetchall()}
    if mw_hold_cols and "reroute_package_id" not in mw_hold_cols:
        c.execute("ALTER TABLE mw_holds ADD COLUMN reroute_package_id TEXT")


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = connect()
    try:
        c.executescript(SCHEMA)
        _migrate(c)
        c.commit()
        if c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 0:
            seed(c)
            c.commit()
        # 多仓退件主数据（节点/新账号/双仓演示订单）幂等补齐，老库启动也能获得
        from . import mw
        mw.ensure_seed(c)
        c.commit()
    finally:
        c.close()


def reset_database() -> None:
    """删除全部表并重新播种（管理员重置演练环境）。"""
    c = connect()
    try:
        c.execute("PRAGMA journal_mode=DELETE")
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        for t in tables:
            if t == "sqlite_sequence":
                continue
            c.execute(f"DROP TABLE IF EXISTS {t}")
        c.commit()
        c.executescript(SCHEMA)
        _migrate(c)
        seed(c)
        from . import mw
        mw.ensure_seed(c)
        c.commit()
    finally:
        c.close()


def seed(c: sqlite3.Connection) -> None:
    """主演示数据集：账号、规格 SKU、已交付订单与具体件。"""
    ts = now_iso()
    pw = hash_password("demo123")
    users = [
        ("u_lin", "lin", pw, "林晓", "customer", "主顾客 / 原付款人"),
        ("u_he", "he", pw, "何雨", "customer", "第二位顾客"),
        ("u_chen", "cs01", pw, "陈静", "cs", "客服：核资格与约定"),
        ("u_wang", "wh01", pw, "王仓", "warehouse", "仓管：逐件验收（原经办）"),
        ("u_li", "wh02", pw, "李复核", "warehouse", "仓检争议复核（非原经办）"),
        ("u_qian", "fin01", pw, "钱进", "finance", "财务：退款"),
        ("u_zhao", "dp01", pw, "赵发", "dispatch", "补发岗：真实发货"),
        ("u_admin", "admin", pw, "管理员", "admin", "演练管理 / 重置"),
    ]
    c.executemany("INSERT INTO users(id,username,password_hash,name,role,note) VALUES(?,?,?,?,?,?)", users)

    skus = [
        ("P-EP-X1-BLK", "P-EP-X1", "SoundPro X1", "SoundPro X1 真无线耳机", "曜石黑 · 标准版", 39900, 6),
        ("P-EP-X1-WHT", "P-EP-X1", "SoundPro X1", "SoundPro X1 真无线耳机", "珍珠白 · 标准版", 39900, 4),
        ("P-KB-K87-BLU", "P-KB-K87", "K87", "键界 K87 机械键盘", "87键 · 青轴 · 蓝光", 25900, 8),
        ("P-KB-K87-RED", "P-KB-K87", "K87", "键界 K87 机械键盘", "87键 · 红轴 · 白光", 25900, 5),
        ("P-MC-M2-BLK", "P-MC-M2", "M2", "微动 M2 无线鼠标", "石墨黑 · 2.4G", 12900, 10),
    ]
    for sku, pid, model, title, spec, price, stock in skus:
        c.execute(
            "INSERT INTO products(sku_key,product_id,model,title,spec_name,list_price_fen,stock_on_hand,stock_reserved,stock_quarantine,run_id)"
            " VALUES(?,?,?,?,?,?,?,0,0,'seed')",
            (sku, pid, model, title, spec, price, stock),
        )
        c.execute(
            "INSERT INTO stock_ledger(ts,sku_key,delta_on_hand,delta_reserved,delta_quarantine,"
            "balance_on_hand,balance_reserved,balance_quarantine,reason,ref_type,ref_id,actor_id,note,run_id)"
            " VALUES(?,?,?,0,0,?,?,0,'OPENING_BALANCE','seed',?,'system','期初可售库存','seed')",
            (ts, sku, stock, stock, stock, "seed:" + sku),
        )

    def order(oid, uid, payment_no, created, paid, delivered, proof, lines):
        total = sum(price * qty for _, _, price, qty, _ in lines)
        c.execute(
            "INSERT INTO orders(id,customer_id,payer_user_id,payment_no,status,total_fen,created_at,paid_at,delivered_at,delivery_proof,run_id)"
            " VALUES(?,?,?,?, 'DELIVERED',?,?,?,?,?,'seed')",
            (oid, uid, uid, payment_no, total, created, paid, delivered, proof),
        )
        c.execute(
            "INSERT INTO money_ledger(ts,direction,amount_fen,kind,ref_type,ref_id,payer_user_id,actor_id,note,idempotency_key,run_id)"
            " VALUES(?, 'IN', ?, 'PURCHASE','order',?,?,'system','订单实付（本地演练支付）',?,'seed')",
            (paid or created, total, oid, uid, "money:seed:" + oid),
        )
        for line_id, sku, price, qty, unit_prefix in lines:
            p = c.execute("SELECT title,model,spec_name FROM products WHERE sku_key=?", (sku,)).fetchone()
            c.execute(
                "INSERT INTO order_lines(id,order_id,sku_key,product_title,model,spec_name,unit_price_fen,qty,delivered_qty,run_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,'seed')",
                (line_id, oid, sku, p["title"], p["model"], p["spec_name"], price, qty, qty),
            )
            for i in range(1, qty + 1):
                uid_unit = f"U-{line_id}-{i}"
                c.execute(
                    "INSERT INTO order_units(id,line_id,order_id,sku_key,unit_no,status,current_rma_id,run_id)"
                    " VALUES(?,?,?,?,?, 'DELIVERED',NULL,'seed')",
                    (uid_unit, line_id, oid, sku, f"{unit_prefix}-{i:04d}"),
                )

    order(
        "O-SEED-001", "u_lin", "PAY-SEED-001", iso_days_ago(14, 9), iso_days_ago(14, 9), iso_days_ago(12, 15), None,
        [("L-SEED-001", "P-EP-X1-BLK", 39900, 2, "EPX1BK")],
    )
    order(
        "O-SEED-002", "u_lin", "PAY-SEED-002", iso_days_ago(27, 9), iso_days_ago(27, 9), iso_days_ago(25, 11), None,
        [("L-SEED-002", "P-KB-K87-BLU", 25900, 1, "K87BLU")],
    )
    order(
        "O-SEED-003", "u_lin", "PAY-SEED-003", iso_days_ago(47, 9), iso_days_ago(47, 9), iso_days_ago(45, 10), None,
        [("L-SEED-003", "P-KB-K87-RED", 25900, 2, "K87RED")],
    )
    # 未知交付日期：delivered_at 为空，且尚无补证 —— 申请时必须补证
    order(
        "O-SEED-004", "u_lin", "PAY-SEED-004", iso_days_ago(20, 9), iso_days_ago(20, 9), None, None,
        [("L-SEED-004", "P-EP-X1-WHT", 39900, 1, "EPX1WHT")],
    )
    order(
        "O-SEED-005", "u_he", "PAY-SEED-005", iso_days_ago(8, 9), iso_days_ago(8, 9), iso_days_ago(5, 16), None,
        [("L-SEED-005", "P-MC-M2-BLK", 12900, 1, "M2BLK")],
    )


def row_to_dict(r: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(r) if r is not None else None


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]
