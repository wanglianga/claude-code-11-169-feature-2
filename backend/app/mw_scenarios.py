"""多仓退件组织演练剧本（MULTI_WAREHOUSE_RETURN_V1）。

每个剧本都调用与 HTTP 端点相同的 app.mw 领域服务 + app.domain 主任务服务，
按真实装包/承运/到仓/拆包/交接/验收/退款动作演算，时间通过 ts 注入剧本日历。

覆盖题面要求的五个演示点与 A/B 双路径费用时间样例、内包丢失、换货独立继续：
  mw-ab-routes-cost          题面 A/B 样例：合包 3 段 14 元第4日 vs 直寄 2 段 16 元第2日
  mw-double-pack             一件被塞进两包：身份唯一装包守卫拦截，纠正后完成
  mw-outer-short-extra       外包已收内件短少 + 额外未申报物独立保管 + 一仓先退
  mw-inner-lost-other-kept   某内包丢失仅核查实际所含件，另一内包已收事实保留
  mw-receipt-unknown         分拨/内转回执未知：不得先行拆包，按原运单查询确认后继续
  mw-direct-wrong-warehouse 直寄到错仓：保错寄占用，获准改运沿原件身份回责任仓无副本
  mw-partial-refund-late     部分退款后剩余包裹才到：一仓先退不阻塞，未明件不一并完结
  mw-exchange-independent    一仓换货按批准即预留协议独立完成，另一仓未齐不阻塞
"""
from __future__ import annotations

from typing import Callable

from . import db, domain, mw, scenarios

Script = scenarios.Script

CUSTOMER = "scn_mw_cust"
CP = mw.NODE_CP
WHA, WHB = "MW-WHA", "MW-WHB"
PRICE = 10000  # 每题面样例件单价 100 元（运费口径另计）


# ---------------------------------------------------------------- 构造辅助

def make_two_wh_order(tag: str, oid: str, customer: str, *, sku_a: str, sku_b: str,
                      uid_a: str, uid_b: str, price: int = PRICE) -> None:
    """一个订单含 A/B 两条订单行、两仓各一件（不同 SKU），行上直接写责任仓。"""
    delivered = domain.scn_ts(-5, 10)
    created = (domain.parse_ts(delivered) - __import__("datetime").timedelta(days=2)).isoformat(timespec="seconds")
    with db.txn() as conn:
        conn.execute(
            "INSERT INTO orders(id,customer_id,payer_user_id,payment_no,status,total_fen,created_at,"
            "paid_at,delivered_at,delivery_proof,run_id) VALUES(?,?,?,?, 'DELIVERED',?,?,?,?,NULL,?)",
            (oid, customer, customer, "PAY-" + oid, price * 2, created, created, delivered, tag),
        )
        conn.execute(
            "INSERT INTO money_ledger(ts,direction,amount_fen,kind,ref_type,ref_id,payer_user_id,actor_id,"
            "note,idempotency_key,run_id) VALUES(?,'IN',?,'PURCHASE','order',?,?,?,'多仓剧本订单实付',?,?)",
            (created, price * 2, oid, customer, customer, f"MONEY:PURCHASE:{oid}", tag),
        )
        for lid, sku, wh, uid, uno, title, spec in [
            (f"L-{oid}-A", sku_a, WHA, uid_a, "MW-A-0001", "多仓剧本·A仓商品", "A仓规格"),
            (f"L-{oid}-B", sku_b, WHB, uid_b, "MW-B-0001", "多仓剧本·B仓商品", "B仓规格"),
        ]:
            p = conn.execute("SELECT title,model,spec_name FROM products WHERE sku_key=?", (sku,)).fetchone()
            conn.execute(
                "INSERT INTO order_lines(id,order_id,sku_key,product_title,model,spec_name,unit_price_fen,"
                "qty,delivered_qty,responsible_warehouse_id,run_id) VALUES(?,?,?,?,?,?,?,1,1,?,?)",
                (lid, oid, sku, p["title"] if p else title, "MW-MODEL", p["spec_name"] if p else spec,
                 price, wh, tag),
            )
            conn.execute(
                "INSERT INTO order_units(id,line_id,order_id,sku_key,unit_no,status,current_rma_id,run_id)"
                " VALUES(?,?,?,?,?, 'DELIVERED',NULL,?)",
                (uid, lid, oid, sku, uno, tag),
            )


def build_world(tag: str, oid: str | None = None) -> dict[str, str]:
    """清 tag、建顾客/两个 SKU/一个双仓订单，返回关键 id。"""
    scenarios.purge_tag(tag)
    scenarios.ensure_users([(CUSTOMER, "actor_mw", "多仓顾客")])
    sku_a, sku_b = f"SCN-{tag.upper()}-A", f"SCN-{tag.upper()}-B"
    scenarios.make_sku(tag, sku_a, "多仓剧本 A 仓商品", "A仓·标准款", PRICE, 6, model="MW-A")
    scenarios.make_sku(tag, sku_b, "多仓剧本 B 仓商品", "B仓·标准款", PRICE, 6, model="MW-B")
    oid = oid or f"O-{tag.upper()}"
    uid_a, uid_b = f"U-{tag}-A", f"U-{tag}-B"
    make_two_wh_order(tag, oid, CUSTOMER, sku_a=sku_a, sku_b=sku_b, uid_a=uid_a, uid_b=uid_b)
    return {"tag": tag, "oid": oid, "sku_a": sku_a, "sku_b": sku_b, "uid_a": uid_a, "uid_b": uid_b}


def create_approved(world: dict, route: str, org_id: str, *, res_a: str = "RETURN_REFUND",
                    res_b: str = "RETURN_REFUND", t0: str | None = None) -> dict:
    t0 = t0 or domain.scn_ts(0, 9)
    mw.create_org(CUSTOMER, world["oid"], route, [
        {"unit_id": world["uid_a"], "warehouse_id": WHA, "resolution": res_a},
        {"unit_id": world["uid_b"], "warehouse_id": WHB, "resolution": res_b},
    ], ts=t0, run_id=world["tag"], org_id=org_id, note="多仓退件组织剧本")
    mw.approve_org(org_id, "u_chen", ts=domain.scn_ts(0, 9, 30), note="客服核准责任仓与获准件")
    return mw.mw_detail(org_id)


def mwi(d: dict, unit_no: str) -> str:
    return next(i["id"] for i in d["items"] if i["unit_no"] == unit_no)


def pkg(d: dict, role: str, to_node: str | None = None, contains: str | None = None) -> dict:
    for p in d["packages"]:
        if p["role"] != role:
            continue
        if to_node and p["to_node_id"] != to_node:
            continue
        if contains and not any(it["org_item_id"] == contains or it["org_item_id"] == contains for it in p["items"]):
            if not any(pi["org_item_id"] == contains for pi in p["items"]):
                continue
        return p
    raise RuntimeError(f"package not found role={role} to={to_node} contains={contains}")


def seg_for(d: dict, package_id: str) -> dict:
    return next(s for s in d["segments"] if s["package_id"] == package_id)


def pay_item(d: dict, unit_no: str, ts: str, actor: str = "u_qian", mode: str = "SUCCESS") -> dict:
    it = next(i for i in d["items"] if i["unit_no"] == unit_no)
    if not it["refunds"]:
        raise RuntimeError(f"{unit_no} 无退款单")
    rf = it["refunds"][0]["id"]
    return domain.submit_refund(rf, actor, mode, ts=ts)


def inspect_all(d: dict, org_id: str, codes: dict[str, str], ts: str,
                notes: dict[str, str] | None = None, actor: str = "u_wang") -> dict:
    results = []
    for unit_no, code in codes.items():
        mid = mwi(d, unit_no)
        results.append({"org_item_id": mid, "result": code,
                        "note": (notes or {}).get(unit_no)})
    return mw.submit_mw_inspection(org_id, results, actor, ts=ts)


def money_for_refund(d: dict, unit_no: str) -> list[dict]:
    it = next(i for i in d["items"] if i["unit_no"] == unit_no)
    rf = it["refunds"][0]["id"]
    return scenarios._money_for_refund(rf)


def assert_reconcile(s: Script) -> dict:
    rb = domain.reconcile()
    s.check("全局对账（含多仓不变量）通过", rb["ok"], [c for c in rb["checks"] if not c["ok"]][:10])
    return rb


# ================================================================ 1. A/B 双路径费用时间样例

