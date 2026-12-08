import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  api, fen, fmtTime, INSPECT_LABEL,
  MW_CUSTODY_LABEL, MW_EVENT_ACTION_LABEL, MW_HOLD_KIND_LABEL, MW_HOLD_STATUS_LABEL,
  MW_INV_REASON_LABEL, MW_INV_STATUS_LABEL, MW_ORG_STATUS_LABEL, MW_PKG_ROLE_LABEL,
  MW_PKG_STATUS_LABEL, MW_RECEIPT_LABEL, MW_ROUTE_LABEL, MW_SEG_STATUS_LABEL, MW_SEG_TYPE_LABEL,
} from '../../api'
import { useAuth } from '../../auth'
import { Badge, Button, Card, Empty, ErrorBox, Field, Loading, Modal, useToast } from '../../components/ui'

type Busy = string

export default function MwDetail() {
  const { id } = useParams<{ id: string }>()
  const nav = useNavigate()
  const toast = useToast()
  const { user } = useAuth()
  const [d, setD] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<Busy>('')
  const [error, setError] = useState('')
  const [unpackPkg, setUnpackPkg] = useState<any | null>(null)
  const [packPkg, setPackPkg] = useState<any | null>(null)
  const [inspectOpen, setInspectOpen] = useState(false)
  const [invOpen, setInvOpen] = useState<any | null>(null)

  const reload = useCallback(async () => {
    if (!id) return
    const data = await api.mwOrg(id)
    setD(data)
  }, [id])

  useEffect(() => { reload().finally(() => setLoading(false)) }, [reload])

  const act = async (key: string, fn: () => Promise<any>, okMsg?: string) => {
    setError(''); setBusy(key)
    try {
      await fn()
      await reload()
      if (okMsg) toast('success', okMsg)
    } catch (e: any) {
      setError(e.message || '操作失败')
      toast('error', e.message || '操作失败')
    } finally { setBusy('') }
  }

  const can = (...roles: string[]) => !!user && (roles.includes(user.role) || user.role === 'admin')
  const isCustomer = user?.role === 'customer'
  const org = d?.org
  const items: any[] = d?.items || []
  const pkgs: any[] = d?.packages || []
  const segs: any[] = d?.segments || []
  const holds: any[] = d?.holds || []
  const invs: any[] = d?.investigations || []
  const events: any[] = d?.events || []

  const segOfPkg = (pkgId: string) => segs.find((s) => s.package_id === pkgId)
  const itemById = useMemo(() => Object.fromEntries(items.map((i) => [i.id, i])), [items])

  // 顾客：创建/交寄路径包
  const customerPackWizard = async (route: string, whId?: string) => {
    const isCo = route === 'CONSOLIDATED'
    const target = isCo ? 'MW-CP' : whId!
    const role = isCo ? 'CUSTOMER_OUTER' : 'DIRECT_OUTER'
    // 选择本包要装的件：合包默认全部未在生效包中的件；直寄默认该仓件
    const candidates = items.filter((i) => {
      const active = pkgs.some((p) => p.items?.some((pi: any) => pi.org_item_id === i.id && pi.state === 'ACTIVE'))
      if (active) return false
      return isCo ? true : i.warehouse_id === whId
    })
    const chosen = window.prompt(
      `${isCo ? '合包外包' : `直寄包 → ${whId}`}：输入要装入的件序号（用逗号分隔，序号见页面件表；留空取消）\n` +
      candidates.map((i, idx) => `${idx + 1}. ${i.unit_no}（责任仓 ${i.warehouse_id}）`).join('\n'),
      candidates.map((_, idx) => idx + 1).join(','))
    if (chosen === null) return
    if (!chosen.trim()) { toast('info', '未选择件，已取消'); return }
    const idxs = chosen.split(/[,，\s]+/).map((x) => parseInt(x.trim(), 10) - 1).filter((x) => x >= 0 && x < candidates.length)
    const mwiIds = [...new Set(idxs)].map((i) => candidates[i].id)
    if (mwiIds.length === 0) return toast('error', '没有有效件序号')
    const tracking = window.prompt('输入承运运单号（可留空由系统生成）：', isCo ? `MW${Date.now().toString().slice(-8)}-CO` : `MW${Date.now().toString().slice(-8)}-${whId?.slice(-3)}`) || undefined
    await act('cust-pack', async () => {
      const created = await api.mwCreatePackage(id!, { role, to_node_id: target, item_ids: mwiIds })
      const pkg = created.packages.find((p: any) => p.role === role && p.to_node_id === target &&
        p.items?.some((pi: any) => mwiIds.includes(pi.org_item_id)))
      if (!pkg) throw new Error('包裹创建后未找到')
      await api.mwHandover(pkg.id, tracking)
    }, '包裹已装包并交本地承运')
  }

  if (loading) return <Loading />
  if (!d) return <ErrorBox text="组织单加载失败" />

  const orgSt = MW_ORG_STATUS_LABEL[org.status] || { label: org.status, tone: 'gray' }
  const rt = MW_ROUTE_LABEL[org.route_mode] || { label: org.route_mode, tone: 'gray' }
  const receivedWhItems = items.filter((i) => i.custody === 'AT_RESPONSIBLE_WH')
  const atCpItems = items.filter((i) => i.custody === 'AT_CP')

  return (
    <>
      <div className="page-head spread">
        <div>
          <div className="row">
            <h1>多仓退件跨段追查</h1>
            <Badge tone={orgSt.tone}>{orgSt.label}</Badge>
            <Badge tone={rt.tone}>{rt.label}</Badge>
          </div>
          <p className="mono tiny" style={{ marginTop: 6 }}>
            {org.id} · 订单 <a onClick={() => nav(`/orders`)}>{org.order_id}</a> · 顾客 {d.customer?.name}（{org.customer_id}） · 协议 {d.protocol}
          </p>
        </div>
        <div className="row">
          <Button onClick={() => nav('/mw')}>返回中心</Button>
          <Button onClick={() => reload()}>刷新</Button>
          {can('cs', 'admin') && items.some((i) => i.rma?.status === 'SUBMITTED') && (
            <Button variant="primary" disabled={busy === 'approve'}
              onClick={() => act('approve', () => api.mwApprove(id!, '多仓组织客服核准'), '已核准：各仓 RMA 按主任务协议生效')}>
              {busy === 'approve' ? '核准中…' : '客服核准组织'}
            </Button>
          )}
        </div>
      </div>

      {error && <ErrorBox text={error} />}

      {/* 费用与时间 */}
      <div className="grid grid-3">
        <Card title="真实承运费用（按已交寄段快照）">
          <div className="mw-big-num">{fen(d.cost.total_fee_fen)}</div>
          <div className="tiny mt-8">共 {d.cost.segment_count} 段：首程 {d.cost.first_leg_count} · 内转 {d.cost.internal_count} · 改运 {d.cost.reroute_count}</div>
          <div className="tiny mt-8">
            首程费 {fen(d.cost.by_type_fee_fen?.FIRST_LEG || 0)} · 内转费 {fen(d.cost.by_type_fee_fen?.INTERNAL_TRANSFER || 0)} · 改运费 {fen(d.cost.by_type_fee_fen?.REROUTE || 0)}
          </div>
          <div className="flow-note mt-8">路径估算：{d.quote?.segment_count} 段 / {fen(d.quote?.total_fee_fen)} / 理论第 {d.quote?.eta_days_max} 日；实际以动作时间与段为准。</div>
        </Card>
        <Card title="关键时间节点（剧本/真实时间戳）">
          <dl className="kv">
            <dt>首程交寄</dt><dd>{fmtTime(d.timeline.first_handed_at)}</dd>
            <dt>集中点签收</dt><dd>{fmtTime(d.timeline.cp_signed_at)}</dd>
            <dt>集中点拆包</dt><dd>{fmtTime(d.timeline.cp_unpacked_at)}</dd>
            <dt>最终仓实收</dt><dd>{fmtTime(d.timeline.final_wh_received_at)}</dd>
            <dt>首交→最终收</dt><dd><b>{d.timeline.first_to_final_wh_days ?? '—'} 天</b></dd>
            <dt>首程→到集中点</dt><dd>{d.timeline.first_to_cp_days ?? '—'} 天</dd>
          </dl>
        </Card>
        <Card title="各仓处理进度（事实实时取自主任务 RMA）">
          {d.progress.warehouses.map((w: any) => (
            <div key={w.node.id} className="mw-wh-card">
              <div className="spread">
                <b>{w.node.name}</b>
                <Badge tone={w.pending === 0 && w.items.length ? 'green' : 'amber'}>
                  {w.items.length} 件 · 实收 {w.received} · 合格 {w.passed}
                </Badge>
              </div>
              <div className="tiny mt-8">已退款 {fen(w.refunded_fen)} · 换货办结 {w.exchange_done}</div>
              {w.items.map((i: any) => (
                <div key={i.id} className="tiny mt-8 row gap-8">
                  <span className="mono">{i.unit_no}</span>
                  <Badge tone="gray">{MW_CUSTODY_LABEL[i.custody] || i.custody}</Badge>
                  {i.rma_status && <span>· RMA <span className="mono">{i.rma_status}</span></span>}
                </div>
              ))}
            </div>
          ))}
        </Card>
      </div>

      {/* 顾客装包交寄入口 */}
      {isCustomer && org.status !== 'COMPLETED' && (
        <Card title="顾客装包与交寄（按你选择的路径）" className="mt-16">
          <div className="row">
            {org.route_mode === 'CONSOLIDATED' && !pkgs.some((p) => p.role === 'CUSTOMER_OUTER') && (
              <Button variant="primary" disabled={!!busy} onClick={() => customerPackWizard('CONSOLIDATED')}>创建合包外包并装件交寄</Button>
            )}
            {org.route_mode === 'DIRECT' && d.nodes.filter((n: any) => n.kind === 'WAREHOUSE').map((n: any) => {
              const has = pkgs.some((p) => p.role === 'DIRECT_OUTER' && p.to_node_id === n.id)
              return !has ? <Button key={n.id} variant="primary" disabled={!!busy} onClick={() => customerPackWizard('DIRECT', n.id)}>创建直寄包 → {n.code}</Button>
                : <Badge key={n.id} tone="green">{n.code} 直寄包已创建</Badge>
            })}
            <span className="tiny">装包关系逐件记录；同一件不能同时在两个生效包内（重复塞入将被拦截）。</span>
          </div>
        </Card>
      )}

      {/* 件级身份与商业状态 */}
      <Card title="获准退回件 · 身份贯穿与各仓处理（哪个仓已处理 / 哪件仍在谁手中）" className="mt-16">
        <div className="table-wrap"><table className="tbl">
          <thead><tr><th>实物件身份</th><th>规格/单价</th><th>责任仓</th><th>当前保管位置</th><th>质量验收</th><th>主任务 RMA / 退款</th><th>操作</th></tr></thead>
          <tbody>{items.map((i) => (
            <tr key={i.id}>
              <td className="mono"><b>{i.unit_no}</b><div className="tiny">{i.id}</div></td>
              <td className="tiny mono">{i.sku_key}<br />{fen(i.unit_price_fen)} · {i.resolution === 'EXCHANGE' ? '同款换货' : '退货退款'}</td>
              <td>{i.warehouse?.name || i.warehouse_id}</td>
              <td><Badge tone={i.custody === 'TERMINAL' || i.inspect_status === 'PASSED' ? 'green' : i.custody.includes('MISSING') || i.custody === 'HELD_WRONG' ? 'red' : 'blue'}>
                {MW_CUSTODY_LABEL[i.custody] || i.custody}</Badge>
                {i.received_at && <div className="tiny">{fmtTime(i.received_at)} 实收</div>}
              </td>
              <td><Badge tone={i.inspect_status === 'PASSED' ? 'green' : i.inspect_status !== 'PENDING' ? 'red' : 'gray'}>
                {INSPECT_LABEL[i.inspect_status] || i.inspect_status}</Badge></td>
              <td className="tiny">
                {i.rma ? <a onClick={() => nav(`/rma/${i.rma_id}`)} className="mono">{i.rma_id}</a> : '—'}
                <div>{i.rma?.status || '未建 RMA'}</div>
                {i.refunds?.map((r: any) => (
                  <div key={r.id} className="row gap-8 mt-8">
                    <Badge tone={r.status === 'SUCCESS' ? 'green' : r.status === 'UNKNOWN' ? 'orange' : 'violet'}>
                      退款 {fen(r.amount_fen)} · {r.status}
                    </Badge>
                    {can('finance', 'admin') && r.status === 'DRAFT' && (
                      <Button size="sm" variant="success" disabled={busy === `rf-${r.id}`}
                        onClick={() => act(`rf-${r.id}`, () => api.refundSubmit(r.id, 'SUCCESS'), `${i.unit_no} 退款已成功`)}>发起退款</Button>
                    )}
                  </div>
                ))}
              </td>
              <td>{i.rma && <Button size="sm" onClick={() => nav(`/rma/${i.rma_id}`)}>RMA 详情</Button>}</td>
            </tr>
          ))}</tbody>
        </table></div>
      </Card>

      {/* 包裹与实际装包 */}
      <Card title="包裹 ↔ 商品：多对多实际装包关系与拆包记录" className="mt-16">
        {pkgs.length === 0 ? <Empty text="尚未创建包裹" /> : (
          <div className="mw-pkg-list">
            {pkgs.map((p) => {
              const seg = segOfPkg(p.id)
              const pst = MW_PKG_STATUS_LABEL[p.status] || { label: p.status, tone: 'gray' }
              const activeItems = (p.items || []).filter((pi: any) => pi.state === 'ACTIVE')
              return (
                <div key={p.id} className="mw-pkg">
                  <div className="spread">
                    <div className="row">
                      <b>{MW_PKG_ROLE_LABEL[p.role] || p.role}</b>
                      <Badge tone={pst.tone}>{pst.label}</Badge>
                      {p.tracking_no && <span className="mono tiny">运单 {p.tracking_no}</span>}
                    </div>
                    <div className="row gap-8">
                      <span className="tiny">{p.from_node?.name || '顾客'} → {p.to_node?.name || p.to_node_id}</span>
                      {can('customer') && isCustomer && ['CREATED', 'PACKED'].includes(p.status) && (
                        <>
                          <Button size="sm" onClick={() => setPackPkg(p)}>装包/追加件</Button>
                          <Button size="sm" variant="primary" disabled={busy === `ho-${p.id}` || activeItems.length === 0}
                            onClick={() => act(`ho-${p.id}`, async () => {
                              const t = window.prompt('运单号（可留空自动生成）：', p.tracking_no || '') || undefined
                              await api.mwHandover(p.id, t)
                            }, '包裹已交承运')}>登记交寄</Button>
                        </>
                      )}
                    </div>
                  </div>

                  <div className="mw-chips mt-8">
                    {(p.items || []).map((pi: any) => {
                      const it = itemById[pi.org_item_id]
                      return (
                        <span key={pi.id} className={`mw-chip ${pi.state === 'ACTIVE' ? 'mw-chip-active' : 'mw-chip-history'}`}
                          title={`装包关系 ${pi.state} · ${pi.source}`}>
                          {it?.unit_no || pi.org_item_id}
                          <em>{pi.state === 'ACTIVE' ? '在包内' : '已取出'}</em>
                        </span>
                      )
                    })}
                    {p.items?.length === 0 && <span className="tiny">（空包，尚未记录实际装包件）</span>}
                  </div>

                  {seg && (
                    <div className="mw-seg-line mt-8">
                      <Badge tone="blue">{MW_SEG_TYPE_LABEL[seg.seg_type]}</Badge>
                      <span className="tiny">{seg.seq} 段 · {fen(seg.fee_fen)}（{seg.fee_basis === 'PER_PACKAGE' ? '每包' : `每件×${seg.item_count}`}）· {seg.transit_days} 日</span>
                      <Badge tone={(MW_SEG_STATUS_LABEL[seg.status] || { tone: 'gray' }).tone}>
                        {(MW_SEG_STATUS_LABEL[seg.status]?.label) || seg.status}
                      </Badge>
                      <Badge tone={MW_RECEIPT_LABEL[seg.receipt_state]?.tone || 'gray'}>
                        回执：{MW_RECEIPT_LABEL[seg.receipt_state]?.label || seg.receipt_state}
                      </Badge>
                      <span className="tiny">{fmtTime(seg.handed_at)} 交寄{seg.arrived_at ? ` · ${fmtTime(seg.arrived_at)} 签收` : ''}</span>
                      <span className="row gap-8" style={{ marginLeft: 'auto' }}>
                        {seg.status === 'HANDED_OVER' && can('consolidation', 'warehouse', 'admin', 'cs') && (
                          <Button size="sm" variant="warn" disabled={busy === `arr-${seg.id}`}
                            onClick={() => act(`arr-${seg.id}`, () => api.mwSegArrive(seg.id), '承运段已签收/到场（运输事实，非验收）')}>登记签收</Button>
                        )}
                        {seg.status === 'HANDED_OVER' && can('consolidation', 'warehouse', 'admin', 'cs') && (
                          <Button size="sm" disabled={busy === `loss-${seg.id}`}
                            onClick={() => act(`loss-${seg.id}`, () => api.mwSegLoss(seg.id), '已制造回执丢失演练状态')}>模拟回执丢失</Button>
                        )}
                        {can('consolidation', 'warehouse', 'admin', 'cs', 'customer') && (
                          <Button size="sm" disabled={busy === `q-${seg.id}`}
                            onClick={() => act(`q-${seg.id}`, () => api.mwSegQuery(seg.id), '回执查询完成')}>查询回执</Button>
                        )}
                        <Button size="sm" onClick={() => setInvOpen({ packageId: p.id, segmentId: seg.id, packageItems: p.items })}>对该包发起核查</Button>
                      </span>
                    </div>
                  )}

                  {p.status === 'RECEIVED' && can('consolidation', 'warehouse', 'admin') && (
                    <div className="mt-8">
                      <Button size="sm" variant="success" disabled={busy === `unp-${p.id}`}
                        onClick={() => setUnpackPkg(p)}>拆包清点并记录（取出/剩余/额外物）</Button>
                    </div>
                  )}

                  {p.unpack_records?.map((u: any) => (
                    <div key={u.id} className="mw-unpack">
                      <div className="spread"><b className="tiny">拆包记录 {u.id} · {u.node?.name} · {fmtTime(u.ts)}</b>
                        <span className="tiny">{u.actor_id}</span></div>
                      <div className="tiny mt-8">
                        本次真正取出：<b>{u.taken_item_ids_list.map((m: string) => itemById[m]?.unit_no || m).join('、') || '无'}</b>
                      </div>
                      <div className="tiny mt-8">仍在包内剩余：{u.remaining_item_ids_list.map((m: string) => itemById[m]?.unit_no || m).join('、') || '无'}；
                        未见短少：<span style={{ color: 'var(--red)' }}>{u.missing_item_ids_list.map((m: string) => itemById[m]?.unit_no || m).join('、') || '无'}</span>
                      </div>
                      {u.extra_items_list?.length > 0 && (
                        <div className="tiny mt-8" style={{ color: 'var(--orange)' }}>
                          额外未申报物（独立保管）：{u.extra_items_list.map((e: any, i: number) => `${e.desc}${e.sku_hint ? `（${e.sku_hint}）` : ''}`).join('；')}
                        </div>
                      )}
                      {u.note && <div className="trace-detail mt-8">{u.note}</div>}
                    </div>
                  ))}
                </div>
              )
            })}
          </div>
        )}
      </Card>

      {/* 集中点分拨 */}
      {org.route_mode === 'CONSOLIDATED' && can('consolidation', 'admin') && (
        <Card title="集中点分拨（按已录入责任仓逐件内转，不做路线优化）" className="mt-16">
          <div className="row">
            <span className="tiny">当前集中点已拆包待分拨件：<b>{atCpItems.length}</b> 件
              {atCpItems.map((i) => <span key={i.id} className="mw-chip mw-chip-active" style={{ marginLeft: 6 }}>{i.unit_no}→{i.warehouse_id}</span>)}</span>
            <Button variant="primary" disabled={atCpItems.length === 0 || !!busy}
              onClick={() => act('sort', () => api.mwSortDispatch(id!), '已按责任仓生成内包并交内转承运（当天分拨）')}>
              按责任仓生成本日内转包并交寄
            </Button>
            <Button disabled={atCpItems.length === 0 || !!busy}
              onClick={() => act('inner', () => api.mwInnerTransfers(id!), '已生成内转包（未交寄）')}>仅生成内包</Button>
          </div>
        </Card>
      )}

      {/* 各仓验收入口 */}
      {can('warehouse', 'admin') && receivedWhItems.length > 0 && (
        <Card title={`各仓逐件质量验收（${receivedWhItems.length} 件已在责任仓实收）`} className="mt-16">
          <div className="row">
            <span className="tiny">验收结论提交后经主任务状态机处理：合格入隔离桶（不计可售），退款/换货预留按既有协议继续。</span>
            <Button variant="primary" onClick={() => setInspectOpen(true)}>提交逐件验收</Button>
          </div>
        </Card>
      )}

      {/* 保管与错寄改运 */}
      <Card title="集中点保管 / 错寄占用 / 获准改运" className="mt-16">
        {holds.length === 0 ? <Empty text="无保管/错寄记录" /> : (
          <div className="table-wrap"><table className="tbl">
            <thead><tr><th>保管单</th><th>类型</th><th>节点</th><th>对象</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>{holds.map((h) => {
              const kd = MW_HOLD_KIND_LABEL[h.hold_kind] || { label: h.hold_kind, tone: 'gray' }
              const hs = MW_HOLD_STATUS_LABEL[h.status] || { label: h.status, tone: 'gray' }
              return (
                <tr key={h.id}>
                  <td className="mono">{h.id}<div className="tiny">{fmtTime(h.created_at)}</div></td>
                  <td><Badge tone={kd.tone}>{kd.label}</Badge></td>
                  <td>{h.node?.name || h.node_id}</td>
                  <td className="tiny">{h.item_desc || '—'}</td>
                  <td><Badge tone={hs.tone}>{hs.label}</Badge></td>
                  <td className="row gap-8">
                    {h.hold_kind === 'MISROUTED' && h.status === 'HELD' && can('cs', 'admin') && (
                      <Button size="sm" variant="danger" disabled={busy === `rr-${h.id}`}
                        onClick={() => act(`rr-${h.id}`, () => api.mwReroute(h.id, '客服核准错寄改运'), '已沿原件身份生成改运包并交寄')}>批准改运</Button>
                    )}
                    {h.hold_kind === 'EXTRA_UNDECLARED' && h.status === 'HELD' && can('consolidation', 'warehouse', 'admin') && (
                      <Button size="sm" onClick={() => {
                        const note = window.prompt('处置说明（认领退回 / 暂存结案）：', '顾客认领并登记退回') || ''
                        act(`rh-${h.id}`, () => api.mwResolveHold(h.id, 'RELEASED', note), '额外物已处置')
                      }}>处置额外物</Button>
                    )}
                  </td>
                </tr>
              )
            })}</tbody>
          </table></div>
        )}
      </Card>

      {/* 物流核查 */}
      <Card title="跨段物流核查（范围仅限该段/包实际所含件）" className="mt-16">
        <div className="row mb-0">
          {can('consolidation', 'warehouse', 'cs', 'admin') && (
            <Button size="sm" variant="warn" onClick={() => setInvOpen({})}>＋ 发起核查</Button>
          )}
        </div>
        {invs.length === 0 ? <Empty text="暂无核查单" /> : (
          <div className="table-wrap"><table className="tbl mt-8">
            <thead><tr><th>核查单</th><th>原因</th><th>范围件</th><th>关联段/包</th><th>状态</th><th>进展</th></tr></thead>
            <tbody>{invs.map((v) => {
              const st = MW_INV_STATUS_LABEL[v.status] || { label: v.status, tone: 'gray' }
              return (
                <tr key={v.id}>
                  <td className="mono">{v.id}<div className="tiny">{fmtTime(v.created_at)}</div></td>
                  <td>{MW_INV_REASON_LABEL[v.reason] || v.reason}</td>
                  <td className="tiny">{v.scope_item_ids_list.map((m: string) => itemById[m]?.unit_no || m).join('、')}</td>
                  <td className="mono tiny">{v.segment_id ? `段 ${v.segment_id.slice(-10)}` : ''}{v.package_id ? `包 ${v.package_id.slice(-10)}` : ''}</td>
                  <td><Badge tone={st.tone}>{st.label}</Badge></td>
                  <td>{can('consolidation', 'warehouse', 'cs', 'admin') && v.status === 'OPEN' ? (
                    <div className="row gap-8">
                      <Button size="sm" onClick={() => act(`iv-${v.id}`, () => api.mwUpdateInv(v.id, { status: 'INVESTIGATING', note: '已联系承运核查' }), '核查进行中')}>受理</Button>
                      <Button size="sm" variant="success" onClick={() => act(`ivf-${v.id}`, () => api.mwUpdateInv(v.id, { status: 'RESOLVED_FOUND', findings: '承运侧找到/确认交接' }), '已查明')}>查明结案</Button>
                    </div>
                  ) : <span className="tiny">{v.findings || v.note || '—'}</span>}</td>
                </tr>
              )
            })}</tbody>
          </table></div>
        )}
      </Card>

      {/* 事件时间线 */}
      <Card title={`跨段事件时间线（${events.length} 个真实动作，append-only）`} className="mt-16 mb-0">
        <ul className="timeline">
          {events.map((e) => (
            <li key={e.id} className={e.action.includes('UNKNOWN') || e.action.includes('LOST') || e.action.includes('MISSING') || e.action.includes('WRONG') ? 't-warn' : e.action.includes('COMPLETED') || e.action.includes('PASS') ? 't-ok' : ''}>
              <span className="dot" />
              <div className="t-head">
                <span className="t-action">{MW_EVENT_ACTION_LABEL[e.action] || e.action}</span>
                <span className="t-time">{fmtTime(e.ts)} · {e.role} · {e.actor_id}</span>
              </div>
              {e.detail && <div className="t-detail">{typeof e.detail === 'string' ? e.detail : JSON.stringify(e.detail, null, 1)}</div>}
            </li>
          ))}
        </ul>
      </Card>

      {/* 拆包弹窗 */}
      <UnpackModal pkg={unpackPkg} items={items} busy={busy} onClose={() => setUnpackPkg(null)}
        onSubmit={async (payload) => {
          await act('unpack-modal', () => api.mwUnpack(unpackPkg.id, payload), '拆包记录已提交')
          setUnpackPkg(null)
        }} />

      {/* 装包弹窗 */}
      <PackModal pkg={packPkg} items={items} pkgs={pkgs} busy={busy} onClose={() => setPackPkg(null)}
        onSubmit={async (ids) => {
          await act('pack-modal', () => api.mwPack(packPkg.id, ids), '装包关系已记录')
          setPackPkg(null)
        }} />

      {/* 验收弹窗 */}
      <InspectModal open={inspectOpen} items={receivedWhItems} busy={busy} onClose={() => setInspectOpen(false)}
        onSubmit={async (results) => {
          await act('inspect-modal', () => api.mwInspect(id!, results), '逐件验收已提交，主任务状态机已推进')
          setInspectOpen(false)
        }} />

      {/* 核查弹窗 */}
      <InvModal init={invOpen} items={items} orgId={id!} busy={busy} onClose={() => setInvOpen(null)}
        onSubmit={async (body) => {
          await act('inv-modal', () => api.mwOpenInv(body), '物流核查已开立（范围仅限所选实际件）')
          setInvOpen(null)
        }} />
    </>
  )
}

