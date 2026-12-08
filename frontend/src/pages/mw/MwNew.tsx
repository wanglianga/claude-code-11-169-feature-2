import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, fen } from '../../api'
import { useAuth } from '../../auth'
import { Button, Card, Empty, ErrorBox, Field, Loading, useToast } from '../../components/ui'

/** 与后端 mw.quote_route 同口径的前端估算（仅展示；实际费用以真实交寄段快照为准）。 */
function quote(route: string, assigns: { warehouse_id: string }[]) {
  const counts: Record<string, number> = {}
  assigns.forEach((a) => { counts[a.warehouse_id] = (counts[a.warehouse_id] || 0) + 1 })
  const whs = Object.keys(counts).sort()
  if (route === 'CONSOLIDATED') {
    const legs: any[] = [{ type: 'FIRST_LEG', fee: 800, days: 2, label: `合包外包 → 集中点（每包 8 元）` }]
    whs.forEach((w) => legs.push({ type: 'INTERNAL_TRANSFER', fee: 300 * counts[w], days: 2, label: `集中点内转 → ${w}（${counts[w]} 件 × 3 元）` }))
    return { legs, total: 800 + whs.reduce((s, w) => s + 300 * counts[w], 0), days: 4, segments: 1 + whs.length }
  }
  const legs = whs.map((w) => ({ type: 'FIRST_LEG', fee: 800, days: 2, label: `顾客直寄包 → ${w}（每包 8 元，${counts[w]} 件）` }))
  return { legs, total: 800 * whs.length, days: 2, segments: whs.length }
}