def scenario_ab_routes_cost() -> dict[str, Any]:
    tag = "mw-ab-routes-cost"
    wco = build_world(tag, oid="O-MWAB-CO")
    wdi = build_world(f"{tag}-di", oid="O-MWAB-DI")
    # build_world 用 tag 做 run_id；第二个世界 tag 不同，需把其 tag 记为独立清理键
    s = Script(tag, "多仓 A/B 样例：合包 vs 直寄的真实段数/费用/时间",
               "A/B 两仓各一件、均合格、首程每包8元2日到、集中点内转每件3元再2日、无等待："
               "合包=1外包+2内包共3段14元、最终仓第4日收；直寄=2外包共2段16元、第2日收。")

    # ---- 合包世界 ----
    co = create_approved(wco, mw.ROUTE_CONSOLIDATED, "MWR-MWAB-CO")
    s.log(domain.scn_ts(0, 9, 30), "合包组织已建并经客服核准（责任仓 A/B 直接落订单行）",
          {"route": "CONSOLIDATED", "quote": co["quote"]})
    p_out = mw.create_package("MWR-MWAB-CO", "CUSTOMER_OUTER", to_node_id=CP,
                               item_ids=[mwi(co, "MW-A-0001"), mwi(co, "MW-B-0001")],
                               actor_id=CUSTOMER, ts=domain.scn_ts(0, 10),
                               package_id="PKG-MWAB-CO-OUT")
    p_out = pkg(mw.mw_detail("MWR-MWAB-CO"), "CUSTOMER_OUTER")
    mw.handover_package(p_out["id"], CUSTOMER, tracking_no="MWAB-CO-OUT", ts=domain.scn_ts(0, 10))
    s.log(domain.scn_ts(0, 10), "顾客把 A/B 两件合装 1 个外包交首程承运（8 元/包）", {"tracking": "MWAB-CO-OUT"})
    out_seg = seg_for(mw.mw_detail("MWR-MWAB-CO"), p_out["id"])
    mw.register_segment_arrival(out_seg["id"], "u_cp", domain.scn_ts(2, 10))
    s.log(domain.scn_ts(2, 10), "集中点签收整箱（只证明外包到达+外观），登记承运到场", {"seg": out_seg["id"]})
    d = mw.mw_detail("MWR-MWAB-CO")
    mw.unpack_package(p_out["id"], taken_item_ids=[mwi(d, "MW-A-0001"), mwi(d, "MW-B-0001")],
                      actor_id="u_cp", ts=domain.scn_ts(2, 11),
                      note="核外包外观完好，拆包两件均真正取出")
    mw.cp_sort_and_dispatch("MWR-MWAB-CO", "u_cp", ts=domain.scn_ts(2, 12))
    d = mw.mw_detail("MWR-MWAB-CO")
    inn_a = pkg(d, "TRANSFER_INNER", to_node=WHA)
    inn_b = pkg(d, "TRANSFER_INNER", to_node=WHB)
    seg_ia, seg_ib = seg_for(d, inn_a["id"]), seg_for(d, inn_b["id"])
    s.log(domain.scn_ts(2, 12), "集中点当天按责任仓分拨：2 个内包各含 1 件，内转段各 3 元/2 日",
          {"segments": [(x["seq"], x["seg_type"], x["fee_fen"]) for x in d["segments"]]})
    mw.register_segment_arrival(seg_ia["id"], "u_wang", domain.scn_ts(4, 12))
    mw.register_segment_arrival(seg_ib["id"], "u_whb", domain.scn_ts(4, 12))
    d = mw.mw_detail("MWR-MWAB-CO")
    mw.unpack_package(inn_a["id"], taken_item_ids=[mwi(d, "MW-A-0001")], actor_id="u_wang",
                      ts=domain.scn_ts(4, 12), note="仓A实收 A 件")
    mw.unpack_package(inn_b["id"], taken_item_ids=[mwi(d, "MW-B-0001")], actor_id="u_whb",
                      ts=domain.scn_ts(4, 12), note="仓B实收 B 件")
    d = inspect_all(d, "MWR-MWAB-CO", {"MW-A-0001": "PASS", "MW-B-0001": "PASS"},
                    domain.scn_ts(4, 14), actor="u_wang")
    pay_item(d, "MW-A-0001", domain.scn_ts(4, 15))
    pay_item(mw.mw_detail("MWR-MWAB-CO"), "MW-B-0001", domain.scn_ts(4, 15), actor="u_qian")
    co_final = mw.refresh_org("MWR-MWAB-CO", domain.scn_ts(4, 16))

    c = co_final["cost"]
    s.check("合包：共 3 段承运（1 首程外包 + 2 内转），不是 3 个外部首程",
            c["segment_count"] == 3 and c["first_leg_count"] == 1 and c["internal_count"] == 2
            and c["reroute_count"] == 0, c)
    s.check("合包：费用 800+300+300=1400 分（14 元）", c["total_fee_fen"] == 1400,
            {"total": c["total_fee_fen"], "by_type": c["by_type_fee_fen"]})
    fees = sorted(x["fee_fen"] for x in co_final["segments"])
    s.check("合包：三段费用快照为 [300,300,800]", fees == [300, 300, 800], fees)
    tl = co_final["timeline"]
    s.check("合包：首程第0日交寄→最终仓第4日收（跨度4天）",
            tl["first_to_final_wh_days"] == 4 and tl["final_wh_received_at"].startswith("2026-12-05"), tl)
    s.check("合包：集中点第2日签收、当天分拨无等待",
            tl["first_to_cp_days"] == 2 and tl["cp_sign_to_unpack_days"] == 0, tl)
    s.check("合包：A/B 两仓均验收合格并各退 10000 分，组织 COMPLETED",
            co_final["org"]["status"] == "COMPLETED" and co_final["progress"]["all_terminal"]
            and money_for_refund(co_final, "MW-A-0001") == [{"amount": 10000, "payer": CUSTOMER}]
            and money_for_refund(co_final, "MW-B-0001") == [{"amount": 10000, "payer": CUSTOMER}],
            {"status": co_final["org"]["status"]})

    # ---- 直寄世界 ----
    di = create_approved(wdi, mw.ROUTE_DIRECT, "MWR-MWAB-DI")
    s.log(domain.scn_ts(0, 9, 30), "直寄组织已建：系统按责任仓生成两个顾客直寄包", {"quote": di["quote"]})
    p_da = mw.create_package("MWR-MWAB-DI", "DIRECT_OUTER", to_node_id=WHA,
                            item_ids=[mwi(di, "MW-A-0001")], actor_id=CUSTOMER,
                            ts=domain.scn_ts(0, 10), package_id="PKG-MWAB-DI-A")
    p_db = mw.create_package("MWR-MWAB-DI", "DIRECT_OUTER", to_node_id=WHB,
                             item_ids=[mwi(di, "MW-B-0001")], actor_id=CUSTOMER,
                             ts=domain.scn_ts(0, 10), package_id="PKG-MWAB-DI-B")
    p_da = pkg(mw.mw_detail("MWR-MWAB-DI"), "DIRECT_OUTER", to_node=WHA)
    p_db = pkg(mw.mw_detail("MWR-MWAB-DI"), "DIRECT_OUTER", to_node=WHB)
    mw.handover_package(p_da["id"], CUSTOMER, tracking_no="MWAB-DI-A", ts=domain.scn_ts(0, 10))
    mw.handover_package(p_db["id"], CUSTOMER, tracking_no="MWAB-DI-B", ts=domain.scn_ts(0, 10))
    sa, sb = seg_for(mw.mw_detail("MWR-MWAB-DI"), p_da["id"]), seg_for(mw.mw_detail("MWR-MWAB-DI"), p_db["id"])
    mw.register_segment_arrival(sa["id"], "u_wang", domain.scn_ts(2, 10))
    mw.register_segment_arrival(sb["id"], "u_whb", domain.scn_ts(2, 10))
    d = mw.mw_detail("MWR-MWAB-DI")
    mw.unpack_package(p_da["id"], taken_item_ids=[mwi(d, "MW-A-0001")], actor_id="u_wang",
                      ts=domain.scn_ts(2, 10), note="仓A直寄包实收")
    mw.unpack_package(p_db["id"], taken_item_ids=[mwi(d, "MW-B-0001")], actor_id="u_whb",
                      ts=domain.scn_ts(2, 10), note="仓B直寄包实收")
    d = inspect_all(d, "MWR-MWAB-DI", {"MW-A-0001": "PASS", "MW-B-0001": "PASS"},
                    domain.scn_ts(2, 14), actor="u_wang")
    pay_item(d, "MW-A-0001", domain.scn_ts(2, 15))
    pay_item(mw.mw_detail("MWR-MWAB-DI"), "MW-B-0001", domain.scn_ts(2, 15), actor="u_whb")
    di_final = mw.refresh_org("MWR-MWAB-DI", domain.scn_ts(2, 16))

    c2 = di_final["cost"]
    s.check("直寄：共 2 段承运且都是外部首程（2 个外包）",
            c2["segment_count"] == 2 and c2["first_leg_count"] == 2 and c2["internal_count"] == 0, c2)
    s.check("直寄：费用 800×2=1600 分（16 元）", c2["total_fee_fen"] == 1600, c2)
    s.check("直寄：第2日两仓均收（跨度2天）",
            di_final["timeline"]["first_to_final_wh_days"] == 2
            and di_final["timeline"]["final_wh_received_at"].startswith("2026-12-03"),
            di_final["timeline"])
    s.check("直寄：A/B 各退 10000 分且组织 COMPLETED",
            di_final["org"]["status"] == "COMPLETED" and di_final["progress"]["all_terminal"]
            and money_for_refund(di_final, "MW-A-0001") == [{"amount": 10000, "payer": CUSTOMER}]
            and money_for_refund(di_final, "MW-B-0001") == [{"amount": 10000, "payer": CUSTOMER}],
            {"status": di_final["org"]["status"]})
    # 两条路径是同一顾客对同类 A/B 货的可接受选择；页面按真实动作算，不求最短
    s.check("两种路径报价口径与题面一致（合包14/第4日，直寄16/第2日）",
            co_final["quote"]["total_fee_fen"] == 1400 and co_final["quote"]["eta_days_max"] == 4
            and di_final["quote"]["total_fee_fen"] == 1600 and di_final["quote"]["eta_days_max"] == 2,
            {"co": co_final["quote"]["summary_cn"], "di": di_final["quote"]["summary_cn"]})
    assert_reconcile(s)
    return s.result({"consolidated": {"fee": 1400, "segments": 3, "final_day": 4,
                                      "status": co_final["org"]["status"]},
                     "direct": {"fee": 1600, "segments": 2, "final_day": 2,
                                "status": di_final["org"]["status"]}})


