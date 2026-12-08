"""多仓退件组织 API：所有动作委托 app.mw 领域服务（与演练剧本同一条代码路径）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import db, mw
from ..auth import Actor, current_actor

router = APIRouter(prefix="/api/mw", tags=["multi-warehouse-returns"])


def biz_error(e: Exception) -> JSONResponse:
    if isinstance(e, mw.MwError):
        return JSONResponse(status_code=e.status_code,
                            content={"detail": e.message, "code": e.code, "extra": e.extra})
    raise e


def _org_customer_id(org_id: str) -> str:
    with db.txn() as conn:
        r = conn.execute("SELECT customer_id FROM mw_orgs WHERE id=?", (org_id,)).fetchone()
    if r is None:
        raise HTTPException(404, f"多仓退件组织单不存在: {org_id}")
    return r["customer_id"]


def _require_org_access(actor: Actor, org_id: str) -> None:
    cid = _org_customer_id(org_id)
    if actor.role == "customer" and cid != actor.id:
        raise HTTPException(403, "只能查看/操作本人的多仓退件组织")


def _pkg_org(pkg_id: str) -> str:
    with db.txn() as conn:
        r = conn.execute("SELECT org_id FROM mw_packages WHERE id=?", (pkg_id,)).fetchone()
    if r is None:
        raise HTTPException(404, "包裹不存在")
    return r["org_id"]


def _seg_org(seg_id: str) -> str:
    with db.txn() as conn:
        r = conn.execute("SELECT org_id FROM mw_segments WHERE id=?", (seg_id,)).fetchone()
    if r is None:
        raise HTTPException(404, "承运段不存在")
    return r["org_id"]


def _hold_org(hold_id: str) -> str:
    with db.txn() as conn:
        r = conn.execute("SELECT org_id FROM mw_holds WHERE id=?", (hold_id,)).fetchone()
    if r is None:
        raise HTTPException(404, "保管记录不存在")
    return r["org_id"]


def _inv_org(inv_id: str) -> str:
    with db.txn() as conn:
        r = conn.execute("SELECT org_id FROM mw_investigations WHERE id=?", (inv_id,)).fetchone()
    if r is None:
        raise HTTPException(404, "核查单不存在")
    return r["org_id"]


# ---------------------------------------------------------------- 请求模型

class AssignmentIn(BaseModel):
    unit_id: str
    warehouse_id: str
    resolution: str = Field(default="RETURN_REFUND", pattern="^(RETURN_REFUND|EXCHANGE)$")


class CreateOrgIn(BaseModel):
    order_id: str
    route_mode: str = Field(pattern="^(CONSOLIDATED|DIRECT)$")
    assignments: list[AssignmentIn]
    note: str | None = None
    customer_id: str | None = None  # 仅 admin 可代顾客驱动种子演示


class ApproveIn(BaseModel):
    note: str | None = None


class CreatePackageIn(BaseModel):
    role: str = Field(pattern="^(CUSTOMER_OUTER|DIRECT_OUTER|TRANSFER_INNER|REROUTE)$")
    to_node_id: str
    from_node_id: str | None = None
    item_ids: list[str] | None = None
    label: str | None = None
    note: str | None = None


class PackIn(BaseModel):
    item_ids: list[str]


class HandoverIn(BaseModel):
    tracking_no: str | None = None
    carrier: str | None = None


class ExtraItemIn(BaseModel):
    desc: str
    sku_hint: str | None = None
    note: str | None = None


class UnpackIn(BaseModel):
    taken_item_ids: list[str]
    remaining_item_ids: list[str] | None = None
    extra_items: list[ExtraItemIn] | None = None
    note: str | None = None


class InspectItemIn(BaseModel):
    org_item_id: str
    result: str = Field(pattern="^(PASS|WRONG_ITEM|MISSING|DAMAGED)$")
    note: str | None = None


class InspectIn(BaseModel):
    results: list[InspectItemIn]


class RerouteIn(BaseModel):
    note: str | None = None


class ResolveHoldIn(BaseModel):
    status: str = Field(default="RELEASED", pattern="^(RELEASED|RESOLVED)$")
    note: str | None = None


class InvestigationIn(BaseModel):
    org_id: str | None = None
    reason: str = Field(pattern="^(OUTER_SHORT|INNER_LOST|RECEIPT_UNKNOWN|PACK_CONFLICT|MISROUTE)$")
    scope_item_ids: list[str]
    segment_id: str | None = None
    package_id: str | None = None
    note: str | None = None


class InvestigationUpdateIn(BaseModel):
    status: str = Field(pattern="^(INVESTIGATING|RESOLVED_FOUND|RESOLVED_CLOSED)$")
    findings: str | None = None
    note: str | None = None


# ---------------------------------------------------------------- 元信息与工作台

@router.get("/meta")
def mw_meta(actor: Actor = Depends(current_actor)):
    return mw.tariff_meta()


@router.get("/workbench")
def mw_workbench(actor: Actor = Depends(current_actor)):
    return mw.mw_workbench()


@router.get("/orgs")
def list_orgs(actor: Actor = Depends(current_actor)):
    if actor.role == "customer":
        return mw.list_orgs(actor.id)
    return mw.list_orgs()


@router.post("/orgs")
def create_org(body: CreateOrgIn, actor: Actor = Depends(current_actor)):
    actor.require("customer", "admin")
    customer_id = actor.id
    if actor.role == "admin":
        customer_id = body.customer_id or "u_lin"
    try:
        return mw.create_org(customer_id, body.order_id, body.route_mode,
                             [a.model_dump() for a in body.assignments], note=body.note)
    except mw.MwError as e:
        return biz_error(e)


@router.get("/orgs/{org_id}")
def get_org(org_id: str, actor: Actor = Depends(current_actor)):
    try:
        d = mw.mw_detail(org_id)
    except mw.MwError as e:
        return biz_error(e)
    if actor.role == "customer" and d["org"]["customer_id"] != actor.id:
        raise HTTPException(403, "只能查看本人的多仓退件组织")
    return d


@router.post("/orgs/{org_id}/approve")
def approve_org(org_id: str, body: ApproveIn, actor: Actor = Depends(current_actor)):
    actor.require("cs", "admin")
    try:
        return mw.approve_org(org_id, actor.id, note=body.note)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/orgs/{org_id}/inner-transfers")
def inner_transfers(org_id: str, actor: Actor = Depends(current_actor)):
    actor.require("consolidation", "admin")
    _require_org_access(actor, org_id)
    try:
        return mw.create_inner_transfers(org_id, actor.id)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/orgs/{org_id}/sort-dispatch")
def sort_dispatch(org_id: str, actor: Actor = Depends(current_actor)):
    actor.require("consolidation", "admin")
    _require_org_access(actor, org_id)
    try:
        return mw.cp_sort_and_dispatch(org_id, actor.id)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/orgs/{org_id}/inspect")
def mw_inspect(org_id: str, body: InspectIn, actor: Actor = Depends(current_actor)):
    actor.require("warehouse", "admin")
    try:
        return mw.submit_mw_inspection(org_id, [r.model_dump() for r in body.results], actor.id)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/orgs/{org_id}/refresh")
def refresh_org(org_id: str, actor: Actor = Depends(current_actor)):
    try:
        return mw.refresh_org(org_id)
    except mw.MwError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 包裹动作

@router.post("/orgs/{org_id}/packages")
def create_package(org_id: str, body: CreatePackageIn, actor: Actor = Depends(current_actor)):
    _require_org_access(actor, org_id)
    try:
        return mw.create_package(org_id, body.role, to_node_id=body.to_node_id,
                                 item_ids=body.item_ids, from_node_id=body.from_node_id,
                                 label=body.label, actor_id=actor.id, note=body.note)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/packages/{pkg_id}/pack")
def pack_package(pkg_id: str, body: PackIn, actor: Actor = Depends(current_actor)):
    org_id = _pkg_org(pkg_id)
    _require_org_access(actor, org_id)
    try:
        return mw.pack_items(pkg_id, body.item_ids, actor.id)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/packages/{pkg_id}/seal")
def seal_package(pkg_id: str, actor: Actor = Depends(current_actor)):
    org_id = _pkg_org(pkg_id)
    _require_org_access(actor, org_id)
    try:
        return mw.seal_package(pkg_id, actor.id)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/packages/{pkg_id}/handover")
def handover_package(pkg_id: str, body: HandoverIn, actor: Actor = Depends(current_actor)):
    org_id = _pkg_org(pkg_id)
    _require_org_access(actor, org_id)
    try:
        return mw.handover_package(pkg_id, actor.id, tracking_no=body.tracking_no, carrier=body.carrier)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/packages/{pkg_id}/unpack")
def unpack_package(pkg_id: str, body: UnpackIn, actor: Actor = Depends(current_actor)):
    actor.require("consolidation", "warehouse", "admin")
    org_id = _pkg_org(pkg_id)
    _require_org_access(actor, org_id)
    try:
        return mw.unpack_package(
            pkg_id, taken_item_ids=body.taken_item_ids,
            remaining_item_ids=body.remaining_item_ids,
            extra_items=[e.model_dump() for e in (body.extra_items or [])],
            note=body.note, actor_id=actor.id)
    except mw.MwError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 承运段演练

@router.post("/segments/{seg_id}/arrive")
def segment_arrive(seg_id: str, actor: Actor = Depends(current_actor)):
    actor.require("consolidation", "warehouse", "admin", "cs")
    try:
        return mw.register_segment_arrival(seg_id, actor.id)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/segments/{seg_id}/receipt-loss")
def segment_receipt_loss(seg_id: str, actor: Actor = Depends(current_actor)):
    actor.require("consolidation", "warehouse", "admin", "cs")
    try:
        return mw.sim_receipt_loss(seg_id, actor.id)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/segments/{seg_id}/query")
def segment_query(seg_id: str, actor: Actor = Depends(current_actor)):
    actor.require("consolidation", "warehouse", "admin", "cs", "customer")
    try:
        return mw.query_segment_receipt(seg_id, actor.id)
    except mw.MwError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 保管 / 改运 / 核查

@router.post("/holds/{hold_id}/reroute")
def hold_reroute(hold_id: str, body: RerouteIn, actor: Actor = Depends(current_actor)):
    actor.require("cs", "admin")
    try:
        return mw.approve_reroute(hold_id, actor.id, note=body.note)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/holds/{hold_id}/resolve")
def hold_resolve(hold_id: str, body: ResolveHoldIn, actor: Actor = Depends(current_actor)):
    actor.require("consolidation", "warehouse", "admin")
    try:
        return mw.resolve_hold(hold_id, actor.id, status=body.status, note=body.note)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/investigations")
def open_investigation(body: InvestigationIn, actor: Actor = Depends(current_actor)):
    actor.require("consolidation", "warehouse", "cs", "admin")
    org_id = body.org_id
    if not org_id and body.package_id:
        org_id = _pkg_org(body.package_id)
    elif not org_id and body.segment_id:
        org_id = _seg_org(body.segment_id)
    if not org_id:
        raise HTTPException(400, "发起核查必须提供 org_id 或关联 package_id/segment_id")
    _require_org_access(actor, org_id)
    try:
        return mw.open_investigation(org_id, body.reason, body.scope_item_ids, actor.id,
                                     segment_id=body.segment_id, package_id=body.package_id, note=body.note)
    except mw.MwError as e:
        return biz_error(e)


@router.post("/investigations/{inv_id}/update")
def update_investigation(inv_id: str, body: InvestigationUpdateIn, actor: Actor = Depends(current_actor)):
    actor.require("consolidation", "warehouse", "cs", "admin")
    try:
        return mw.update_investigation(inv_id, body.status, actor.id, findings=body.findings, note=body.note)
    except mw.MwError as e:
        return biz_error(e)
