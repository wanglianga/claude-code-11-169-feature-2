"""HTTP API 路由：所有业务动作均委托 domain 服务（与演练剧本同一条代码路径）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db, domain, scenarios
from ..auth import Actor, current_actor, login

router = APIRouter(prefix="/api")


# ---------------------------------------------------------------- 错误处理辅助

def biz_error(e: domain.BusinessError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=e.status_code,
                        content={"detail": e.message, "code": e.code, "extra": e.extra})


# ---------------------------------------------------------------- 请求模型

class LoginIn(BaseModel):
    username: str
    password: str


class PurchaseIn(BaseModel):
    sku_key: str
    qty: int = Field(default=1, ge=1, le=99)


class ApplyIn(BaseModel):
    order_id: str
    unit_ids: list[str]
    type: str = Field(pattern="^(RETURN_REFUND|EXCHANGE)$")
    reason: str | None = None
    proof_text: str | None = None


class ProofIn(BaseModel):
    proof_text: str


class CancelIn(BaseModel):
    reason: str | None = None


class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(WAIT_RESTOCK|SWITCH_REFUND)$")


class CsDecisionIn(BaseModel):
    decision: str = Field(pattern="^(APPROVE|REJECT)$")
    note: str | None = None


class ProofRequestIn(BaseModel):
    note: str = "交付日期未知，请补充物流签收/交付凭证"


class HandoverIn(BaseModel):
    tracking_no: str | None = None


class InspectItemIn(BaseModel):
    item_id: str
    result: str = Field(pattern="^(PASS|WRONG_ITEM|MISSING|DAMAGED)$")
    note: str | None = None


class InspectIn(BaseModel):
    results: list[InspectItemIn]


class ReviewIn(BaseModel):
    decision: str = Field(pattern="^(CONFIRM|OVERTURN)$")
    note: str | None = None


class RefundPayIn(BaseModel):
    pay_mode: str = Field(default="SUCCESS", pattern="^(SUCCESS|LOST|FAILED)$")


class RestockIn(BaseModel):
    sku_key: str
    qty: int = Field(ge=1, le=9999)
    note: str | None = None


class InventoryAdjustIn(BaseModel):
    kind: str = "INVENTORY_CORRECTION"
    payload: dict
    note: str | None = None


class MoneyAdjustIn(BaseModel):
    reason: str
    amount_fen: int | None = Field(default=None, ge=1)


class AdjustReviewIn(BaseModel):
    decision: str = Field(pattern="^(APPROVE|REJECT)$")
    note: str | None = None


class ShipReplacementIn(BaseModel):
    item_ids: list[str] | None = None
    tracking_no: str | None = None


# ---------------------------------------------------------------- 认证与元信息

@router.get("/health")
def health():
    return {"ok": True, "service": "aftersales-exchange-drill", "protocol": "APPROVE_RESERVE_V1"}


@router.post("/auth/login")
def auth_login(body: LoginIn):
    return login(body.username, body.password)


@router.get("/auth/me")
def auth_me(actor: Actor = Depends(current_actor)):
    return {"id": actor.id, "username": actor.username, "name": actor.name, "role": actor.role}


@router.get("/meta/demo-accounts")
def demo_accounts():
    return {"password": "demo123", "accounts": [
        {"username": "lin", "role": "customer", "name": "林晓", "desc": "主顾客：有已交付订单（含超期/未知交付日期样例）"},
        {"username": "he", "role": "customer", "name": "何雨", "desc": "第二位顾客"},
        {"username": "cs01", "role": "cs", "name": "陈静", "desc": "客服：核资格、批准换货（形成预留）、要求补证"},
        {"username": "wh01", "role": "warehouse", "name": "王仓", "desc": "仓管：到场登记、逐件验收（原经办）"},
        {"username": "wh02", "role": "warehouse", "name": "李复核", "desc": "仓检争议非原经办复核"},
        {"username": "fin01", "role": "finance", "name": "钱进", "desc": "财务：退款发起/按号查询/调整付款"},
        {"username": "dp01", "role": "dispatch", "name": "赵发", "desc": "补发岗：替换件真实出库发货"},
        {"username": "cp01", "role": "consolidation", "name": "周集", "desc": "多仓退件集中点：核外包外观、拆包清点、按责任仓逐件内转、未申报物独立保管"},
        {"username": "whb01", "role": "warehouse", "name": "吴仓", "desc": "仓B（外设仓）仓管：多仓直寄/内转包实收与逐件验收"},
        {"username": "admin", "role": "admin", "name": "管理员", "desc": "演练管理：补货、调整审批、重置数据"},
    ]}


@router.get("/meta/protocol")
def protocol_meta():
    return {
        "implemented": "APPROVE_RESERVE_V1",
        "name_cn": "协议一：客服批准即预留（本应用落实的唯一库存协议）",
        "promise_moment": "客服批准换货与库存预留处于同一数据库事务：对精确 SKU 执行原子条件占用，"
                          "把替换件从可售(available=on_hand-reserved)转为预留(reserved+1)。预留≠出库。",
        "rules": [
            "批准时可售≥1：预留 ACTIVE，库存承诺即时形成；顾客随后寄回不影响该预留。",
            "批准时可售=0：预留 WAITING 并进入 FIFO 等待队列，页面明示『承诺尚未形成』，"
            "顾客须明确选择继续等补货或改退款，不假称批准保证现货。",
            "顾客撤销只释放本申请名下未消耗(ACTIVE/WAITING)的预留，并解锁具体件；释放触发等待队列分配。",
            "替换件真实出库时同时扣减 on_hand 与 reserved，预留转 CONSUMED；已发出的预留不可能再释放回可售。",
            "同型号不同规格是不同 SKU，库存与预留绝不按型号名混用；一张申请只能含同一精确规格的具体件。",
            "同一具体件任一时刻只能占用一张未结束售后申请（数据库状态守卫 + 唯一业务校验）。",
        ],
        "alternative": {
            "key": "AFTER_ACCEPTANCE_RESERVE_V2",
            "name_cn": "协议二：合格退件实际验收入仓后才争取替换库存（商家同样认可，本应用不实现其引擎，仅提供纯算对照）",
            "whatif_endpoint": "/api/drill/whatif/protocol-b",
        },
    }


# ---------------------------------------------------------------- 商品与订单

@router.get("/catalog/skus")
def catalog_skus(actor: Actor | None = Depends(current_actor)):
    return domain.inventory_list()


@router.post("/shop/orders")
def shop_order(body: PurchaseIn, actor: Actor = Depends(current_actor)):
    actor.require("customer", "admin")
    try:
        return domain.create_purchase(actor.id if actor.role == "customer" else "u_lin",
                                      body.sku_key, body.qty)
    except domain.BusinessError as e:
        return biz_error(e)


@router.get("/orders")
def list_orders(actor: Actor = Depends(current_actor)):
    if actor.role == "customer":
        return domain.list_orders(actor.id)
    return domain.list_orders()


@router.get("/orders/{order_id}")
def get_order(order_id: str, actor: Actor = Depends(current_actor)):
    orders = domain.list_orders()
    o = next((x for x in orders if x["id"] == order_id), None)
    if o is None:
        from fastapi import HTTPException
        raise HTTPException(404, "订单不存在")
    if actor.role == "customer" and o["customer_id"] != actor.id:
        from fastapi import HTTPException
        raise HTTPException(403, "只能查看本人订单")
    return o


# ---------------------------------------------------------------- 售后申请

@router.post("/rmas")
def create_rma(body: ApplyIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return domain.apply_rma(actor.id, body.order_id, body.unit_ids, body.type, body.reason, body.proof_text)
    except domain.BusinessError as e:
        return biz_error(e)


@router.get("/rmas")
def list_rmas(status: str | None = Query(default=None), actor: Actor = Depends(current_actor)):
    with db.txn() as conn:
        if actor.role == "customer":
            rows = conn.execute("SELECT * FROM rmas WHERE customer_id=? ORDER BY created_at DESC", (actor.id,)).fetchall()
        elif status:
            rows = conn.execute("SELECT * FROM rmas WHERE status=? ORDER BY created_at DESC", (status,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM rmas ORDER BY created_at DESC").fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["item_count"] = conn.execute("SELECT COUNT(*) n FROM rma_items WHERE rma_id=?", (r["id"],)).fetchone()["n"]
            result.append(d)
        return result


@router.get("/rmas/{rma_id}")
def get_rma(rma_id: str, actor: Actor = Depends(current_actor)):
    try:
        d = domain.rma_detail(rma_id)
    except domain.BusinessError as e:
        return biz_error(e)
    if actor.role == "customer" and d["customer_id"] != actor.id:
        from fastapi import HTTPException
        raise HTTPException(403, "只能查看本人售后单")
    return d


@router.post("/rmas/{rma_id}/proof")
def rma_proof(rma_id: str, body: ProofIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return domain.submit_proof(rma_id, body.proof_text, actor.id)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/rmas/{rma_id}/cancel")
def rma_cancel(rma_id: str, body: CancelIn, actor: Actor = Depends(current_actor)):
    try:
        return domain.cancel_rma(rma_id, actor.id, body.reason, actor_role=actor.role)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/rmas/{rma_id}/decision")
def rma_decision(rma_id: str, body: DecisionIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return domain.customer_decision(rma_id, body.decision, actor.id)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/rmas/{rma_id}/request-refund")
def rma_request_refund(rma_id: str, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return domain.customer_request_refund(rma_id, actor.id)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/rmas/{rma_id}/return-handover")
def rma_handover(rma_id: str, body: HandoverIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return domain.register_return_handover(rma_id, body.tracking_no, actor.id)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/rmas/{rma_id}/cs-decision")
def rma_cs_decision(rma_id: str, body: CsDecisionIn, actor: Actor = Depends(current_actor)):
    actor.require("cs")
    try:
        return domain.cs_decide(rma_id, body.decision, actor.id, body.note)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/rmas/{rma_id}/cs-proof-request")
def rma_cs_proof(rma_id: str, body: ProofRequestIn, actor: Actor = Depends(current_actor)):
    actor.require("cs")
    try:
        return domain.cs_request_proof(rma_id, body.note, actor.id)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/rmas/{rma_id}/inspect")
def rma_inspect(rma_id: str, body: InspectIn, actor: Actor = Depends(current_actor)):
    actor.require("warehouse")
    try:
        return domain.submit_inspection(rma_id, [i.model_dump() for i in body.results], actor.id)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/reviews/{case_id}/decide")
def review_decide(case_id: str, body: ReviewIn, actor: Actor = Depends(current_actor)):
    actor.require("warehouse")
    try:
        return domain.review_dispute(case_id, body.decision, actor.id, body.note)
    except domain.BusinessError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 承运演练端

@router.post("/sim/return-shipments/{shipment_id}/arrive")
def sim_return_arrive(shipment_id: str, actor: Actor = Depends(current_actor)):
    actor.require("warehouse", "cs")
    try:
        return domain.arrive_return_shipment(shipment_id, actor.id)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/sim/shipments/{shipment_id}/deliver")
def sim_shipment_deliver(shipment_id: str, actor: Actor = Depends(current_actor)):
    actor.require("dispatch", "warehouse", "admin")
    try:
        return domain.deliver_shipment(shipment_id, actor.id)
    except domain.BusinessError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 财务

@router.get("/finance/refunds")
def finance_refunds(status: str | None = None, actor: Actor = Depends(current_actor)):
    actor.require("finance", "cs")
    return domain.list_refunds(status)


@router.post("/finance/refunds/{refund_id}/submit")
def finance_refund_submit(refund_id: str, body: RefundPayIn, actor: Actor = Depends(current_actor)):
    actor.require("finance")
    try:
        return domain.submit_refund(refund_id, actor.id, body.pay_mode)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/finance/refunds/{refund_id}/query")
def finance_refund_query(refund_id: str, actor: Actor = Depends(current_actor)):
    actor.require("finance")
    try:
        return domain.query_refund(refund_id, actor.id)
    except domain.BusinessError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 调整

@router.get("/adjustments")
def list_adjustments(status: str | None = None, actor: Actor = Depends(current_actor)):
    return domain.list_adjustments(status)


@router.post("/rmas/{rma_id}/money-adjustment")
def create_money_adjustment(rma_id: str, body: MoneyAdjustIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        rma = domain.rma_detail(rma_id)
        amount = body.amount_fen or sum(i["unit_price_fen"] for i in rma["items"])
        return domain.propose_adjustment("MONEY_ADJUST",
                                         {"rma_id": rma_id, "amount_fen": amount, "reason": body.reason},
                                         actor.id, body.reason, ref_type="rma", ref_id=rma_id)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/ops/inventory-adjustments")
def create_inventory_adjustment(body: InventoryAdjustIn, actor: Actor = Depends(current_actor)):
    actor.require("warehouse", "admin")
    return domain.propose_adjustment(body.kind, body.payload, actor.id, body.note)


@router.post("/adjustments/{adj_id}/review")
def review_adjustment(adj_id: str, body: AdjustReviewIn, actor: Actor = Depends(current_actor)):
    actor.require("cs")
    try:
        return domain.review_adjustment(adj_id, body.decision, actor.id, body.note)
    except domain.BusinessError as e:
        return biz_error(e)


@router.post("/adjustments/{adj_id}/execute")
def execute_adjustment(adj_id: str, actor: Actor = Depends(current_actor)):
    actor.require("finance", "warehouse", "admin")
    try:
        return domain.execute_adjustment(adj_id, actor.id)
    except domain.BusinessError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 补发 / 库存运营

@router.post("/rmas/{rma_id}/ship-replacement")
def ship_replacement(rma_id: str, body: ShipReplacementIn, actor: Actor = Depends(current_actor)):
    actor.require("dispatch")
    try:
        return domain.ship_replacement(rma_id, actor.id, body.item_ids, tracking_no=body.tracking_no)
    except domain.BusinessError as e:
        return biz_error(e)


@router.get("/ops/inventory")
def ops_inventory(actor: Actor = Depends(current_actor)):
    return domain.inventory_list()


@router.get("/ops/ledger")
def ops_ledger(sku_key: str | None = None, limit: int = 200, actor: Actor = Depends(current_actor)):
    return domain.ledger_list(sku_key, limit)


@router.post("/ops/restock")
def ops_restock(body: RestockIn, actor: Actor = Depends(current_actor)):
    actor.require("admin", "dispatch", "warehouse")
    try:
        return domain.restock(body.sku_key, body.qty, actor.id, note=body.note or "演练补货入库")
    except domain.BusinessError as e:
        return biz_error(e)


@router.get("/ops/waitlist")
def ops_waitlist(actor: Actor = Depends(current_actor)):
    with db.txn() as conn:
        return db.rows_to_dicts(conn.execute("SELECT * FROM waitlist ORDER BY created_at").fetchall())


@router.get("/ops/reconcile")
def ops_reconcile(actor: Actor = Depends(current_actor)):
    return domain.reconcile()


@router.get("/workbench")
def workbench(actor: Actor = Depends(current_actor)):
    return domain.workbench()


@router.post("/admin/reset")
def admin_reset(actor: Actor = Depends(current_actor)):
    actor.require("admin")
    db.reset_database()
    return {"ok": True, "message": "演示数据已重置为初始种子"}


# ---------------------------------------------------------------- 演练中心

@router.get("/drill/scenarios")
def drill_scenarios(actor: Actor | None = Depends(current_actor)):
    return [{"key": k, "title": scenarios.META[k][0], "description": scenarios.META[k][1]}
            for k in scenarios.SCENARIO_KEYS]


@router.post("/drill/run/{key}")
def drill_run(key: str, actor: Actor = Depends(current_actor)):
    if key not in scenarios.RUNNERS:
        from fastapi import HTTPException
        raise HTTPException(404, f"未知剧本: {key}")
    return scenarios.run(key)


@router.post("/drill/run-all")
def drill_run_all(actor: Actor = Depends(current_actor)):
    return {"summaries": scenarios.run_all()}


@router.get("/drill/runs")
def drill_runs(actor: Actor = Depends(current_actor)):
    return scenarios.list_runs()


@router.get("/drill/whatif/protocol-b")
def drill_whatif_b(actor: Actor | None = Depends(current_actor)):
    return scenarios.protocol_b_whatif()