# ================================================================ 2. 一件被塞进两包

def scenario_double_pack() -> dict[str, Any]:
    tag = "mw-double-pack"
    w = build_world(tag)
    s = Script(tag, "一件被塞进两包：原件装包身份唯一，重复装包被拦截",
               "顾客先把 A 件装入外包 P1；又试图把同一 A 件塞进第二个包 P2，系统以 "
               "ITEM_PACKED_TWICE 拒绝并回滚；纠正为 P1 装 A+B 后走合包完成，全程无重复副本。")
    d0 = create_approved(w, mw.ROUTE_CONSOLIDATED, "MWR-MWDP")
    a_mid, b_mid = mwi(d0, "MW-A-0001"), mwi(d0, "MW-B-0001")
    p1 = mw.create_package("MWR-MWDP", "CUSTOMER_OUTER", to_node_id=CP, item_ids=[a_mid],
                            actor_id=CUSTOMER, ts=domain.scn_ts(0, 10), package_id="PKG-MWDP-P1")
    p1 = pkg(mw.mw_detail("MWR-MWDP"), "CUSTOMER_OUTER")
    s.log(domain.scn_ts(0, 10), "A 件实际装入外包 P1（ACTIVE 装包关系）", {"package": p1["id"]})

    blocked = None
    try:
        mw.create_package("MWR-MWDP", "CUSTOMER_OUTER", to_node_id=CP, item_ids=[a_mid],
                          actor_id=CUSTOMER, ts=domain.scn_ts(0, 10, 5),
                          package_id="PKG-MWDP-P2-BAD")
    except domain.BusinessError as e:
        blocked = {"code": e.code, "message": e.message, "extra": e.extra}
    s.log(domain.scn_ts(0, 10, 5), "试图把同一件 A 再塞进 P2 → 身份唯一装包守卫拦截", blocked,
          ok=blocked is not None and blocked["code"] == "ITEM_PACKED_TWICE")
    s.check("重复装同一原件返回 ITEM_PACKED_TWICE 且指出既有包裹",
            blocked is not None and blocked["code"] == "ITEM_PACKED_TWICE"
            and blocked["extra"].get("existing_package_id") == p1["id"], blocked)
    d = mw.mw_detail("MWR-MWDP")
    bad_pkg = next((p for p in d["packages"] if p["id"] == "PKG-MWDP-P2-BAD"), None)
    s.check("被拒的第二个包裹随事务回滚，未产生包裹/装包数据", bad_pkg is None,
            {"packages": [p["id"] for p in d["packages"]]})

    # 纠正：把 B 也装入 P1（A 已在），正常合包完成
    mw.pack_items(p1["id"], [b_mid], CUSTOMER, domain.scn_ts(0, 10, 10))
    mw.handover_package(p1["id"], CUSTOMER, tracking_no="MWDP-OUT", ts=domain.scn_ts(0, 11))
    out_seg = seg_for(mw.mw_detail("MWR-MWDP"), p1["id"])
    mw.register_segment_arrival(out_seg["id"], "u_cp", domain.scn_ts(2, 10))
    d = mw.mw_detail("MWR-MWDP")
    mw.unpack_package(p1["id"], taken_item_ids=[a_mid, b_mid], actor_id="u_cp",
                      ts=domain.scn_ts(2, 11))
    mw.cp_sort_and_dispatch("MWR-MWDP", "u_cp", ts=domain.scn_ts(2, 12))
    d = mw.mw_detail("MWR-MWDP")
    ia, ib = pkg(d, "TRANSFER_INNER", WHA), pkg(d, "TRANSFER_INNER", WHB)
    mw.register_segment_arrival(seg_for(d, ia["id"])["id"], "u_wang", domain.scn_ts(4, 12))
    mw.register_segment_arrival(seg_for(d, ib["id"])["id"], "u_whb", domain.scn_ts(4, 12))
    d = mw.mw_detail("MWR-MWDP")
    mw.unpack_package(ia["id"], taken_item_ids=[mwi(d, "MW-A-0001")], actor_id="u_wang", ts=domain.scn_ts(4, 12))
    mw.unpack_package(ib["id"], taken_item_ids=[mwi(d, "MW-B-0001")], actor_id="u_whb", ts=domain.scn_ts(4, 12))
    d = inspect_all(d, "MWR-MWDP", {"MW-A-0001": "PASS", "MW-B-0001": "PASS"}, domain.scn_ts(4, 14))
    pay_item(d, "MW-A-0001", domain.scn_ts(4, 15))
    pay_item(mw.mw_detail("MWR-MWDP"), "MW-B-0001", domain.scn_ts(4, 15))
    final = mw.refresh_org("MWR-MWDP", domain.scn_ts(4, 16))
    active_rels = [pi for p in final["packages"] for pi in p["items"] if pi["state"] == "ACTIVE"]
    s.check("纠正后组织 COMPLETED，每件退款唯一",
            final["org"]["status"] == "COMPLETED" and len(active_rels) == 0
            and money_for_refund(final, "MW-A-0001")[0]["amount"] == 10000
            and money_for_refund(final, "MW-B-0001")[0]["amount"] == 10000,
            {"status": final["org"]["status"], "active_relations": len(active_rels)})
    assert_reconcile(s)
    return s.result({"blocked_code": blocked["code"] if blocked else None, "org_status": final["org"]["status"]})


# ================================================================ 3. 外包已收内件短少 + 额外物

