// 统一 API 客户端：令牌存 localStorage，错误归一化为 ApiError。
const TOKEN_KEY = 'aftersales_token'
const USER_KEY = 'aftersales_user'

export interface UserInfo {
  id: string
  username: string
  name: string
  role: 'customer' | 'cs' | 'warehouse' | 'finance' | 'dispatch' | 'consolidation' | 'admin'
  note?: string
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY)
}
export function saveAuth(token: string, user: UserInfo) {
  localStorage.setItem(TOKEN_KEY, token)
  localStorage.setItem(USER_KEY, JSON.stringify(user))
}
export function getUser(): UserInfo | null {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) || 'null')
  } catch {
    return null
  }
}
export function clearAuth() {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}

export class ApiError extends Error {
  status: number
  code?: string
  extra?: any
  constructor(status: number, message: string, code?: string, extra?: any) {
    super(message)
    this.status = status
    this.code = code
    this.extra = extra
  }
}

async function request<T = any>(method: string, path: string, body?: any): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  const resp = await fetch(`/api${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await resp.text()
  let data: any = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = { detail: text }
  }
  if (!resp.ok) {
    const detail = data?.detail
    const message = typeof detail === 'string' ? detail : detail?.message || `请求失败 (${resp.status})`
    throw new ApiError(resp.status, message, data?.code, data?.extra)
  }
  return data as T
}

export const api = {
  get: <T = any>(path: string) => request<T>('GET', path),
  post: <T = any>(path: string, body?: any) => request<T>('POST', path, body ?? {}),
  login: (username: string, password: string) =>
    request<{ token: string; user: UserInfo }>('POST', '/auth/login', { username, password }),
  demoAccounts: () => api.get<{ password: string; accounts: any[] }>('/meta/demo-accounts'),
  protocol: () => api.get<any>('/meta/protocol'),
  skus: () => api.get<any[]>('/catalog/skus'),
  purchase: (sku_key: string, qty = 1) => api.post('/shop/orders', { sku_key, qty }),
  orders: () => api.get<any[]>('/orders'),
  rmas: (status?: string) => api.get<any[]>(`/rmas${status ? `?status=${encodeURIComponent(status)}` : ''}`),
  rma: (id: string) => api.get<any>(`/rmas/${id}`),
  apply: (body: any) => api.post('/rmas', body),
  proof: (id: string, proof_text: string) => api.post(`/rmas/${id}/proof`, { proof_text }),
  cancel: (id: string, reason?: string) => api.post(`/rmas/${id}/cancel`, { reason }),
  decision: (id: string, decision: 'WAIT_RESTOCK' | 'SWITCH_REFUND') =>
    api.post(`/rmas/${id}/decision`, { decision }),
  requestRefund: (id: string) => api.post(`/rmas/${id}/request-refund`),
  handover: (id: string, tracking_no?: string) => api.post(`/rmas/${id}/return-handover`, { tracking_no }),
  csDecision: (id: string, decision: 'APPROVE' | 'REJECT', note?: string) =>
    api.post(`/rmas/${id}/cs-decision`, { decision, note }),
  csProofRequest: (id: string, note: string) => api.post(`/rmas/${id}/cs-proof-request`, { note }),
  inspect: (id: string, results: any[]) => api.post(`/rmas/${id}/inspect`, { results }),
  review: (caseId: string, decision: 'CONFIRM' | 'OVERTURN', note?: string) =>
    api.post(`/reviews/${caseId}/decide`, { decision, note }),
  returnArrive: (sid: string) => api.post(`/sim/return-shipments/${sid}/arrive`),
  shipmentDeliver: (sid: string) => api.post(`/sim/shipments/${sid}/deliver`),
  refunds: (status?: string) => api.get<any[]>(`/finance/refunds${status ? `?status=${status}` : ''}`),
  refundSubmit: (id: string, pay_mode: string) => api.post(`/finance/refunds/${id}/submit`, { pay_mode }),
  refundQuery: (id: string) => api.post(`/finance/refunds/${id}/query`),
  adjustments: (status?: string) => api.get<any[]>(`/adjustments${status ? `?status=${status}` : ''}`),
  moneyAdjustment: (rmaId: string, reason: string, amount_fen?: number) =>
    api.post(`/rmas/${rmaId}/money-adjustment`, { reason, amount_fen }),
  inventoryAdjustment: (kind: string, payload: any, note?: string) =>
    api.post('/ops/inventory-adjustments', { kind, payload, note }),
  reviewAdjustment: (id: string, decision: 'APPROVE' | 'REJECT', note?: string) =>
    api.post(`/adjustments/${id}/review`, { decision, note }),
  executeAdjustment: (id: string) => api.post(`/adjustments/${id}/execute`),
  shipReplacement: (id: string, body?: any) => api.post(`/rmas/${id}/ship-replacement`, body ?? {}),
  inventory: () => api.get<any[]>('/ops/inventory'),
  ledger: (sku?: string) => api.get<any[]>(`/ops/ledger${sku ? `?sku_key=${encodeURIComponent(sku)}` : ''}`),
  restock: (sku_key: string, qty: number, note?: string) => api.post('/ops/restock', { sku_key, qty, note }),
  waitlist: () => api.get<any[]>('/ops/waitlist'),
  reconcile: () => api.get<any>('/ops/reconcile'),
  workbench: () => api.get<any>('/workbench'),
  reset: () => api.post('/admin/reset'),
  scenarios: () => api.get<any[]>('/drill/scenarios'),
  runScenario: (key: string) => api.post<any>(`/drill/run/${key}`),
  runAll: () => api.post<any>('/drill/run-all'),
  drillRuns: () => api.get<any[]>('/drill/runs'),
  whatifB: () => api.get<any>('/drill/whatif/protocol-b'),
  // ------------------------------------------------------------ 多仓退件组织
  mwMeta: () => api.get<any>('/mw/meta'),
  mwWorkbench: () => api.get<any>('/mw/workbench'),
  mwOrgs: () => api.get<any[]>('/mw/orgs'),
  mwOrg: (id: string) => api.get<any>(`/mw/orgs/${id}`),
  mwCreate: (body: any) => api.post<any>('/mw/orgs', body),
  mwApprove: (id: string, note?: string) => api.post(`/mw/orgs/${id}/approve`, { note }),
  mwInnerTransfers: (id: string) => api.post(`/mw/orgs/${id}/inner-transfers`, {}),
  mwSortDispatch: (id: string) => api.post(`/mw/orgs/${id}/sort-dispatch`, {}),
  mwInspect: (id: string, results: any[]) => api.post(`/mw/orgs/${id}/inspect`, { results }),
  mwRefresh: (id: string) => api.post(`/mw/orgs/${id}/refresh`, {}),
  mwCreatePackage: (orgId: string, body: any) => api.post(`/mw/orgs/${orgId}/packages`, body),
  mwPack: (pkgId: string, itemIds: string[]) => api.post(`/mw/packages/${pkgId}/pack`, { item_ids: itemIds }),
  mwSeal: (pkgId: string) => api.post(`/mw/packages/${pkgId}/seal`, {}),
  mwHandover: (pkgId: string, trackingNo?: string) =>
    api.post(`/mw/packages/${pkgId}/handover`, { tracking_no: trackingNo || null }),
  mwUnpack: (pkgId: string, body: any) => api.post(`/mw/packages/${pkgId}/unpack`, body),
  mwSegArrive: (segId: string) => api.post(`/mw/segments/${segId}/arrive`, {}),
  mwSegLoss: (segId: string) => api.post(`/mw/segments/${segId}/receipt-loss`, {}),
  mwSegQuery: (segId: string) => api.post(`/mw/segments/${segId}/query`, {}),
  mwReroute: (holdId: string, note?: string) => api.post(`/mw/holds/${holdId}/reroute`, { note }),
  mwResolveHold: (holdId: string, status: string, note?: string) =>
    api.post(`/mw/holds/${holdId}/resolve`, { status, note }),
  mwOpenInv: (body: any) => api.post('/mw/investigations', body),
  mwUpdateInv: (invId: string, body: any) => api.post(`/mw/investigations/${invId}/update`, body),
}

// ------------------------------------------------------------ 多仓字典

export const MW_ROUTE_LABEL: Record<string, { label: string; tone: string }> = {
  CONSOLIDATED: { label: '合包经集中点', tone: 'violet' },
  DIRECT: { label: '按责任仓直寄', tone: 'cyan' },
}

export const MW_ORG_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  DRAFT: { label: '草稿', tone: 'gray' },
  GUIDE_READY: { label: '已核准·待装包', tone: 'blue' },
  IN_PROGRESS: { label: '实物流转中', tone: 'cyan' },
  PARTIAL_DONE: { label: '部分仓已处理', tone: 'amber' },
  COMPLETED: { label: '多仓全部完结', tone: 'green' },
}

export const MW_PKG_ROLE_LABEL: Record<string, string> = {
  CUSTOMER_OUTER: '顾客合包外包',
  DIRECT_OUTER: '顾客直寄包',
  TRANSFER_INNER: '集中点内包',
  REROUTE: '获准改运包',
}

export const MW_PKG_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  CREATED: { label: '已建包', tone: 'gray' },
  PACKED: { label: '已装包', tone: 'blue' },
  SEALED: { label: '已封包', tone: 'blue' },
  HANDED_OVER: { label: '已交承运', tone: 'cyan' },
  RECEIVED: { label: '已签收到场', tone: 'amber' },
  UNPACKED: { label: '已拆包', tone: 'green' },
  CANCELLED: { label: '已取消/丢失', tone: 'red' },
}

export const MW_SEG_TYPE_LABEL: Record<string, string> = {
  FIRST_LEG: '首程外包',
  INTERNAL_TRANSFER: '集中点内转',
  REROUTE: '获准改运',
}

export const MW_SEG_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  CREATED: { label: '已建段', tone: 'gray' },
  HANDED_OVER: { label: '承运在途', tone: 'cyan' },
  RECEIVED: { label: '已签收', tone: 'green' },
  CANCELLED: { label: '已取消', tone: 'gray' },
  LOST: { label: '确认丢失', tone: 'red' },
}

export const MW_RECEIPT_LABEL: Record<string, { label: string; tone: string }> = {
  NONE: { label: '无回执', tone: 'gray' },
  UNKNOWN: { label: '回执未知·待查询', tone: 'orange' },
  SIGNED: { label: '回执已签', tone: 'green' },
}

export const MW_CUSTODY_LABEL: Record<string, string> = {
  CUSTOMER: '顾客处·已获准待装',
  PACKED: '已装入包裹·待交寄',
  IN_FIRST_LEG: '首程承运在途',
  AT_CP: '集中点已取出·保管中',
  SHORT_MISSING: '拆包未见·短少/丢失待查',
  IN_TRANSFER: '集中点内转在途',
  AT_WRONG_RECEIVED: '错寄包裹已到错仓',
  HELD_WRONG: '错仓保件占用·待改运',
  REROUTING: '获准改运在途',
  AT_RESPONSIBLE_WH: '责任仓已实收·待验收',
  INSPECTED: '责任仓已质量验收',
  TERMINAL: '商业处理已完结',
}

export const MW_HOLD_KIND_LABEL: Record<string, { label: string; tone: string }> = {
  EXTRA_UNDECLARED: { label: '未申报额外物·独立保管', tone: 'orange' },
  MISROUTED: { label: '错寄件·保占用待改运', tone: 'red' },
}

export const MW_HOLD_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  HELD: { label: '保管中', tone: 'amber' },
  REROUTED: { label: '已获准改运', tone: 'blue' },
  RELEASED: { label: '已认领/退回', tone: 'green' },
  RESOLVED: { label: '已结案', tone: 'gray' },
}

export const MW_INV_REASON_LABEL: Record<string, string> = {
  OUTER_SHORT: '外包已收·内件短少',
  INNER_LOST: '内包丢失',
  RECEIPT_UNKNOWN: '分拨回执未知',
  PACK_CONFLICT: '装包身份冲突',
  MISROUTE: '错寄核查',
}

export const MW_INV_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  OPEN: { label: '核查中', tone: 'orange' },
  INVESTIGATING: { label: '调查中', tone: 'blue' },
  RESOLVED_FOUND: { label: '已查明·找到', tone: 'green' },
  RESOLVED_CLOSED: { label: '核查结案', tone: 'gray' },
}

export const MW_EVENT_ACTION_LABEL: Record<string, string> = {
  MW_ORG_CREATED: '创建多仓组织',
  MW_ORG_APPROVED: '客服核准多仓组织',
  PACKAGE_CREATED: '创建包裹',
  PACKAGE_PACKED: '记录实际装包',
  PACKAGE_SEALED: '封包',
  SEGMENT_HANDOVER: '承运段交寄',
  SEGMENT_ARRIVED: '承运段签收到场',
  SEGMENT_RECEIPT_UNKNOWN: '签收回执未知',
  SEGMENT_QUERY: '承运回执查询',
  SEGMENT_RECEIPT_QUERY_RESOLVED: '回执查询确认',
  SEGMENT_LOST: '承运段确认丢失',
  PACKAGE_UNPACKED: '拆包记录',
  UNPACK_TAKEN_AT_CP: '集中点取出',
  UNPACK_REMAINING: '拆包剩余件',
  UNPACK_MISSING: '拆包未见短少',
  EXTRA_ITEM_HELD: '额外未申报物保管',
  WH_ITEM_RECEIVED: '责任仓实收',
  WRONG_WAREHOUSE_HOLD: '错仓保件占用',
  CP_SORT_CREATE_INNER: '集中点分拨生成内包',
  REROUTE_APPROVED: '获准改运',
  EXTRA_HOLD_RESOLVED: '额外物处置',
  MISROUTED_HOLD_RESOLVED: '错寄保管处置',
  INVESTIGATION_OPENED: '发起物流核查',
  INVESTIGATION_UPDATE: '核查进展',
  MW_WH_INSPECT_SUBMITTED: '各仓质量验收',
}

// ------------------------------------------------------------ 格式化

export function fen(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  return `¥${(n / 100).toFixed(2)}`
}

export function fmtTime(ts?: string | null): string {
  if (!ts) return '—'
  return ts.replace('T', ' ').slice(0, 16)
}

export const RMA_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  SUBMITTED: { label: '待客服核资格', tone: 'blue' },
  NEED_PROOF: { label: '待顾客补交付凭证', tone: 'amber' },
  CS_REJECTED: { label: '客服驳回', tone: 'red' },
  AWAIT_RETURN: { label: '已批准·待顾客交寄', tone: 'blue' },
  RETURN_IN_TRANSIT: { label: '退件在途', tone: 'cyan' },
  RETURN_ARRIVED: { label: '包裹到场·待验收', tone: 'amber' },
  DISPUTE_REVIEW: { label: '仓检差异·复核中', tone: 'orange' },
  INSPECTED_PASSED: { label: '验收合格', tone: 'green' },
  REPLACEMENT_READY: { label: '替换待补发', tone: 'violet' },
  REPLACEMENT_SHIPPED: { label: '替换已发货', tone: 'cyan' },
  WAIT_REPLACEMENT_STOCK: { label: '替换缺货·待选择', tone: 'amber' },
  REFUND_PENDING: { label: '待财务退款', tone: 'violet' },
  COMPLETED: { label: '已办结', tone: 'green' },
  CANCELLED: { label: '已撤销', tone: 'gray' },
  DISPUTE_RESOLVED: { label: '差异处理完结', tone: 'gray' },
}

export const INSPECT_LABEL: Record<string, string> = {
  PENDING: '待验收', PASSED: '合格', WRONG_ITEM: '错物/规格不符', MISSING: '少件/未见', DAMAGED: '损坏',
}

export const REFUND_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  DRAFT: { label: '待发起', tone: 'gray' },
  PAYING: { label: '支付中', tone: 'blue' },
  SUCCESS: { label: '退款成功', tone: 'green' },
  UNKNOWN: { label: '回执未知·待查询', tone: 'orange' },
  FAILED: { label: '支付失败', tone: 'red' },
  CANCELLED: { label: '已取消', tone: 'gray' },
}

export const RSV_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  ACTIVE: { label: '已预留（承诺形成）', tone: 'violet' },
  WAITING: { label: '等待库存（未承诺）', tone: 'amber' },
  RELEASED: { label: '已释放', tone: 'gray' },
  CONSUMED: { label: '已出库消耗', tone: 'green' },
}

export const SHIP_STATUS_LABEL: Record<string, string> = {
  CREATED: '已建单', HANDED_OVER: '已交承运/揽收', ARRIVED: '已到场', DELIVERED: '已妥投', CANCELLED: '已取消',
}

export const ACTION_LABEL: Record<string, string> = {
  APPLY: '提交申请', PROOF_SUBMIT: '提交补证', CS_REQUEST_PROOF: '客服要求补证', CS_APPROVE: '客服批准',
  CS_REJECT: '客服驳回', RESERVE_ACTIVE: '替换件预留', RESERVE_WAITING: '登记库存等待', RESERVE_ALLOCATED: '等待队列分配预留',
  RETURN_HANDOVER: '顾客交寄', PACKAGE_ARRIVED: '包裹到场', INSPECT_PASS: '验收合格', INSPECT_DISCREPANCY: '验收不符',
  REVIEW_CONFIRM: '复核维持不符', REVIEW_OVERTURN: '复核改判合格', CANCEL: '撤销申请',
  CUSTOMER_WAIT_RESTOCK: '顾客选择等补货', SWITCH_TO_REFUND: '顾客选择改退款',
  REFUND_DRAFT: '生成退款单', REFUND_PAID: '退款成功', PAY_RESULT_UNKNOWN: '支付回执丢失',
  REFUND_PAID_VIA_QUERY: '按退款号查询确认', REFUND_PAY_FAILED: '退款失败',
  REPLACEMENT_SHIP: '替换件真实发货', REPLACEMENT_DELIVERED: '替换件妥投', RMA_COMPLETED: '售后办结',
  CUSTOMER_REQUEST_REFUND: '顾客请求退款', ADJUSTMENT_REVIEW: '调整审批', ADJUSTMENT_REFUND_PAID: '调整退款付款',
}
