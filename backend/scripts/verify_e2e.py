#!/usr/bin/env python3
"""对正在运行的服务做端到端验证：静态 SPA、账号登录、全部演练剧本 API、
以及一条真实 HTTP 角色协作流程（顾客补证申请→客服批准预留→交寄→到场→验收→补发→妥投）。

用法：
    cd backend
    .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000   # 另开终端
    .venv/bin/python scripts/verify_e2e.py
"""
import re
import sys

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
PW = "demo123"
ACCOUNTS = {
    "lin": "customer", "he": "customer", "cs01": "cs", "wh01": "warehouse",
    "wh02": "warehouse", "fin01": "finance", "dp01": "dispatch", "admin": "admin",
    "cp01": "consolidation", "whb01": "warehouse",
}
failures: list[str] = []


def check(name: str, ok: bool, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail if not ok else ''}")
    if not ok:
        failures.append(f"{name}: {detail}")


def login(c: httpx.Client, username: str) -> str:
    r = c.post(f"{BASE}/api/auth/login", json={"username": username, "password": PW})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def main() -> int:
    # 18 个剧本（含 8 个多仓剧本，部分含真实线程竞争）顺序演算约需 1 分钟以上，超时放宽
    with httpx.Client(timeout=300) as c:
        # 1. 健康检查
        r = c.get(f"{BASE}/api/health")
        check("health", r.status_code == 200 and r.json()["ok"] is True, r.text)

        # 2. 前端静态托管与 SPA 深链接回退
        r = c.get(f"{BASE}/")
        check("GET / 返回 SPA index.html", r.status_code == 200 and 'id="root"' in r.text, f"{r.status_code}")
        m = re.search(r'src="(/assets/[^"]+\.js)"', r.text)
        check("index.html 引用构建 JS", bool(m), r.text[:200])
        if m:
            rj = c.get(f"{BASE}{m.group(1)}")
            check("构建资源 /assets/*.js 可访问", rj.status_code == 200 and len(rj.content) > 50000,
                  f"{rj.status_code} len={len(rj.content)}")
        r = c.get(f"{BASE}/drill")
        check("深链接 /drill 回退 index.html", r.status_code == 200 and 'id="root"' in r.text, str(r.status_code))
        r = c.get(f"{BASE}/cs")
        check("深链接 /cs 回退 index.html", r.status_code == 200 and 'id="root"' in r.text, str(r.status_code))

        # 3. 全部演示账号可登录且角色正确
        for username, role in ACCOUNTS.items():
            r = c.post(f"{BASE}/api/auth/login", json={"username": username, "password": PW})
            ok = r.status_code == 200 and r.json()["user"]["role"] == role
            check(f"账号 {username} 登录角色 {role}", ok, r.text[:200])
        r = c.post(f"{BASE}/api/auth/login", json={"username": "lin", "password": "wrong"})
        check("错误密码 401", r.status_code == 401, str(r.status_code))
        r = c.get(f"{BASE}/api/rmas")
        check("无令牌访问受保护 API 返回 401", r.status_code == 401, str(r.status_code))

        admin = auth(login(c, "admin"))

        # 4. 通过 HTTP 运行全部演练剧本（10 个主任务 + 8 个多仓退件）
        r = c.post(f"{BASE}/api/drill/run-all", headers=admin)
        check("run-all 200", r.status_code == 200, r.text[:300])
        summaries = r.json().get("summaries", [])
        check("18 个剧本全部运行（10 主任务 + 8 多仓）", len(summaries) == 18, f"n={len(summaries)}")
        for s in summaries:
            check(f"剧本通过 {s['key']} ({s['checks_passed']}/{s['checks_total']})", s["ok"], s.get("error") or "")
        mw_keys = [s["key"] for s in summaries if s["key"].startswith("mw-")]
        check("8 个多仓剧本均在运行清单", len(mw_keys) == 8, str(mw_keys))

        # 5. 经典五日样例最终状态（经 HTTP 再跑一次，验证响应序列化）
        r = c.post(f"{BASE}/api/drill/run/canonical-five-days", headers=admin)
        body = r.json()
        f = body.get("final", {})
        check("五日样例 A 完成补发", f.get("rma_A") == "COMPLETED", str(f))
        check("五日样例 B 撤销", f.get("rma_B") == "CANCELLED", str(f))
        check("五日样例 C/D 均交付", f.get("order_C") == "DELIVERED" and f.get("order_D") == "DELIVERED", str(f))
        check("五日样例最终库存 1/0/1", f.get("inventory") == {"on_hand": 1, "reserved": 0, "quarantine": 1, "available": 1}, str(f.get("inventory")))

        # 6. 真实 HTTP 角色协作：lin 对未知交付日期订单补证申请换货
        lin = auth(login(c, "lin"))
        cs = auth(login(c, "cs01"))
        wh = auth(login(c, "wh01"))
        dp = auth(login(c, "dp01"))

        r = c.post(f"{BASE}/api/rmas", headers=lin, json={
            "order_id": "O-SEED-004", "unit_ids": ["U-L-SEED-004-1"], "type": "EXCHANGE"})
        check("未知交付日期无补证被 400 PROOF_REQUIRED",
              r.status_code == 400 and r.json().get("code") == "PROOF_REQUIRED", r.text[:200])

        r = c.post(f"{BASE}/api/rmas", headers=lin, json={
            "order_id": "O-SEED-004", "unit_ids": ["U-L-SEED-004-1"], "type": "EXCHANGE",
            "proof_text": "HTTP 验证补证：顺丰 SF-HTTP-004 于 2026-11-17 签收"})
        check("带补证申请成功", r.status_code == 200, r.text[:300])
        rid = r.json()["id"]
        item_id = r.json()["items"][0]["id"]

        r = c.post(f"{BASE}/api/rmas/{rid}/cs-decision", headers=lin, json={"decision": "APPROVE"})
        check("顾客调用客服端点被 403", r.status_code == 403, str(r.status_code))

        r = c.post(f"{BASE}/api/rmas/{rid}/cs-decision", headers=cs,
                   json={"decision": "APPROVE", "note": "HTTP 验证：补证有效，同款规格"})
        check("客服批准并预留", r.status_code == 200 and r.json()["reservations"][0]["status"] == "ACTIVE", r.text[:300])

        r = c.post(f"{BASE}/api/rmas/{rid}/return-handover", headers=lin, json={"tracking_no": "RT-HTTP-004"})
        check("顾客登记交寄", r.status_code == 200, r.text[:200])
        sid = r.json()["id"]

        r = c.post(f"{BASE}/api/sim/return-shipments/{sid}/arrive", headers=wh)
        check("仓管登记到场", r.status_code == 200, r.text[:200])

        r = c.post(f"{BASE}/api/rmas/{rid}/inspect", headers=wh,
                   json={"results": [{"item_id": item_id, "result": "PASS", "note": "HTTP 验证合格"}]})
        check("逐件验收合格 → REPLACEMENT_READY", r.status_code == 200 and r.json()["status"] == "REPLACEMENT_READY", r.text[:300])

        r = c.post(f"{BASE}/api/rmas/{rid}/ship-replacement", headers=dp, json={"tracking_no": "SF-HTTP-OUT-004"})
        check("补发岗真实发货", r.status_code == 200, r.text[:200])
        out_sid = r.json()["id"]
        r = c.post(f"{BASE}/api/sim/shipments/{out_sid}/deliver", headers=dp)
        check("承运妥投", r.status_code == 200, r.text[:200])

        r = c.get(f"{BASE}/api/rmas/{rid}", headers=lin)
        check("换货单最终 COMPLETED 且预留 CONSUMED",
              r.json()["status"] == "COMPLETED" and r.json()["reservations"][0]["status"] == "CONSUMED",
              r.text[:300])

        # 7. 多仓退件组织（MULTI_WAREHOUSE_RETURN_V1）真实 HTTP 角色协作：
        #    lin 的 O-MW-DEMO（A/B 两仓各一件）→ 合包经集中点 → 拆包 → 按件内转 →
        #    两仓实收/验收 → 两张主任务退款 → 组织 COMPLETED；核对题面费用 14 元/3 段。
        cp = auth(login(c, "cp01"))
        whb = auth(login(c, "whb01"))
        fin = auth(login(c, "fin01"))
        r = c.get(f"{BASE}/api/mw/meta", headers=admin)
        meta = r.json()
        check("MW meta 样例：合包 3 段 1400 分/第4日，直寄 2 段 1600 分/第2日",
              r.status_code == 200
              and meta["sample_ab"]["total_fee_fen"] == 1400
              and meta["sample_ab"]["segment_count"] == 3
              and meta["sample_ab"]["direct"]["total_fee_fen"] == 1600
              and meta["sample_ab"]["direct"]["segment_count"] == 2, r.text[:300])

        r = c.post(f"{BASE}/api/mw/orgs", headers=lin, json={
            "order_id": "O-MW-DEMO", "route_mode": "CONSOLIDATED",
            "assignments": [
                {"unit_id": "U-MW-DEMO-A", "warehouse_id": "MW-WHA", "resolution": "RETURN_REFUND"},
                {"unit_id": "U-MW-DEMO-B", "warehouse_id": "MW-WHB", "resolution": "RETURN_REFUND"},
            ]})
        check("MW 顾客创建合包组织（责任仓直接录入）", r.status_code == 200, r.text[:300])
        mwoid = r.json()["org"]["id"]
        mwi_a = next(i["id"] for i in r.json()["items"] if i["unit_no"] == "MW-A-0001")
        mwi_b = next(i["id"] for i in r.json()["items"] if i["unit_no"] == "MW-B-0001")
        check("MW 顾客不能核准组织（403）",
              c.post(f"{BASE}/api/mw/orgs/{mwoid}/approve", headers=lin, json={}).status_code == 403)
        r = c.post(f"{BASE}/api/mw/orgs/{mwoid}/approve", headers=cs, json={"note": "e2e 多仓核准"})
        check("MW 客服核准（分组主任务 RMA 已建）", r.status_code == 200 and len(r.json()["items"]) == 2, r.text[:300])

        r = c.post(f"{BASE}/api/mw/orgs/{mwoid}/packages", headers=lin, json={
            "role": "CUSTOMER_OUTER", "to_node_id": "MW-CP", "item_ids": [mwi_a, mwi_b]})
        check("MW 顾客登记合包外包实际装两件", r.status_code == 200, r.text[:300])
        p_out = next(p for p in r.json()["packages"] if p["role"] == "CUSTOMER_OUTER")
        r = c.post(f"{BASE}/api/mw/packages/{p_out['id']}/handover", headers=lin,
                   json={"tracking_no": "VERIFY-MW-OUT"})
        check("MW 外包交首程承运（8 元/包）", r.status_code == 200, r.text[:200])
        seg_out = next(s for s in r.json()["segments"] if s["package_id"] == p_out["id"])
        check("MW 首程段类型=FIRST_LEG 且费用 800",
              seg_out["seg_type"] == "FIRST_LEG" and seg_out["fee_fen"] == 800, str(seg_out))

        check("MW 集中点登记外包签收",
              c.post(f"{BASE}/api/mw/segments/{seg_out['id']}/arrive", headers=cp).status_code == 200)
        r = c.post(f"{BASE}/api/mw/packages/{p_out['id']}/unpack", headers=cp,
                   json={"taken_item_ids": [mwi_a, mwi_b], "note": "e2e 拆包两件齐全"})
        check("MW 集中点拆包记录真正取出两件", r.status_code == 200
              and r.json()["unpacks"][-1]["taken_item_ids_list"] == [mwi_a, mwi_b], r.text[:300])
        r = c.post(f"{BASE}/api/mw/orgs/{mwoid}/sort-dispatch", headers=cp, json={})
        check("MW 集中点当天按责任仓生成 2 内包并内转交寄",
              r.status_code == 200 and len([p for p in r.json()["packages"] if p["role"] == "TRANSFER_INNER"]) == 2
              and len([s for s in r.json()["segments"] if s["seg_type"] == "INTERNAL_TRANSFER"]) == 2,
              r.text[:300])
        d = r.json()
        ia = next(p for p in d["packages"] if p["role"] == "TRANSFER_INNER" and p["to_node_id"] == "MW-WHA")
        ib = next(p for p in d["packages"] if p["role"] == "TRANSFER_INNER" and p["to_node_id"] == "MW-WHB")
        sa = next(s for s in d["segments"] if s["package_id"] == ia["id"])
        sb = next(s for s in d["segments"] if s["package_id"] == ib["id"])
        check("MW 两段内转费用各 300（每件 3 元）", sa["fee_fen"] == 300 and sb["fee_fen"] == 300,
              f"{sa['fee_fen']},{sb['fee_fen']}")

        check("MW 仓A/仓B分别签收内包",
              c.post(f"{BASE}/api/mw/segments/{sa['id']}/arrive", headers=wh).status_code == 200
              and c.post(f"{BASE}/api/mw/segments/{sb['id']}/arrive", headers=whb).status_code == 200)
        d = c.get(f"{BASE}/api/mw/orgs/{mwoid}", headers=cp).json()
        ia = next(p for p in d["packages"] if p["role"] == "TRANSFER_INNER" and p["to_node_id"] == "MW-WHA")
        ib = next(p for p in d["packages"] if p["role"] == "TRANSFER_INNER" and p["to_node_id"] == "MW-WHB")
        check("MW 仓A拆包实收 A 件",
              c.post(f"{BASE}/api/mw/packages/{ia['id']}/unpack", headers=wh,
                     json={"taken_item_ids": [mwi_a]}).status_code == 200)
        check("MW 仓B拆包实收 B 件",
              c.post(f"{BASE}/api/mw/packages/{ib['id']}/unpack", headers=whb,
                     json={"taken_item_ids": [mwi_b]}).status_code == 200)
        r = c.post(f"{BASE}/api/mw/orgs/{mwoid}/inspect", headers=wh, json={"results": [
            {"org_item_id": mwi_a, "result": "PASS", "note": "e2e 仓A合格"},
            {"org_item_id": mwi_b, "result": "PASS", "note": "e2e 仓B合格"}]})
        check("MW 两仓逐件验收合格（桥接主任务验收）", r.status_code == 200, r.text[:300])
        d = r.json()
        for unit_no in ("MW-A-0001", "MW-B-0001"):
            it = next(i for i in d["items"] if i["unit_no"] == unit_no)
            rf_id = it["refunds"][0]["id"]
            rr = c.post(f"{BASE}/api/finance/refunds/{rf_id}/submit", headers=fin,
                        json={"pay_mode": "SUCCESS"})
            check(f"MW {unit_no} 退款 10000 成功",
                  rr.status_code == 200 and rr.json()["refund"]["status"] == "SUCCESS"
                  and rr.json()["refund"]["amount_fen"] == 10000, rr.text[:200])
        r = c.post(f"{BASE}/api/mw/orgs/{mwoid}/refresh", headers=fin, json={})
        fd = r.json()
        check("MW 组织 COMPLETED 且真实费用合计 1400 分/3 段",
              fd["org"]["status"] == "COMPLETED" and fd["cost"]["total_fee_fen"] == 1400
              and fd["cost"]["segment_count"] == 3 and fd["progress"]["all_terminal"] is True,
              str({"status": fd["org"]["status"], "cost": fd["cost"]}))
        r = c.get(f"{BASE}/api/mw/orgs", headers=lin)
        check("MW 顾客组织列表可见本人组织", r.status_code == 200 and any(o["id"] == mwoid for o in r.json()),
              r.text[:200])

        # 8. 对账
        r = c.get(f"{BASE}/api/ops/reconcile", headers=admin)
        rep = r.json()
        check("全局对账通过（含多仓不变量）", rep.get("ok") is True,
              str([x for x in rep.get("checks", []) if not x["ok"]])[:500])

    print("\n" + ("=" * 60))
    if failures:
        print(f"VERIFY_FAILED: {len(failures)} 项失败")
        for f in failures:
            print(" -", f)
        return 1
    print("VERIFY_OK: HTTP 端到端验证全部通过（静态托管/鉴权/18 剧本含 8 多仓/主任务角色流程/多仓协作/对账）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