def scenario_outer_short_extra() -> dict[str, Any]:
    tag = "mw-outer-short"
    w = build_world(tag)
    s = Script(tag, "外包已收·内件短少：拆包以实物为准，额外物独立保管，一仓先退",
               "合包外包到集中点签收；拆包本次只真正取出 A，B 有装包关系但未见（短少）；"
               "另发现 1 件无申报物独立保管待查；A 经内转到仓合格先退款，B 仅对外包段实际所含件开核查。")
    d0 = create_approved(w, mw.ROUTE_CONSOLIDATED, "MWR-MWOS")
    a_mid, b_mid = mwi(d0, "MW-A-0001"), mwi(d0, "MW-B-0001")
    p_out = mw.create_package("MWR-MWOS", "CUSTOMER_OUTER", to_node_id=CP, item_ids=[a_mid, b_mid],
                              actor_id=CUSTOMER, ts=domain.scn_ts(0, 10), package_id="PKG-MWOS-OUT")
    p_out = pkg(mw.mw_detail("MWR-MWOS"), "CUSTOMER_OUTER")
    mw.handover_package(p_out["id"], CUSTOMER, tracking_no="MWOS-OUT", ts=domain.scn_ts(0, 10))
    out_seg = seg_for(mw.mw_detail("MWR-MWOS"), p_out["id"])
    mw.register_segment_arrival(out_seg["id"], "u_cp", domain.scn_ts(2, 10))
    upk = mw.unpack_package(
        p_out["id"], taken_item_ids=[a_mid], remaining_item_ids=[],
        extra_items=[{"desc": "无申报黑色无线鼠标 1 件（无订单身份/无条码）", "sku_hint": "UNKNOWN-MOUSE"}],
        note="外包外观完好、整箱到场；拆包清点箱内仅 A 件，B 件未见；多出 1 件无主鼠标",
        actor_id="u_cp", ts=domain.scn_ts(2, 11))
    upk_rec = upk["unpacks"][-1]
    s.log(domain.scn_ts(2, 11), "集中点拆包：取出 A；B 列入 missing；额外鼠标登记独立保管",
          {"taken": upk_rec["taken_item_ids_list"], "missing": upk_rec["missing_item_ids_list"],
           "extra": upk_rec["extra_items_list"]})
    s.check("拆包记录：本次取出仅 A，短少名单恰为 B（不拿清单当实物全在）",
            upk_rec["taken_item_ids_list"] == [a_mid] and upk_rec["missing_item_ids_list"] == [b_mid]
            and upk_rec["remaining_item_ids_list"] == [], upk_rec)
    d = mw.mw_detail("MWR-MWOS")
    b_item = next(i for i in d["items"] if i["unit_no"] == "MW-B-0001")
    extra_hold = next((h for h in d["holds"] if h["hold_kind"] == "EXTRA_UNDECLARED"), None)
    s.check("B 件保管状态=拆包未见短少待查；额外物生成 EXTRA_UNDECLARED 保管且不挂任何件/RMA",
            b_item["custody"] == "SHORT_MISSING" and extra_hold is not None and extra_hold["org_item_id"] is None
            and extra_hold["status"] == "HELD",
            {"b_custody": b_item["custody"], "extra_hold": extra_hold})

    inv = mw.open_investigation("MWR-MWOS", "OUTER_SHORT", [b_mid], "u_cp",
                                segment_id=out_seg["id"], package_id=p_out["id"],
                                note="外包已收内件短少：仅对外包段实际装包的 B 件核查首程交接",
                                ts=domain.scn_ts(2, 12))
    inv_rec = inv["investigations"][-1]
    s.check("物流核查范围仅 B 一件（实际所含），不含 A",
            inv_rec["scope_item_ids_list"] == [b_mid] and inv_rec["reason"] == "OUTER_SHORT", inv_rec)
    blocked_bad_scope = None
    try:
        mw.open_investigation("MWR-MWOS", "OUTER_SHORT", ["MWI-NOT-EXIST"], "u_cp",
                              package_id=p_out["id"], ts=domain.scn_ts(2, 12, 1))
    except domain.BusinessError as e:
        blocked_bad_scope = e.code
    s.check("核查范围包含非本组织件被 BAD_SCOPE 拦截", blocked_bad_scope == "BAD_SCOPE",
            {"code": blocked_bad_scope})

    # A 正常内转 → 仓A实收 → 合格 → 退款；B 不动
    mw.cp_sort_and_dispatch("MWR-MWOS", "u_cp", ts=domain.scn_ts(2, 13))
    d = mw.mw_detail("MWR-MWOS")
    ia = pkg(d, "TRANSFER_INNER", WHA)
    s.check("只有 A 在集中点可分拨，故只生成 1 个内包（B 短少不生成内包）",
            len([p for p in d["packages"] if p["role"] == "TRANSFER_INNER"]) == 1
            and [pi["org_item_id"] for pi in ia["items"] if pi["state"] == "ACTIVE"] == [a_mid],
            {"inners": [p["id"] for p in d["packages"] if p["role"] == "TRANSFER_INNER"]})
    # 跨包越界：A 的内包实际只含 A，不能把从未进入该内包的 B 拖进它的核查范围
    blocked_cross = None
    try:
        mw.open_investigation("MWR-MWOS", "INNER_LOST", [b_mid], "u_cp",
                              package_id=ia["id"], ts=domain.scn_ts(2, 13, 1))
    except domain.BusinessError as e:
        blocked_cross = e.code
    s.check("核查范围超出指定包实际所含件（把 B 拖入 A 内包）被 SCOPE_NOT_IN_PACKAGE 拦截",
            blocked_cross == "SCOPE_NOT_IN_PACKAGE", {"code": blocked_cross})
    seg_ia = seg_for(d, ia["id"])
    mw.register_segment_arrival(seg_ia["id"], "u_wang", domain.scn_ts(4, 13))
    d = mw.mw_detail("MWR-MWOS")
    mw.unpack_package(ia["id"], taken_item_ids=[a_mid], actor_id="u_wang", ts=domain.scn_ts(4, 13))
    d = inspect_all(d, "MWR-MWOS", {"MW-A-0001": "PASS"}, domain.scn_ts(4, 14),
                    notes={"MW-A-0001": "A 件合格"})
    pay_item(d, "MW-A-0001", domain.scn_ts(4, 15))
    final = mw.refresh_org("MWR-MWOS", domain.scn_ts(4, 16))
    a_rma = next(i for i in final["items"] if i["unit_no"] == "MW-A-0001")["rma"]
    b_rma = next(i for i in final["items"] if i["unit_no"] == "MW-B-0001")["rma"]
    s.check("已验明的 A 仓按主任务验后退款 10000 并 COMPLETED",
            a_rma["status"] == "COMPLETED" and money_for_refund(final, "MW-A-0001") == [{"amount": 10000, "payer": CUSTOMER}],
            {"a_rma": a_rma["status"]})
    s.check("B 仓未齐/未明：其 RMA 仍 AWAIT_RETURN、无退款，组织 PARTIAL_DONE 不一并完结",
            b_rma["status"] == "AWAIT_RETURN"
            and next(i for i in final["items"] if i["unit_no"] == "MW-B-0001")["refunds"] == []
            and final["org"]["status"] == "PARTIAL_DONE"
            and final["progress"]["terminal_items"] == 1,
            {"b_rma": b_rma["status"], "org": final["org"]["status"]})
    bal_a = scenarios.sku_balance(w["sku_a"])
    bal_b = scenarios.sku_balance(w["sku_b"])
    s.check("仅合格 A 入隔离桶 1；B 无实物入账；额外物不进任何库存桶",
            bal_a["quarantine"] == 1 and bal_b["quarantine"] == 0 and bal_a["on_hand"] == 6,
            {"a": bal_a, "b": bal_b})
    assert_reconcile(s)
    return s.result({"a_refunded": 10000, "b_state": "SHORT_MISSING_INVESTIGATION_OPEN",
                     "extra_held": extra_hold["id"] if extra_hold else None,
                     "org_status": final["org"]["status"]})


# ================================================================ 4. 某内包丢失，另一内包已收保留