// ---------------------------------------------------------------- 拆包弹窗

function UnpackModal({ pkg, items, busy, onClose, onSubmit }: {
  pkg: any; items: any[]; busy: string; onClose: () => void
  onSubmit: (p: any) => Promise<void>
}) {
  const activeRels = (pkg?.items || []).filter((pi: any) => pi.state === 'ACTIVE')
  const [dec, setDec] = useState<Record<string, 'taken' | 'remain' | 'missing'>>({})
  const [extras, setExtras] = useState<{ desc: string }[]>([])
  const [note, setNote] = useState('')
  useEffect(() => {
    if (pkg) {
      const init: Record<string, any> = {}
      activeRels.forEach((pi: any) => { init[pi.org_item_id] = 'taken' })
      setDec(init); setExtras([]); setNote('')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pkg?.id])
  if (!pkg) return null
  const unitOf = (mid: string) => items.find((i) => i.id === mid)?.unit_no || mid
  const submit = () => {
    const taken = Object.entries(dec).filter(([, v]) => v === 'taken').map(([k]) => k)
    const remaining = Object.entries(dec).filter(([, v]) => v === 'remain').map(([k]) => k)
    onSubmit({
      taken_item_ids: taken, remaining_item_ids: remaining,
      extra_items: extras.filter((e) => e.desc.trim()).map((e) => ({ desc: e.desc.trim() })),
      note: note || null,
    })
  }
  return (
    <Modal open={!!pkg} wide title={`拆包清点 · ${pkg.tracking_no || pkg.id}（${pkg.to_node?.name || pkg.to_node_id}）`} onClose={onClose}>
      <div className="notice notice-info">请按本次拆包<b>实物</b>逐件判定：真正取出 / 仍在包内 / 未见（短少）。系统不会把装包清单当作实物全在。</div>
      {activeRels.map((pi: any) => (
        <div key={pi.id} className="row unit-pick" style={{ cursor: 'default' }}>
          <b className="mono" style={{ minWidth: 150 }}>{unitOf(pi.org_item_id)}</b>
          <select style={{ width: 160 }} value={dec[pi.org_item_id] || 'taken'}
            onChange={(e) => setDec((p) => ({ ...p, [pi.org_item_id]: e.target.value as any }))}>
            <option value="taken">本次真正取出</option>
            <option value="remain">仍在包内（剩余）</option>
            <option value="missing">本次未见（短少）</option>
          </select>
        </div>
      ))}
      <div className="section-title mt-12">包内发现的未申报额外物（独立保管，不套进原订单）</div>
      {extras.map((e, idx) => (
        <div key={idx} className="row mt-8">
          <input placeholder="物品描述，如：无主黑色鼠标 1 件" value={e.desc}
            onChange={(ev) => setExtras((arr) => arr.map((x, i) => i === idx ? { desc: ev.target.value } : x))} />
          <Button size="sm" variant="danger" onClick={() => setExtras((arr) => arr.filter((_, i) => i !== idx))}>删除</Button>
        </div>
      ))}
      <Button size="sm" className="mt-8" onClick={() => setExtras((a) => [...a, { desc: '' }])}>＋ 添加额外物</Button>
      <Field label="拆包备注"><textarea value={note} onChange={(e) => setNote(e.target.value)} placeholder="外观、称重、录像、错寄描述等" /></Field>
      <div className="row right">
        <Button onClick={onClose}>取消</Button>
        <Button variant="primary" disabled={!!busy} onClick={submit}>提交拆包记录</Button>
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------- 装包弹窗

function PackModal({ pkg, items, pkgs, busy, onClose, onSubmit }: {
  pkg: any; items: any[]; pkgs: any[]; busy: string; onClose: () => void
  onSubmit: (ids: string[]) => Promise<void>
}) {
  const [sel, setSel] = useState<Set<string>>(new Set())
  useEffect(() => { if (pkg) setSel(new Set()) }, [pkg?.id])
  if (!pkg) return null
  const activeElsewhere = (mid: string) => pkgs.some((p) => p.id !== pkg.id && p.items?.some((pi: any) => pi.org_item_id === mid && pi.state === 'ACTIVE'))
  const alreadyHere = (pkg.items || []).some((pi: any) => pi.org_item_id && pi.state === 'ACTIVE')
  const toggle = (mid: string) => setSel((s) => { const n = new Set(s); n.has(mid) ? n.delete(mid) : n.add(mid); return n })
  return (
    <Modal open={!!pkg} title={`装包/追加件 · ${MW_PKG_ROLE_LABEL[pkg.role] || pkg.role}`} onClose={onClose}>
      <p className="muted tiny">同一原件同一时刻只能有一条生效装包关系；已在其他生效包内的件不可重复装入（一件不能同时在两个包里）。</p>
      {items.map((i) => {
        const elsewhere = activeElsewhere(i.id)
        const here = (pkg.items || []).some((pi: any) => pi.org_item_id === i.id && pi.state === 'ACTIVE')
        const disabled = elsewhere || here
        return (
          <label key={i.id} className={`unit-pick ${disabled ? 'disabled' : ''}`}>
            <input type="checkbox" checked={here || sel.has(i.id)} disabled={disabled} onChange={() => toggle(i.id)} />
            <div style={{ flex: 1 }}>
              <b className="mono">{i.unit_no}</b> <span className="tiny">责任仓 {i.warehouse_id} · {MW_CUSTODY_LABEL[i.custody]}</span>
              {here && <Badge tone="green">已在本包</Badge>}
              {elsewhere && <Badge tone="red">已在其他生效包</Badge>}
            </div>
          </label>
        )
      })}
      <div className="row right mt-12">
        <Button onClick={onClose}>取消</Button>
        <Button variant="primary" disabled={!!busy || sel.size === 0} onClick={() => onSubmit([...sel])}>记录装入（{sel.size} 件）</Button>
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------- 验收弹窗

function InspectModal({ open, items, busy, onClose, onSubmit }: {
  open: boolean; items: any[]; busy: string; onClose: () => void
  onSubmit: (r: any[]) => Promise<void>
}) {
  const [res, setRes] = useState<Record<string, { result: string; note: string }>>({})
  useEffect(() => {
    if (open) {
      const init: Record<string, any> = {}
      items.forEach((i) => { init[i.id] = { result: 'PASS', note: '' } })
      setRes(init)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])
  if (!open) return null
  return (
    <Modal open={open} wide title="各仓逐件质量验收（最终质量归责任仓）" onClose={onClose}>
      <div className="notice notice-info">仅列出已在责任仓<b>实收</b>的件；按主任务 RMA 整组提交。合格件入隔离保管桶（不计可售），不符项生成复核单。</div>
      {items.map((i) => (
        <div key={i.id} className="unit-pick" style={{ flexDirection: 'column', alignItems: 'stretch' }}>
          <div className="spread"><b className="mono">{i.unit_no}</b><span className="tiny">{i.warehouse?.name} · {i.sku_key}</span></div>
          <div className="row mt-8">
            <select style={{ width: 180 }} value={res[i.id]?.result || 'PASS'}
              onChange={(e) => setRes((p) => ({ ...p, [i.id]: { ...(p[i.id] || {}), result: e.target.value } }))}>
              <option value="PASS">合格</option><option value="WRONG_ITEM">错物/规格不符</option>
              <option value="MISSING">少件/未见</option><option value="DAMAGED">损坏</option>
            </select>
            <input placeholder="验收备注" value={res[i.id]?.note || ''}
              onChange={(e) => setRes((p) => ({ ...p, [i.id]: { ...(p[i.id] || { result: 'PASS' }), note: e.target.value } }))} />
          </div>
        </div>
      ))}
      <div className="row right mt-12">
        <Button onClick={onClose}>取消</Button>
        <Button variant="primary" disabled={!!busy} onClick={() => onSubmit(items.map((i) => ({ org_item_id: i.id, ...(res[i.id] || { result: 'PASS', note: null }) })))}>提交验收</Button>
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------- 核查弹窗

function InvModal({ init, items, orgId, busy, onClose, onSubmit }: {
  init: any; items: any[]; orgId: string; busy: string; onClose: () => void
  onSubmit: (b: any) => Promise<void>
}) {
  const [reason, setReason] = useState('OUTER_SHORT')
  const [scope, setScope] = useState<Set<string>>(new Set())
  const [note, setNote] = useState('')
  useEffect(() => {
    if (init) {
      setReason(init.reason || 'OUTER_SHORT')
      if (init.packageId) {
        // 由包裹按钮进入：默认勾选该包全部装包关系件（含历史）
        const pkgItems = (init.packageItems || []) as any[]
        setScope(new Set(pkgItems.map((pi) => pi.org_item_id)))
      } else setScope(new Set())
      setNote('')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [init])
  if (!init) return null
  const toggle = (mid: string) => setScope((s) => { const n = new Set(s); n.has(mid) ? n.delete(mid) : n.add(mid); return n })
  return (
    <Modal open={!!init} title="发起物流核查（范围仅限实际所含件）" onClose={onClose}>
      <Field label="核查原因">
        <select value={reason} onChange={(e) => setReason(e.target.value)}>
          {Object.entries(MW_INV_REASON_LABEL).map(([k, v]) => <option key={k} value={k}>{v}（{k}）</option>)}
        </select>
      </Field>
      <div className="section-title">核查范围件</div>
      {items.map((i) => (
        <label key={i.id} className="unit-pick">
          <input type="checkbox" checked={scope.has(i.id)} onChange={() => toggle(i.id)} />
          <div style={{ flex: 1 }}><b className="mono">{i.unit_no}</b> <span className="tiny">责任仓 {i.warehouse_id} · {MW_CUSTODY_LABEL[i.custody]}</span></div>
        </label>
      ))}
      <Field label="备注"><textarea value={note} onChange={(e) => setNote(e.target.value)} /></Field>
      <div className="row right">
        <Button onClick={onClose}>取消</Button>
        <Button variant="warn" disabled={!!busy || scope.size === 0}
          onClick={() => onSubmit({
            org_id: orgId, reason, scope_item_ids: [...scope],
            package_id: init.packageId || null, segment_id: init.segmentId || null, note: note || null,
          })}>开立核查（{scope.size} 件）</Button>
      </div>
    </Modal>
  )
}
