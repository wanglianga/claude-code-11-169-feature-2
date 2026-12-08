"""多仓退件组织（MULTI_WAREHOUSE_RETURN_V1）测试：
- 8 个 MW 剧本内置断言全部通过（含题面五个演示点与 A/B 费用时间样例）；
- 关键数字/身份不变量的显式断言；
- FastAPI TestClient 上的多仓 HTTP 角色协作闭环（种子双仓订单 O-MW-DEMO）。
"""
import pytest
from fastapi.testclient import TestClient

from app import scenarios
from app.main import app

MW_KEYS = scenarios._mw_scenarios.MW_KEYS


@pytest.mark.parametrize("key", MW_KEYS)
def test_mw_scenarios_pass(key):
    r = scenarios.run(key)
    assert r.get("ok"), (r.get("error"), [c for c in r.get("checks", []) if not c["ok"]])


def test_ab_route_cost_time_sample_matches_prompt():
    r = scenarios.run("mw-ab-routes-cost")
    assert r["ok"], r.get("error")
    f = r["final"]
    # 题面样例：合包 1 外包 + 2 内包 = 3 段、14 元、最终仓第 4 日；直寄 2 外包 = 2 段、16 元、第 2 日
    assert f["consolidated"] == {"fee": 1400, "segments": 3, "final_day": 4, "status": "COMPLETED"}
    assert f["direct"] == {"fee": 1600, "segments": 2, "final_day": 2, "status": "COMPLETED"}


def test_double_pack_blocked_and_wrong_route_identity():
    r1 = scenarios.run("mw-double-pack")
    assert r1["ok"], r1.get("error")
    assert r1["final"]["blocked_code"] == "ITEM_PACKED_TWICE"

    r2 = scenarios.run("mw-direct-wrong-warehouse")
    assert r2["ok"], r2.get("error")
    f2 = r2["final"]
    # 改运不新建 RMA/退款副本：全程 2 张 RMA、两笔各 10000 退款；总费用 1600 直寄 + 600 改运
    assert f2["rma_count"] == 2
    assert {x["unit_no"]: x["amount_fen"] for x in f2["refunds"]} == {
        "MW-A-0001": 10000, "MW-B-0001": 10000}
    assert f2["total_fee_fen"] == 2200
    assert f2["org_status"] == "COMPLETED"


def test_partial_refund_then_late_package_and_exchange_independent():
    r7 = scenarios.run("mw-partial-refund-late")
    assert r7["ok"], r7.get("error")
    assert r7["final"]["first_refund_day"] == 2
    assert r7["final"]["late_package_day"] == 6
    assert r7["final"]["total_refund_fen"] == 20000

    r8 = scenarios.run("mw-exchange-independent")
    assert r8["ok"], r8.get("error")
    assert r8["final"]["A"] == "EXCHANGE_COMPLETED_RESERVE_CONSUMED"
    assert r8["final"]["B"] == "REFUNDED_10000"


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _token(client: TestClient, username: str, password: str = "demo123") -> str:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_mw_meta_sample_and_new_roles(client):
    admin = _token(client, "admin")
    meta = client.get("/api/mw/meta", headers=_h(admin)).json()
    assert meta["protocol"] == "MULTI_WAREHOUSE_RETURN_V1"
    sample = meta["sample_ab"]
    assert sample["total_fee_fen"] == 1400 and sample["segment_count"] == 3
    assert sample["first_leg_count"] == 1 and sample["internal_count"] == 2
    assert sample["direct"]["total_fee_fen"] == 1600 and sample["direct"]["segment_count"] == 2

    cp = _token(client, "cp01")
    me = client.get("/api/auth/me", headers=_h(cp)).json()
    assert me["role"] == "consolidation" and me["name"] == "周集"
    wb = _token(client, "whb01")
    assert client.get("/api/auth/me", headers=_h(wb)).json()["role"] == "warehouse"
    # 无令牌访问 MW API 401
    assert client.get("/api/mw/orgs").status_code == 401