def scenario_inner_lost() -> dict[str, Any]:
    tag = "mw-inner-lost"
    w = build_world(tag)
    s = Script(tag, "内包丢失：只对实际所含件核查，另一内包已收事实保留",
               "合包拆包后 A/B 各生成一个内包并同天内转；B 内包中转确认丢失，仅对 B 一件开核查；"
               "A 内包正常到仓、验收、退款，其已收事实不被 B 的丢失拖累。")
    d0 = create_approved(w, mw.ROUTE_CONSOLIDATED, "MWR-MWIL")
    a_mid, b_mid = mwi(d0, "MW-A-0001"), mwi(d0, "MW-B-0001")
    p_out = mw.create_package("MWR-MWIL", "CUSTOMER_OUTER", to_node_id=CP, item_ids=[a_mid, b_mid],
                              actor_id=CUSTOMER, ts=domain.scn_ts(0, 10), package_id="PKG-MWIL-OUT")
    p_out = pkg(mw.mw_detail("MWR-MWIL"), "CUSTOMER_OUTER")
    mw.handover_package(p_out["id"], CUSTOMER, tracking_no="MWIL-OUT", ts=domain.scn_ts(0, 10))
    out_seg = seg_for(mw.mw_detail("MWR-MWIL"), p_out["id"])
    mw.register_segment_arrival(out_seg["id"], "u_cp", domain.scn_ts(2, 10))
    d = mw.mw_detail("MWR-MWIL")
    mw.unpack_package(p_out["id"], taken_item_ids=[a_mid, b_mid], actor_id="u_cp", ts=domain.scn_ts(2, 11))
    mw.cp_sort_and_dispatch("MWR-MWIL", "u_cp", ts=domain.scn_ts(2, 12))
    d = mw.mw_detail("MWR-MWIL")
    ia, ib = pkg(d, "TRANSFER_INNER", WHA), pkg(d, "TRANSFER_INNER", WHB)
    seg_a, seg_b = seg_for(d, ia["id"]), seg_for(d, ib["id"])
    s.log(domain.scn_ts(2, 12), "两个内包同天交内转承运（各 1 件、各 3 元）",
          {"inner_a": ia["id"], "inner_b": ib["id"]})

    # A 内包正常到达并完成
    mw.register_segment_arrival(seg_a["id"], "u_wang", domain.scn_ts(4, 12))
    d = mw.mw_detail("MWR-MWIL")
    mw.unpack_package(ia["id"], taken_item_ids=[a_mid], actor_id="u_wang", ts=domain.scn_ts(4, 12))
    d = inspect_all(d, "MWR-MWIL", {"MW-A-0001": "PASS"}, domain.scn_ts(4, 14))
    pay_item(d, "MW-A-0001", domain.scn_ts(4, 15))

    # B 内包第3日确认丢失 → 只对 B 开核查
    mw.mark_segment_lost(seg_b["id"], "carrier-sim", domain.scn_ts(3, 9), note="内转途中内包遗失")
    inv = mw.open_investigation("MWR-MWIL", "INNER_LOST", [b_mid], "u_cp",
                                segment_id=seg_b["id"], package_id=ib["id"],
                                note="丢失内包实际仅含 B 件；核查范围严格限定 B", ts=domain.scn_ts(3, 10))
    inv_rec = inv["investigations"][-1]
    s.log(domain.scn_ts(3, 10), "B 内包确认丢失并开核查（范围仅 B）；A 内包已收流程继续", inv_rec)
    s.check("丢失核查范围仅 B", inv_rec["scope_item_ids_list"] == [b_mid], inv_rec)

    final = mw.refresh_org("MWR-MWIL", domain.scn_ts(4, 16))
    seg_b_final = next(x for x in final["segments"] if x["id"] == seg_b["id"])
    seg_a_final = next(x for x in final["segments"] if x["id"] == seg_a["id"])
    b_item = next(i for i in final["items"] if i["unit_no"] == "MW-B-0001")
    a_rma = next(i for i in final["items"] if i["unit_no"] == "MW-A-0001")["rma"]
    b_rma = next(i for i in final["items"] if i["unit_no"] == "MW-B-0001")["rma"]
    s.check("B 段/包标记 LOST，B 件 SHORT_MISSING 且 RMA 未验收未退款",
            seg_b_final["status"] == "LOST" and b_item["custody"] == "SHORT_MISSING"
            and b_rma["status"] == "AWAIT_RETURN" and b_item["refunds"] == [],
            {"seg_b": seg_b_final["status"], "b": b_item["custody"], "b_rma": b_rma["status"]})
    s.check("另一内包 A 已收事实保留：A 段 RECEIVED、A RMA COMPLETED、退款 10000",
            seg_a_final["status"] == "RECEIVED" and a_rma["status"] == "COMPLETED"
            and money_for_refund(final, "MW-A-0001") == [{"amount": 10000, "payer": CUSTOMER}],
            {"seg_a": seg_a_final["status"], "a_rma": a_rma["status"]})
    s.check("组织 PARTIAL_DONE（A 已完结、B 核查中），未把 B 一并完结",
            final["org"]["status"] == "PARTIAL_DONE" and final["progress"]["terminal_items"] == 1,
            {"org": final["org"]["status"]})
    assert_reconcile(s)
    return s.result({"a_refunded": 10000, "b": "INNER_LOST_INVESTIGATION", "org_status": final["org"]["status"]})


# ================================================================ 5. 分拨回执未知

def scenario_receipt_unknown() -> dict[str, Any]:
    tag = "mw-receipt-unknown"
    w = build_world(tag)
    s = Script(tag, "分拨回执未知：不假设签收，按原运单查询确认后继续",
               "合包两内包同天发出；B 内转段签收回执丢失（承运侧实为已签收）→ 回执 UNKNOWN，"
               "此时拆包被状态守卫拒绝；按原运单查询幂等确认后，B 才实收验收退款；A 不受影响先行完成。")
    d0 = create_approved(w, mw.ROUTE_CONSOLIDATED, "MWR-MWRU")
    a_mid, b_mid = mwi(d0, "MW-A-0001"), mwi(d0, "MW-B-0001")
    p_out = mw.create_package("MWR-MWRU", "CUSTOMER_OUTER", to_node_id=CP, item_ids=[a_mid, b_mid],
                              actor_id=CUSTOMER, ts=domain.scn_ts(0, 10), package_id="PKG-MWRU-OUT")
    p_out = pkg(mw.mw_detail("MWR-MWRU"), "CUSTOMER_OUTER")
    mw.handover_package(p_out["id"], CUSTOMER, tracking_no="MWRU-OUT", ts=domain.scn_ts(0, 10))
    out_seg = seg_for(mw.mw_detail("MWR-MWRU"), p_out["id"])
    mw.register_segment_arrival(out_seg["id"], "u_cp", domain.scn_ts(2, 10))
    d = mw.mw_detail("MWR-MWRU")
    mw.unpack_package(p_out["id"], taken_item_ids=[a_mid, b_mid], actor_id="u_cp", ts=domain.scn_ts(2, 11))
    mw.cp_sort_and_dispatch("MWR-MWRU", "u_cp", ts=domain.scn_ts(2, 11, 30))
    d = mw.mw_detail("MWR-MWRU")
    ia, ib = pkg(d, "TRANSFER_INNER", WHA), pkg(d, "TRANSFER_INNER", WHB)
    seg_a, seg_b = seg_for(d, ia["id"]), seg_for(d, ib["id"])

    # A 正常
    mw.register_segment_arrival(seg_a["id"], "u_wang", domain.scn_ts(4, 11))
    d = mw.mw_detail("MWR-MWRU")
    mw.unpack_package(ia["id"], taken_item_ids=[a_mid], actor_id="u_wang", ts=domain.scn_ts(4, 11))
    d = inspect_all(d, "MWR-MWRU", {"MW-A-0001": "PASS"}, domain.scn_ts(4, 14))
    pay_item(d, "MW-A-0001", domain.scn_ts(4, 15))

    # B 回执丢失（分拨/内转回执未知）
    mw.sim_receipt_loss(seg_b["id"], "carrier-sim", domain.scn_ts(2, 12))
    d = mw.mw_detail("MWR-MWRU")
    sb = next(x for x in d["segments"] if x["id"] == seg_b["id"])
    s.check("B 段回执状态 UNKNOWN 且段仍 HANDED_OVER（系统不假设签收）",
            sb["receipt_state"] == "UNKNOWN" and sb["status"] == "HANDED_OVER", sb)
    blocked = None
    try:
        mw.unpack_package(ib["id"], taken_item_ids=[b_mid], actor_id="u_whb", ts=domain.scn_ts(3, 10))
    except domain.BusinessError as e:
        blocked = {"code": e.code, "message": e.message}
    s.check("回执未知时 B 包裹未登记签收，拆包被 BAD_STATE 拒绝（轨迹不能冒充事实）",
            blocked is not None and blocked["code"] == "BAD_STATE", blocked)
    mw.open_investigation("MWR-MWRU", "RECEIPT_UNKNOWN", [b_mid], "u_cp",
                           segment_id=seg_b["id"], package_id=ib["id"],
                           note="分拨回执未知，按原内转运单查询", ts=domain.scn_ts(3, 11))

    # 第4日按原运单查询 → 承运侧 SIGNED(LOST) → 幂等补签收
    q = mw.query_segment_receipt(seg_b["id"], "u_cp", domain.scn_ts(4, 9))
    sb2 = next(x for x in q["segments"] if x["id"] == seg_b["id"])
    s.check("按原运单查询确认已签收：段转 RECEIVED/SIGNED",
            sb2["status"] == "RECEIVED" and sb2["receipt_state"] == "SIGNED", sb2)
    q2 = mw.query_segment_receipt(seg_b["id"], "u_cp", domain.scn_ts(4, 9, 30))
    sb3 = next(x for x in q2["segments"] if x["id"] == seg_b["id"])
    s.check("再次查询不重复改状态（幂等）", sb3["status"] == "RECEIVED", {"receipt": sb3["receipt_state"]})

    d = mw.mw_detail("MWR-MWRU")
    mw.unpack_package(ib["id"], taken_item_ids=[b_mid], actor_id="u_whb", ts=domain.scn_ts(4, 11))
    d = inspect_all(d, "MWR-MWRU", {"MW-B-0001": "PASS"}, domain.scn_ts(4, 14), actor="u_whb")
    pay_item(d, "MW-B-0001", domain.scn_ts(4, 15), actor="u_whb")
    final = mw.refresh_org("MWR-MWRU", domain.scn_ts(4, 16))
    s.check("回执确认后 B 正常实收验收退款；A/B 各 10000；组织 COMPLETED",
            final["org"]["status"] == "COMPLETED" and final["progress"]["all_terminal"]
            and money_for_refund(final, "MW-A-0001") == [{"amount": 10000, "payer": CUSTOMER}]
            and money_for_refund(final, "MW-B-0001") == [{"amount": 10000, "payer": CUSTOMER}],
            {"status": final["org"]["status"]})
    assert_reconcile(s)
    return s.result({"a": "REFUNDED", "b": "RECEIPT_UNKNOWN_RESOLVED_REFUNDED", "org_status": final["org"]["status"]})


