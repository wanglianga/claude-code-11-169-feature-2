import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, fen, fmtTime, MW_ORG_STATUS_LABEL, MW_ROUTE_LABEL } from '../../api'
import { useAuth } from '../../auth'
import { Badge, Button, Card, Empty, Loading } from '../../components/ui'

export default function MwHub() {
  const { user } = useAuth()
  const nav = useNavigate()
  const [orgs, setOrgs] = useState<any[]>([])
  const [wb, setWb] = useState<any>(null)
  const [loading, setLoading] = useState(true)

  const load = () => Promise.all([api.mwOrgs(), api.mwWorkbench()]).then(([o, w]) => { setOrgs(o); setWb(w) })
  useEffect(() => { load().finally(() => setLoading(false)) }, [])

  if (loading) return <Loading />
  const role = user?.role
  const isCustomer = role === 'customer'
  const isCp = role === 'consolidation' || role === 'admin'
  const isWh = role === 'warehouse' || role === 'admin'
  const isCs = role === 'cs' || role === 'admin'

  return (
    <>
      <div className="page-head spread">
        <div>
          <h1>多仓退件组织中心</h1>
          <p>责任仓指派 · 真实装包（包裹↔件多对多）· 外包/内转/改运逐段承运 · 拆包取出与剩余 · 各仓实收与跨段追查。
            运输签收与质量验收始终分离；一仓验明即可按主任务退款/换货协议继续。</p>
        </div>
        <div className="row">
          <Button onClick={() => nav('/mw/guide')}>退包指引</Button>
          {isCustomer || role === 'admin' ? (
            <Button variant="primary" onClick={() => nav('/mw/new')}>＋ 创建多仓退件</Button>
          ) : null}
        </div>
      </div>

      <div className="stat-grid">
        <div className="stat tone-violet" onClick={() => nav('/mw/new')}><div className="num">{wb?.counts?.org_active ?? 0}</div><div className="lbl">进行中组织单</div></div>
        <div className="stat tone-amber"><div className="num">{wb?.counts?.cp_unpack ?? 0}</div><div className="lbl">集中点待拆包</div></div>
        <div className="stat tone-cyan"><div className="num">{wb?.counts?.wh_unpack ?? 0}</div><div className="lbl">各仓待拆包实收</div></div>
        <div className="stat tone-red"><div className="num">{(wb?.counts?.misroute ?? 0) + (wb?.counts?.receipt_unknown ?? 0) + (wb?.counts?.investigation ?? 0)}</div><div className="lbl">错寄/回执未知/核查</div></div>
      </div>

      <Card title={isCustomer ? '我的多仓退件组织' : '全部多仓退件组织'}>
        {orgs.length === 0 ? <Empty text="还没有多仓退件组织；可先看「退包指引」或用 lin 账号对种子订单 O-MW-DEMO 创建" /> : (
          <div className="table-wrap"><table className="tbl">
            <thead><tr><th>组织单</th><th>顾客/订单</th><th>路径</th><th>状态</th><th>件/仓</th><th>已发生运费</th><th>异常</th><th></th></tr></thead>
            <tbody>{orgs.map((o) => {
              const st = MW_ORG_STATUS_LABEL[o.status] || { label: o.status, tone: 'gray' }
              const rt = MW_ROUTE_LABEL[o.route_mode] || { label: o.route_mode, tone: 'gray' }
              return (
                <tr key={o.id} className="clickable" onClick={() => nav(`/mw/${o.id}`)}>
                  <td className="mono">{o.id}<div className="tiny">{fmtTime(o.created_at)}</div></td>
                  <td>{o.customer_name}<div className="tiny mono">{o.order_id}</div></td>
                  <td><Badge tone={rt.tone}>{rt.label}</Badge></td>
                  <td><Badge tone={st.tone}>{st.label}</Badge></td>
                  <td>{o.item_count} 件 / {o.wh_count} 仓</td>
                  <td>{fen(o.fee_fen)}</td>
                  <td>{o.open_exceptions ? <Badge tone="red">{o.open_exceptions} 待处理</Badge> : <Badge tone="green">无未决异常</Badge>}</td>
                  <td onClick={(e) => e.stopPropagation()}><Button size="sm" variant="primary" onClick={() => nav(`/mw/${o.id}`)}>追查/处理</Button></td>
                </tr>
              )
            })}</tbody>
          </table></div>
        )}
      </Card>

      {!isCustomer && wb && (
        <div className="grid grid-2">
          {isCp && (
            <Card title="集中点待办（核外包 / 拆包分拨 / 保管）">
              {wb.cp_unpack_queue?.length === 0 && wb.extra_holds?.length === 0 && wb.unknown_segments?.length === 0
                ? <Empty text="集中点暂无待办" /> : (
                <>
                  <div className="section-title">已到场待拆包（{wb.cp_unpack_queue?.length || 0}）</div>
                  {wb.cp_unpack_queue?.map((p: any) => (
                    <div key={p.id} className="unit-pick" style={{ cursor: 'pointer' }} onClick={() => nav(`/mw/${p.org_id}`)}>
                      <div style={{ flex: 1 }}>
                        <b className="mono">{p.tracking_no || p.id}</b>
                        <div className="tiny">{p.label} · 到场 {fmtTime(p.received_at)}</div>
                      </div>
                      <Button size="sm" variant="warn">去拆包</Button>
                    </div>
                  ))}
                  <div className="section-title mt-12">未申报额外物保管（{wb.extra_holds?.length || 0}）</div>
                  {wb.extra_holds?.map((h: any) => (
                    <div key={h.id} className="unit-pick" style={{ cursor: 'pointer' }} onClick={() => nav(`/mw/${h.org_id}`)}>
                      <div style={{ flex: 1 }}>
                        <Badge tone="orange">额外物</Badge> <span className="tiny">{h.item_desc}</span>
                        <div className="tiny mono">{h.node_name} · {h.id}</div>
                      </div>
                      <Button size="sm">处置</Button>
                    </div>
                  ))}
                  <div className="section-title mt-12">回执未知段（{wb.unknown_segments?.length || 0}）</div>
                  {wb.unknown_segments?.map((s: any) => (
                    <div key={s.id} className="unit-pick" style={{ cursor: 'pointer' }} onClick={() => nav(`/mw/${s.org_id}`)}>
                      <div style={{ flex: 1 }}><b className="mono">{s.tracking_no}</b>
                        <div className="tiny">{s.seg_type} → {s.to_node_id} · {s.package_role}</div></div>
                      <Badge tone="orange">回执未知</Badge>
                    </div>
                  ))}
                </>
              )}
            </Card>
          )}

          {isWh && (
            <Card title="各仓待办（实收 / 验收 / 错寄改运）">
              {wb.wh_unpack_queue?.length === 0 && wb.misroute_holds?.length === 0 && wb.inspect_queue?.length === 0
                ? <Empty text="各仓暂无待办" /> : (
                <>
                  <div className="section-title">到仓待拆包实收（{wb.wh_unpack_queue?.length || 0}）</div>
                  {wb.wh_unpack_queue?.map((p: any) => (
                    <div key={p.id} className="unit-pick" style={{ cursor: 'pointer' }} onClick={() => nav(`/mw/${p.org_id}`)}>
                      <div style={{ flex: 1 }}><b className="mono">{p.tracking_no || p.id}</b>
                        <div className="tiny">{p.node_name} · {p.role} · 到场 {fmtTime(p.received_at)}</div></div>
                      <Button size="sm" variant="warn">去实收</Button>
                    </div>
                  ))}
                  <div className="section-title mt-12">错寄保件（{wb.misroute_holds?.length || 0}，需客服批准改运）</div>
                  {wb.misroute_holds?.map((h: any) => (
                    <div key={h.id} className="unit-pick" style={{ cursor: 'pointer' }} onClick={() => nav(`/mw/${h.org_id}`)}>
                      <div style={{ flex: 1 }}><Badge tone="red">错寄</Badge> <span className="tiny">{h.item_desc}</span>
                        <div className="tiny mono">{h.node_name} 持有 · {h.id}</div></div>
                      {isCs ? <Button size="sm" variant="danger">批准改运</Button> : <Badge tone="gray">待 cs01</Badge>}
                    </div>
                  ))}
                  <div className="section-title mt-12">已实收待质量验收（{wb.inspect_queue?.length || 0}）</div>
                  {wb.inspect_queue?.map((i: any) => (
                    <div key={i.id} className="unit-pick" style={{ cursor: 'pointer' }} onClick={() => nav(`/mw/${i.org_id}`)}>
                      <div style={{ flex: 1 }}><b className="mono">{i.unit_no}</b>
                        <div className="tiny">{i.warehouse_name} · RMA {i.rma_id}（{i.rma_status}）</div></div>
                      <Button size="sm" variant="primary">去验收</Button>
                    </div>
                  ))}
                </>
              )}
            </Card>
          )}
        </div>
      )}

      {!isCustomer && wb && (wb.investigations?.length > 0) && (
        <Card title="开放中的物流核查" className="mt-16 mb-0">
          <div className="table-wrap"><table className="tbl">
            <thead><tr><th>核查单</th><th>组织</th><th>原因</th><th>范围件</th><th>状态</th><th></th></tr></thead>
            <tbody>{wb.investigations.map((v: any) => (
              <tr key={v.id} className="clickable" onClick={() => nav(`/mw/${v.org_id}`)}>
                <td className="mono">{v.id}</td><td className="mono">{v.org_id}</td>
                <td>{v.reason}</td><td className="mono tiny">{JSON.parse(v.scope_item_ids || '[]').length} 件</td>
                <td><Badge tone="orange">{v.status}</Badge></td>
                <td><Button size="sm">追查</Button></td>
              </tr>
            ))}</tbody>
          </table></div>
        </Card>
      )}
    </>
  )
}