export default function MwNew() {
  const { user } = useAuth()
  const toast = useToast()
  const nav = useNavigate()
  const [orders, setOrders] = useState<any[]>([])
  const [nodes, setNodes] = useState<any[]>([])
  const [loading, setLoading] = useState(true)
  const [orderId, setOrderId] = useState('')
  const [picked, setPicked] = useState<Record<string, { wh: string; res: string }>>({})
  const [route, setRoute] = useState<'CONSOLIDATED' | 'DIRECT'>('CONSOLIDATED')
  const [note, setNote] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    Promise.all([api.orders(), api.mwMeta()]).then(([os, meta]) => {
      const mine = user?.role === 'customer' ? os.filter((o: any) => o.customer_id === user.id) : os
      setOrders(mine)
      setNodes((meta.nodes || []).filter((n: any) => n.kind === 'WAREHOUSE'))
      const demo = mine.find((o: any) => o.id === 'O-MW-DEMO') || mine[0]
      if (demo) setOrderId(demo.id)
    }).finally(() => setLoading(false))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const order = useMemo(() => orders.find((o) => o.id === orderId), [orders, orderId])
  const deliverableUnits = useMemo(() => (order?.units || []).filter((u: any) => u.status === 'DELIVERED'), [order])
  const selectedUnits = useMemo(() => deliverableUnits.filter((u: any) => picked[u.id]), [deliverableUnits, picked])
  const assigns = selectedUnits.map((u: any) => ({ warehouse_id: picked[u.id].wh }))
  const q = useMemo(() => quote(route, assigns), [route, assigns])

  const lineWh = (u: any) => order?.lines?.find((l: any) => l.id === u.line_id)?.responsible_warehouse_id || ''

  const toggleUnit = (u: any, checked: boolean) => {
    setPicked((p) => {
      const n = { ...p }
      if (checked) n[u.id] = { wh: lineWh(u) || nodes[0]?.id || 'MW-WHA', res: 'RETURN_REFUND' }
      else delete n[u.id]
      return n
    })
  }
  const setAssign = (uid: string, patch: Partial<{ wh: string; res: string }>) =>
    setPicked((p) => ({ ...p, [uid]: { ...p[uid], ...patch } }))

  const submit = async () => {
    setError('')
    if (!orderId) return setError('请选择订单')
    if (selectedUnits.length === 0) return setError('请至少勾选一个获准退回件')
    if (selectedUnits.some((u: any) => !picked[u.id]?.wh)) return setError('每个选中件都必须录入责任仓')
    setSubmitting(true)
    try {
      const body: any = {
        order_id: orderId, route_mode: route, note: note || null,
        assignments: selectedUnits.map((u: any) => ({
          unit_id: u.id, warehouse_id: picked[u.id].wh, resolution: picked[u.id].res,
        })),
      }
      if (user?.role === 'admin') body.customer_id = order.customer_id
      const d = await api.mwCreate(body)
      toast('success', `多仓退件组织 ${d.org.id} 已创建，请客服核准`)
      nav(`/mw/${d.org.id}`)
    } catch (e: any) {
      setError(e.message)
    } finally {
      setSubmitting(false)
    }
  }

  if (loading) return <Loading />

  return (
    <>
      <div className="page-head">
        <h1>创建多仓退件组织（录入责任仓与获准退回件）</h1>
        <p>直接在原订单的具体件上指定<b>责任仓</b>与处理方式（退货退款 / 同款换货）；系统按责任仓分组走主任务售后协议，
          实物路径由你选择。创建后由客服 cs01 核准（换货会在批准同事务形成替换预留）。</p>
      </div>
      {error && <ErrorBox text={error} />}

      <Card title="第 1 步：选择订单">
        <div className="table-wrap"><table className="tbl">
          <thead><tr><th></th><th>订单号</th><th>顾客</th><th>交付时间</th><th>金额</th><th>含责任仓行</th></tr></thead>
          <tbody>{orders.map((o) => {
            const whLines = (o.lines || []).filter((l: any) => l.responsible_warehouse_id).length
            return (
              <tr key={o.id} className="clickable" onClick={() => { setOrderId(o.id); setPicked({}) }}
                style={{ background: o.id === orderId ? 'var(--brand-soft)' : undefined }}>
                <td><input type="radio" checked={o.id === orderId} readOnly /></td>
                <td className="mono">{o.id}</td>
                <td>{o.customer_id}</td>
                <td className="tiny">{o.delivered_at ? o.delivered_at.replace('T', ' ').slice(0, 16) : '未知（需补证）'}</td>
                <td>{fen(o.total_fen)}</td>
                <td>{whLines > 0 ? <span className="badge badge-green">{whLines} 行已录责任仓</span> : <span className="badge badge-gray">未录入（请在下方逐件指定）</span>}</td>
              </tr>
            )
          })}</tbody>
        </table></div>
      </Card>

      {order && (
        <>
          <Card title="第 2 步：勾选获准退回件并录入责任仓 / 处理方式">
            {deliverableUnits.length === 0 && <Empty text="该订单没有可申请的已交付具体件" />}
            {order.units?.map((u: any) => {
              const line = order.lines?.find((l: any) => l.id === u.line_id)
              const sel = !!picked[u.id]
              const disabled = u.status !== 'DELIVERED'
              return (
                <div key={u.id} className={`unit-pick ${disabled ? 'disabled' : ''}`} style={{ flexDirection: 'column', alignItems: 'stretch' }}>
                  <label className="row" style={{ gap: 10, cursor: disabled ? 'not-allowed' : 'pointer' }}>
                    <input type="checkbox" checked={sel} disabled={disabled} onChange={(e) => toggleUnit(u, e.target.checked)} />
                    <div style={{ flex: 1 }}>
                      <div className="spread">
                        <b className="mono">{u.unit_no}</b>
                        <span className="tiny">{line?.product_title} · {line?.spec_name} · 实付 {fen(line?.unit_price_fen)}</span>
                      </div>
                      <div className="tiny mt-8">
                        件状态：{u.status}
                        {line?.responsible_warehouse_id ? <> · 订单行责任仓：<b className="mono">{line.responsible_warehouse_id}</b></> : null}
                      </div>
                    </div>
                  </label>
                  {sel && !disabled && (
                    <div className="row mt-8" style={{ marginLeft: 30 }}>
                      <span className="tiny" style={{ width: 70 }}>责任仓</span>
                      <select style={{ width: 220 }} value={picked[u.id].wh} onChange={(e) => setAssign(u.id, { wh: e.target.value })}>
                        {nodes.map((n: any) => <option key={n.id} value={n.id}>{n.name}（{n.code}）</option>)}
                      </select>
                      <span className="tiny" style={{ width: 70 }}>处理方式</span>
                      <select style={{ width: 180 }} value={picked[u.id].res} onChange={(e) => setAssign(u.id, { res: e.target.value })}>
                        <option value="RETURN_REFUND">退货退款（验后按合格件退）</option>
                        <option value="EXCHANGE">同款换货（批准即预留）</option>
                      </select>
                    </div>
                  )}
                </div>
              )
            })}
          </Card>

          <Card title="第 3 步：选择实物接收路径（页面按真实动作计费计时，此处为同口径估算）">
            <div className="radio-cards">
              <div className={`radio-card ${route === 'CONSOLIDATED' ? 'active' : ''}`} onClick={() => setRoute('CONSOLIDATED')}>
                <h4>📦 合包经集中点（顾客少分包）</h4>
                <p>所有件合 1 个外包寄集中点；集中点核外包、拆包、按责任仓逐件内转。首程 1 包 8 元/2 日，内转每件 3 元/2 日。</p>
              </div>
              <div className={`radio-card ${route === 'DIRECT' ? 'active' : ''}`} onClick={() => setRoute('DIRECT')}>
                <h4>🚚 按责任仓直寄（各仓早收）</h4>
                <p>系统按责任仓生成多个直寄包，顾客分别打包交寄；每包首程 8 元/2 日，无内转，各仓第 2 日可收。</p>
              </div>
            </div>

            {selectedUnits.length > 0 && (
              <div className="mw-quote mt-12">
                <div className="spread">
                  <b>估算：{q.segments} 段承运 · 运费合计 {fen(q.total)}（{q.total / 100} 元）· 理论最终到仓约第 {q.days} 日</b>
                  <span className="tiny">实际费用以真实交寄段快照为准（错寄改运另计）</span>
                </div>
                <div className="table-wrap mt-8"><table className="tbl">
                  <thead><tr><th>段</th><th>类型</th><th>费用</th><th>时效</th><th>说明</th></tr></thead>
                  <tbody>{q.legs.map((l, i) => (
                    <tr key={i}><td>{i + 1}</td><td>{l.type === 'FIRST_LEG' ? '首程外包' : '集中点内转'}</td>
                      <td>{fen(l.fee)}</td><td>{l.days} 日</td><td className="tiny">{l.label}</td></tr>
                  ))}</tbody>
                </table></div>
              </div>
            )}

            <Field label="备注（选填）">
              <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="如：两件分别属于 A/B 仓；外包装完好等" />
            </Field>
            <div className="row right mt-12">
              <Button onClick={() => nav('/mw/guide')}>查看退包指引</Button>
              <Button variant="primary" disabled={submitting} onClick={submit}>
                {submitting ? '创建中…' : `创建组织并提交客服核准（已选 ${selectedUnits.length} 件）`}
              </Button>
            </div>
          </Card>
        </>
      )}
    </>
  )
}