# ================================================================ 6. 直寄到错仓 + 获准改运

def scenario_direct_wrong_warehouse() -> dict[str, Any]:
    tag = "mw-direct-wrong"
    w = build_world(tag)
    s = Script(tag, "直寄到错仓：保错寄占用，获准改运沿原件身份回责任仓（无副本）",
               "DIRECT 路径下，寄往仓A的包实际装 B 件、寄往仓B的包实际装 A 件（错寄/贴错）；"
               "两仓拆包各保错寄占用；客服获准改运，REROUTE 段沿同一原件身份运回责任仓，"
               "最终各仓验收各件、各退各款，绝不另建可退款副本。")
    d0 = create_approved(w, mw.ROUTE_DIRECT, "MWR-MWDW")
    a_mid, b_mid = mwi(d0, "MW-A-0001"), mwi(d0, "MW-B-0001")
    # 面单去 WHA 的包实际装 B；面单去 WHB 的包实际装 A（真实错寄，系统记录不一致并在到仓纠正）
    p_to_a = mw.create_package("MWR-MWDW", "DIRECT_OUTER", to_node_id=WHA, item_ids=[b_mid],
                               actor_id=CUSTOMER, ts=domain.scn_ts(0, 10), package_id="PKG-MWDW-TO-A")
    p_to_b = mw.create_package("MWR-MWDW", "DIRECT_OUTER", to_node_id=WHB, item_ids=[a_mid],
                               actor_id=CUSTOMER, ts=domain.scn_ts(0, 10), package_id="PKG-MWDW-TO-B")
    p_to_a = pkg(mw.mw_detail("MWR-MWDW"), "DIRECT_OUTER", to_node=WHA)
    p_to_b = pkg(mw.mw_detail("MWR-MWDW"), "DIRECT_OUTER", to_node=WHB)
    mw.handover_package(p_to_a["id"], CUSTOMER, tracking_no="MWDW-TO-A", ts=domain.scn_ts(0, 10))
    mw.handover_package(p_to_b["id"], CUSTOMER, tracking_no="MWDW-TO-B", ts=domain.scn_ts(0, 10))
    sa = seg_for(mw.mw_detail("MWR-MWDW"), p_to_a["id"])
    sb = seg_for(mw.mw_detail("MWR-MWDW"), p_to_b["id"])
    mw.register_segment_arrival(sa["id"], "u_wang", domain.scn_ts(2, 10))
    mw.register_segment_arrival(sb["id"], "u_whb", domain.scn_ts(2, 10))

    d = mw.mw_detail("MWR-MWDW")
    upk_a = mw.unpack_package(p_to_a["id"], taken_item_ids=[b_mid], actor_id="u_wang",
                               ts=domain.scn_ts(2, 14), note="仓A拆包：包内是 B 仓责任件 MW-B-0001")
    upk_b = mw.unpack_package(p_to_b["id"], taken_item_ids=[a_mid], actor_id="u_whb",
                               ts=domain.scn_ts(2, 14), note="仓B拆包：包内是 A 仓责任件 MW-A-0001")
    d = mw.mw_detail("MWR-MWDW")
    hold_b_at_wa = next(h for h in d["holds"] if h["hold_kind"] == "MISROUTED" and h["node_id"] == WHA
                        and h["org_item_id"] == b_mid)
    hold_a_at_wb = next(h for h in d["holds"] if h["hold_kind"] == "MISROUTED" and h["node_id"] == WHB
                        and h["org_item_id"] == a_mid)
    s.check("仓A收错B件、仓B收错A件：各生成 MISROUTED 保件占用，原件状态 HELD_WRONG",
            hold_b_at_wa and hold_a_at_wb
            and next(i for i in d["items"] if i["id"] == b_mid)["custody"] == "HELD_WRONG"
            and next(i for i in d["items"] if i["id"] == a_mid)["custody"] == "HELD_WRONG",
            {"holds": [(h["id"], h["node_id"], h["org_item_id"]) for h in d["holds"]]})
    # 错仓不得验收/退款：B 的 RMA 仍 AWAIT_RETURN 且无退款
    b_rma_before = next(i for i in d["items"] if i["unit_no"] == "MW-B-0001")["rma"]
    s.check("错寄保件不触发责任仓 RMA 到场/验收/退款",
            b_rma_before["status"] == "AWAIT_RETURN"
            and next(i for i in d["items"] if i["unit_no"] == "MW-B-0001")["refunds"] == [], b_rma_before)

    # 客服分别获准改运（函数内建 REROUTE 包并立即交寄，沿同一 org_item / 同一 RMA）
    rr_b = mw.approve_reroute(hold_b_at_wa["id"], "u_chen",
                              note="核准 B 件由仓A改运仓B（沿原件身份）", ts=domain.scn_ts(3, 9))
    rr_a = mw.approve_reroute(hold_a_at_wb["id"], "u_chen",
                              note="核准 A 件由仓B改运仓A（沿原件身份）", ts=domain.scn_ts(3, 9))
    d = mw.mw_detail("MWR-MWDW")
    rr_pkg_b = next(p for p in d["packages"] if p["role"] == "REROUTE" and p["to_node_id"] == WHB)
    rr_pkg_a = next(p for p in d["packages"] if p["role"] == "REROUTE" and p["to_node_id"] == WHA)
    rr_seg_b, rr_seg_a = seg_for(d, rr_pkg_b["id"]), seg_for(d, rr_pkg_a["id"])
    s.check("改运生成 2 个 REROUTE 段，费用各 300（每件），且装的是同一原件身份",
            rr_seg_b["seg_type"] == "REROUTE" and rr_seg_a["seg_type"] == "REROUTE"
            and rr_seg_b["fee_fen"] == 300 and rr_seg_a["fee_fen"] == 300
            and [pi["org_item_id"] for pi in rr_pkg_b["items"]] == [b_mid]
            and [pi["org_item_id"] for pi in rr_pkg_a["items"]] == [a_mid],
            {"reroute_segments": [(x["id"], x["fee_fen"]) for x in d["segments"] if x["seg_type"] == "REROUTE"]})

    mw.register_segment_arrival(rr_seg_b["id"], "u_whb", domain.scn_ts(5, 9))
    mw.register_segment_arrival(rr_seg_a["id"], "u_wang", domain.scn_ts(5, 9))
    d = mw.mw_detail("MWR-MWDW")
    mw.unpack_package(rr_pkg_b["id"], taken_item_ids=[b_mid], actor_id="u_whb", ts=domain.scn_ts(5, 9))
    mw.unpack_package(rr_pkg_a["id"], taken_item_ids=[a_mid], actor_id="u_wang", ts=domain.scn_ts(5, 9))
    d = inspect_all(d, "MWR-MWDW", {"MW-A-0001": "PASS", "MW-B-0001": "PASS"},
                    domain.scn_ts(5, 14), actor="u_wang")
    pay_item(d, "MW-A-0001", domain.scn_ts(5, 15), actor="u_wang")
    pay_item(mw.mw_detail("MWR-MWDW"), "MW-B-0001", domain.scn_ts(5, 15), actor="u_whb")
    final = mw.refresh_org("MWR-MWDW", domain.scn_ts(5, 16))

    # 身份/副本断言：该订单只有建组织时分组的 2 张 RMA、2 笔普通退款
    with db.txn() as conn:
        rma_n = conn.execute("SELECT COUNT(*) n FROM rmas WHERE order_id=?", (w["oid"],)).fetchone()["n"]
        rf_rows = conn.execute(
            "SELECT r.id, r.amount_fen, r.status, i.unit_no FROM refunds r "
            "JOIN rma_items i ON i.rma_id=r.rma_id WHERE r.rma_id IN "
            "(SELECT id FROM rmas WHERE order_id=?) AND r.adjustment_id IS NULL", (w["oid"],)).fetchall()
    s.check("全程只有 2 张责任仓 RMA（改运未新建可退款副本）", rma_n == 2, {"rma_count": rma_n})
    s.check("恰有 2 笔各 10000 的成功退款，分别对应 A/B 原件",
            len(rf_rows) == 2 and {r["unit_no"]: r["amount_fen"] for r in rf_rows}
            == {"MW-A-0001": 10000, "MW-B-0001": 10000}
            and all(r["status"] == "SUCCESS" for r in rf_rows), [dict(r) for r in rf_rows])
    s.check("错寄改运后两仓各验各件、组织 COMPLETED；总费用=直寄1600+改运600=2200",
            final["org"]["status"] == "COMPLETED" and final["progress"]["all_terminal"]
            and final["cost"]["total_fee_fen"] == 2200 and final["cost"]["reroute_count"] == 2,
            {"status": final["org"]["status"], "cost": final["cost"]})
    assert_reconcile(s)
    return s.result({"rma_count": rma_n, "refunds": [dict(r) for r in rf_rows],
                     "total_fee_fen": final["cost"]["total_fee_fen"], "org_status": final["org"]["status"]})