def test_mw_http_consolidated_role_flow_on_seed_order(client):
    lin = _token(client, "lin")
    cs = _token(client, "cs01")
    cp = _token(client, "cp01")
    wa = _token(client, "wh01")
    wb = _token(client, "whb01")
    fin = _token(client, "fin01")
    admin = _token(client, "admin")

    # lin 的种子双仓订单 O-MW-DEMO：A/B 两仓各一件
    r = client.post("/api/mw/orgs", headers=_h(lin), json={
        "order_id": "O-MW-DEMO", "route_mode": "CONSOLIDATED",
        "assignments": [
            {"unit_id": "U-MW-DEMO-A", "warehouse_id": "MW-WHA", "resolution": "RETURN_REFUND"},
            {"unit_id": "U-MW-DEMO-B", "warehouse_id": "MW-WHB", "resolution": "RETURN_REFUND"},
        ]})
    assert r.status_code == 200, r.text
    org = r.json()
    oid = org["org"]["id"]
    mwi_a = next(i["id"] for i in org["items"] if i["unit_no"] == "MW-A-0001")
    mwi_b = next(i["id"] for i in org["items"] if i["unit_no"] == "MW-B-0001")

    # 顾客不能行使客服核准职权
    assert client.post(f"/api/mw/orgs/{oid}/approve", headers=_h(lin), json={}).status_code == 403
    assert client.post(f"/api/mw/orgs/{oid}/approve", headers=_h(cs),
                       json={"note": "HTTP 多仓验证核准"}).status_code == 200

    # 顾客合包（1 个外包，含两件）并交首程
    r = client.post(f"/api/mw/orgs/{oid}/packages", headers=_h(lin), json={
        "role": "CUSTOMER_OUTER", "to_node_id": "MW-CP", "item_ids": [mwi_a, mwi_b]})
    assert r.status_code == 200, r.text
    p_out = next(p for p in r.json()["packages"] if p["role"] == "CUSTOMER_OUTER")
    r = client.post(f"/api/mw/packages/{p_out['id']}/handover", headers=_h(lin),
                    json={"tracking_no": "HTTP-MW-DEMO-OUT"})
    assert r.status_code == 200, r.text
    seg_out = next(s for s in r.json()["segments"] if s["package_id"] == p_out["id"])

    # 集中点签收整箱 → 拆包两件均取出 → 当天按仓分拨内转
    assert client.post(f"/api/mw/segments/{seg_out['id']}/arrive", headers=_h(cp)).status_code == 200
    r = client.post(f"/api/mw/packages/{p_out['id']}/unpack", headers=_h(cp),
                    json={"taken_item_ids": [mwi_a, mwi_b], "note": "HTTP 集中点拆包齐全"})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/mw/orgs/{oid}/sort-dispatch", headers=_h(cp), json={})
    assert r.status_code == 200, r.text
    d = r.json()
    ia = next(p for p in d["packages"] if p["role"] == "TRANSFER_INNER" and p["to_node_id"] == "MW-WHA")
    ib = next(p for p in d["packages"] if p["role"] == "TRANSFER_INNER" and p["to_node_id"] == "MW-WHB")
    sa = next(s for s in d["segments"] if s["package_id"] == ia["id"])
    sb = next(s for s in d["segments"] if s["package_id"] == ib["id"])

    # 两仓分别签收内包、拆包实收
    assert client.post(f"/api/mw/segments/{sa['id']}/arrive", headers=_h(wa)).status_code == 200
    assert client.post(f"/api/mw/segments/{sb['id']}/arrive", headers=_h(wb)).status_code == 200
    d = client.get(f"/api/mw/orgs/{oid}", headers=_h(cp)).json()
    ia = next(p for p in d["packages"] if p["role"] == "TRANSFER_INNER" and p["to_node_id"] == "MW-WHA")
    ib = next(p for p in d["packages"] if p["role"] == "TRANSFER_INNER" and p["to_node_id"] == "MW-WHB")
    assert client.post(f"/api/mw/packages/{ia['id']}/unpack", headers=_h(wa),
                       json={"taken_item_ids": [mwi_a]}).status_code == 200
    assert client.post(f"/api/mw/packages/{ib['id']}/unpack", headers=_h(wb),
                       json={"taken_item_ids": [mwi_b]}).status_code == 200

    # 两仓逐件质量验收（一次提交两个 RMA 件）
    r = client.post(f"/api/mw/orgs/{oid}/inspect", headers=_h(wa), json={"results": [
        {"org_item_id": mwi_a, "result": "PASS", "note": "HTTP 仓A合格"},
        {"org_item_id": mwi_b, "result": "PASS", "note": "HTTP 仓B合格"}]})
    assert r.status_code == 200, r.text
    d = r.json()

    # 财务对两张主任务退款单分别付款
    for unit_no in ("MW-A-0001", "MW-B-0001"):
        it = next(i for i in d["items"] if i["unit_no"] == unit_no)
        assert it["refunds"], f"{unit_no} 缺少退款单"
        rf_id = it["refunds"][0]["id"]
        rr = client.post(f"/api/finance/refunds/{rf_id}/submit", headers=_h(fin),
                         json={"pay_mode": "SUCCESS"})
        assert rr.status_code == 200, rr.text
        assert rr.json()["refund"]["status"] == "SUCCESS"

    d = client.post(f"/api/mw/orgs/{oid}/refresh", headers=_h(fin), json={}).json()
    assert d["org"]["status"] == "COMPLETED"
    assert d["cost"]["segment_count"] == 3 and d["cost"]["total_fee_fen"] == 1400
    assert d["cost"]["first_leg_count"] == 1 and d["cost"]["internal_count"] == 2
    assert d["progress"]["all_terminal"] is True

    rep = client.get("/api/ops/reconcile", headers=_h(admin)).json()
    assert rep["ok"], [c for c in rep["checks"] if not c["ok"]]