# ================================================================ 7. 部分退款后剩余包裹才到

def scenario_partial_refund_late() -> dict[str, Any]:
    tag = "mw-partial-late"
    w = build_world(tag)
    s = Script(tag, "部分退款后剩余包裹才到：一仓先退不阻塞，未明件不一并完结",
               "DIRECT 两包：A 包第2日到仓合格、第2日退款 100；B 包承运延迟，第6日才到；"
               "A 退款后组织为 PARTIAL_DONE，顾客页明确 A 已处理、B 仍在承运手中；B 到后再退并完结。")
    d0 = create_approved(w, mw.ROUTE_DIRECT, "MWR-MWPL")
    a_mid, b_mid = mwi(d0, "MW-A-0001"), mwi(d0, "MW-B-0001")
    p_a = mw.create_package("MWR-MWPL", "DIRECT_OUTER", to_node_id=WHA, item_ids=[a_mid],
                            actor_id=CUSTOMER, ts=domain.scn_ts(0, 10), package_id="PKG-MWPL-A")
    p_b = mw.create_package("MWR-MWPL", "DIRECT_OUTER", to_node_id=WHB, item_ids=[b_mid],
                            actor_id=CUSTOMER, ts=domain.scn_ts(0, 10), package_id="PKG-MWPL-B")
    p_a = pkg(mw.mw_detail("MWR-MWPL"), "DIRECT_OUTER", WHA)
    p_b = pkg(mw.mw_detail("MWR-MWPL"), "DIRECT_OUTER", WHB)
    mw.handover_package(p_a["id"], CUSTOMER, tracking_no="MWPL-A", ts=domain.scn_ts(0, 10))
    mw.handover_package(p_b["id"], CUSTOMER, tracking_no="MWPL-B", ts=domain.scn_ts(0, 10))
    sa = seg_for(mw.mw_detail("MWR-MWPL"), p_a["id"])
    sb = seg_for(mw.mw_detail("MWR-MWPL"), p_b["id"])

    # A 第2日到、验、退
    mw.register_segment_arrival(sa["id"], "u_wang", domain.scn_ts(2, 10))
    d = mw.mw_detail("MWR-MWPL")
    mw.unpack_package(p_a["id"], taken_item_ids=[a_mid], actor_id="u_wang", ts=domain.scn_ts(2, 10))
    d = inspect_all(d, "MWR-MWPL", {"MW-A-0001": "PASS"}, domain.scn_ts(2, 14))
    pay_item(d, "MW-A-0001", domain.scn_ts(2, 15))
    partial = mw.refresh_org("MWR-MWPL", domain.scn_ts(2, 16))
    a_item = next(i for i in partial["items"] if i["unit_no"] == "MW-A-0001")
    b_item = next(i for i in partial["items"] if i["unit_no"] == "MW-B-0001")
    s.log(domain.scn_ts(2, 16), "A 仓已退款 100；B 包裹仍在首程承运（未到）",
          {"org": partial["org"]["status"], "a_rma": a_item["rma"]["status"], "b_custody": b_item["custody"]})
    s.check("部分退款时点：组织 PARTIAL_DONE、仅 A 完结、累计退款仅 10000",
            partial["org"]["status"] == "PARTIAL_DONE" and partial["progress"]["terminal_items"] == 1
            and a_item["rma"]["status"] == "COMPLETED"
            and sum(r["amount_fen"] for i in partial["items"] for r in i["refunds"] if r["status"] == "SUCCESS") == 10000
            and b_item["custody"] == "IN_FIRST_LEG" and b_item["rma"]["status"] == "AWAIT_RETURN",
            {"org": partial["org"]["status"], "b": b_item["custody"]})

    # B 第6日才到（真实延迟，按真实动作时间计算跨度）
    mw.register_segment_arrival(sb["id"], "u_whb", domain.scn_ts(6, 10))
    d = mw.mw_detail("MWR-MWPL")
    mw.unpack_package(p_b["id"], taken_item_ids=[b_mid], actor_id="u_whb", ts=domain.scn_ts(6, 10))
    d = inspect_all(d, "MWR-MWPL", {"MW-B-0001": "PASS"}, domain.scn_ts(6, 14), actor="u_whb")
    pay_item(d, "MW-B-0001", domain.scn_ts(6, 15), actor="u_whb")
    final = mw.refresh_org("MWR-MWPL", domain.scn_ts(6, 16))
    s.check("剩余 B 包裹第6日到仓并退款 100；组织 COMPLETED；首交寄→最终收跨度6天",
            final["org"]["status"] == "COMPLETED" and final["progress"]["all_terminal"]
            and money_for_refund(final, "MW-B-0001") == [{"amount": 10000, "payer": CUSTOMER}]
            and final["timeline"]["first_to_final_wh_days"] == 6
            and final["timeline"]["final_wh_received_at"].startswith("2026-12-07"),
            {"timeline": final["timeline"], "org": final["org"]["status"]})
    total_refund = sum(r["amount_fen"] for i in final["items"] for r in i["refunds"] if r["status"] == "SUCCESS")
    s.check("两笔退款合计 20000（部分退款后剩余包裹才到，未重复未漏退）", total_refund == 20000, {"total": total_refund})
    assert_reconcile(s)
    return s.result({"first_refund_day": 2, "late_package_day": 6, "total_refund_fen": 20000,
                     "org_status": final["org"]["status"]})


# ================================================================ 8. 一仓换货预留独立继续

def scenario_exchange_independent() -> dict[str, Any]:
    tag = "mw-exchange-indep"
    w = build_world(tag)
    s = Script(tag, "多仓中一仓走换货预留协议独立完成，另一仓未齐不阻塞",
               "DIRECT 两包：A 件选同款换货，客服核准同事务形成 ACTIVE 预留；A 到仓验收合格→"
               "补发岗真实出库（扣在库+预留、预留 CONSUMED）→妥投 COMPLETED；此时 B 包仍在途；"
               "随后 B 到仓合格走退款，组织才 COMPLETED。")
    d0 = create_approved(w, mw.ROUTE_DIRECT, "MWR-MWEI", res_a="EXCHANGE", res_b="RETURN_REFUND")
    a_mid, b_mid = mwi(d0, "MW-A-0001"), mwi(d0, "MW-B-0001")
    a_rma_id = next(i for i in d0["items"] if i["unit_no"] == "MW-A-0001")["rma_id"]
    a_rma0 = domain.rma_detail(a_rma_id)
    s.check("A 换货 RMA 批准即同事务形成 ACTIVE 预留（协议一贯穿多仓）",
            a_rma0["type"] == "EXCHANGE" and a_rma0["reservations"] and a_rma0["reservations"][0]["status"] == "ACTIVE",
            {"rma": a_rma_id, "rsv": [(r["id"], r["status"]) for r in a_rma0["reservations"]]})
    bal_a0 = scenarios.sku_balance(w["sku_a"])
    s.check("A SKU 预留 +1、可售 5（期初 6）", bal_a0 == {"on_hand": 6, "reserved": 1, "quarantine": 0, "available": 5}, bal_a0)

    p_a = mw.create_package("MWR-MWEI", "DIRECT_OUTER", to_node_id=WHA, item_ids=[a_mid],
                            actor_id=CUSTOMER, ts=domain.scn_ts(0, 10), package_id="PKG-MWEI-A")
    p_b = mw.create_package("MWR-MWEI", "DIRECT_OUTER", to_node_id=WHB, item_ids=[b_mid],
                             actor_id=CUSTOMER, ts=domain.scn_ts(0, 10), package_id="PKG-MWEI-B")
    p_a = pkg(mw.mw_detail("MWR-MWEI"), "DIRECT_OUTER", WHA)
    p_b = pkg(mw.mw_detail("MWR-MWEI"), "DIRECT_OUTER", WHB)
    mw.handover_package(p_a["id"], CUSTOMER, tracking_no="MWEI-A", ts=domain.scn_ts(0, 10))
    mw.handover_package(p_b["id"], CUSTOMER, tracking_no="MWEI-B", ts=domain.scn_ts(0, 10))
    sa = seg_for(mw.mw_detail("MWR-MWEI"), p_a["id"])
    sb = seg_for(mw.mw_detail("MWR-MWEI"), p_b["id"])

    # A 到仓 → 验收合格 → 补发 → 妥投（主任务换货协议完整闭环）
    mw.register_segment_arrival(sa["id"], "u_wang", domain.scn_ts(2, 10))
    d = mw.mw_detail("MWR-MWEI")
    mw.unpack_package(p_a["id"], taken_item_ids=[a_mid], actor_id="u_wang", ts=domain.scn_ts(2, 10))
    d = inspect_all(d, "MWR-MWEI", {"MW-A-0001": "PASS"}, domain.scn_ts(2, 14))
    a_rma_ready = domain.rma_detail(a_rma_id)
    s.check("A 验收合格后 RMA=REPLACEMENT_READY 且预留仍 ACTIVE",
            a_rma_ready["status"] == "REPLACEMENT_READY"
            and a_rma_ready["reservations"][0]["status"] == "ACTIVE", {"status": a_rma_ready["status"]})
    out = domain.ship_replacement(a_rma_id, "u_zhao", ts=domain.scn_ts(3, 10), tracking_no="SF-MWEI-A-OUT")
    domain.deliver_shipment(out["id"], "carrier-sim", domain.scn_ts(3, 16))
    a_done = domain.rma_detail(a_rma_id)
    bal_a1 = scenarios.sku_balance(w["sku_a"])
    s.check("A 替换件真实补发妥投：RMA COMPLETED、预留 CONSUMED、在库6→5/预留1→0/隔离1",
            a_done["status"] == "COMPLETED" and a_done["reservations"][0]["status"] == "CONSUMED"
            and any(sh["tracking_no"] == "SF-MWEI-A-OUT" and sh["status"] == "DELIVERED" for sh in a_done["shipments"])
            and bal_a1 == {"on_hand": 5, "reserved": 0, "quarantine": 1, "available": 5}, bal_a1)

    mid_org = mw.refresh_org("MWR-MWEI", domain.scn_ts(3, 16))
    b_item = next(i for i in mid_org["items"] if i["unit_no"] == "MW-B-0001")
    s.check("A 换货已独立办结时 B 仍在首程在途；组织 PARTIAL_DONE（不被 B 拖住）",
            mid_org["org"]["status"] == "PARTIAL_DONE" and mid_org["progress"]["terminal_items"] == 1
            and b_item["custody"] == "IN_FIRST_LEG" and b_item["rma"]["status"] == "AWAIT_RETURN",
            {"org": mid_org["org"]["status"], "b": b_item["custody"]})

    # B 随后到仓合格退款，组织完结
    mw.register_segment_arrival(sb["id"], "u_whb", domain.scn_ts(5, 10))
    d = mw.mw_detail("MWR-MWEI")
    mw.unpack_package(p_b["id"], taken_item_ids=[b_mid], actor_id="u_whb", ts=domain.scn_ts(5, 10))
    d = inspect_all(d, "MWR-MWEI", {"MW-B-0001": "PASS"}, domain.scn_ts(5, 14), actor="u_whb")
    pay_item(d, "MW-B-0001", domain.scn_ts(5, 15), actor="u_whb")
    final = mw.refresh_org("MWR-MWEI", domain.scn_ts(5, 16))
    bal_b = scenarios.sku_balance(w["sku_b"])
    s.check("B 退款 10000 到原付款人；组织 COMPLETED；B SKU 隔离+1、可售仍 6",
            final["org"]["status"] == "COMPLETED" and final["progress"]["all_terminal"]
            and money_for_refund(final, "MW-B-0001") == [{"amount": 10000, "payer": CUSTOMER}]
            and bal_b == {"on_hand": 6, "reserved": 0, "quarantine": 1, "available": 6}, bal_b)
    assert_reconcile(s)
    return s.result({"A": "EXCHANGE_COMPLETED_RESERVE_CONSUMED", "B": "REFUNDED_10000",
                     "sku_a_balance": bal_a1, "sku_b_balance": bal_b, "org_status": final["org"]["status"]})


MW_RUNNERS: dict[str, Callable[[], dict[str, Any]]] = {
    "mw-ab-routes-cost": scenario_ab_routes_cost,
    "mw-double-pack": scenario_double_pack,
    "mw-outer-short-extra": scenario_outer_short_extra,
    "mw-inner-lost-other-kept": scenario_inner_lost,
    "mw-receipt-unknown": scenario_receipt_unknown,
    "mw-direct-wrong-warehouse": scenario_direct_wrong_warehouse,
    "mw-partial-refund-late": scenario_partial_refund_late,
    "mw-exchange-independent": scenario_exchange_independent,
}

MW_META: dict[str, tuple[str, str]] = {
    "mw-ab-routes-cost": ("多仓A/B样例·合包14元第4日 vs 直寄16元第2日",
                          "3段/1400分/第4日 与 2段/1600分/第2日 的真实装包承运演算"),
    "mw-double-pack": ("演示·一件被塞进两包",
                       "原件装包身份唯一守卫 ITEM_PACKED_TWICE 拦截，回滚后纠正完成"),
    "mw-outer-short-extra": ("演示·外包已收内件短少",
                             "拆包记录取出/剩余/短少；额外未申报物独立保管；一仓先退"),
    "mw-inner-lost-other-kept": ("演示·内包丢失只核查实际所含件",
                                 "B内包丢失开范围核查，A内包已收事实与退款保留"),
    "mw-receipt-unknown": ("演示·分拨回执未知",
                           "回执 UNKNOWN 拒绝拆包，按原运单查询幂等确认后继续"),
    "mw-direct-wrong-warehouse": ("演示·直寄到错仓与获准改运",
                                  "错仓保占用，改运沿原件身份回责任仓，无退款副本"),
    "mw-partial-refund-late": ("演示·部分退款后剩余包裹才到",
                               "A第2日先退，B第6日才到；PARTIAL_DONE 后补齐完结"),
    "mw-exchange-independent": ("演示·一仓换货预留独立完成",
                                 "A仓 EXCHANGE 批准即预留→验收→补发妥投；B仓未齐不阻塞"),
}

MW_KEYS = list(MW_RUNNERS.keys())
