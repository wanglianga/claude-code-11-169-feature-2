import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, fen } from '../../api'
import { Button, Card, Loading } from '../../components/ui'

/** 顾客退包指引：多仓退件的两条实物路径、费用时间口径与分步打包说明。 */
export default function MwGuide() {
  const nav = useNavigate()
  const [meta, setMeta] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  useEffect(() => { api.mwMeta().then(setMeta).finally(() => setLoading(false)) }, [])
  if (loading) return <Loading />

  const co = meta?.sample_ab
  const di = co?.direct
  const whNodes = (meta?.nodes || []).filter((n: any) => n.kind === 'WAREHOUSE')
  const cpNode = (meta?.nodes || []).find((n: any) => n.kind === 'CONSOLIDATION')

  return (
    <>
      <div className="page-head spread">
        <div>
          <h1>多仓退件 · 顾客退包指引</h1>
          <p>
            一个订单里的商品可能分属<b>不同责任仓</b>。集中点签收整箱只能证明「箱子到了」，
            不能让两个仓都凭这一条轨迹退款。本平台用<b>原件身份贯穿装包→拆包→内转→最终验收</b>的
            多仓退件协议（MULTI_WAREHOUSE_RETURN_V1），承运与交接全部为本地模拟、逐件记录。
          </p>
        </div>
        <div className="row">
          <Button onClick={() => nav('/mw')}>返回多仓中心</Button>
          <Button variant="primary" onClick={() => nav('/mw/new')}>创建我的多仓退件</Button>
        </div>
      </div>

      <div className="notice notice-info">
        两条路径商家都接受，<b>你可以任选其一</b>；页面按你真实的装包、承运和到仓动作计算费用与时间，
        不做最短路线推荐、也不自动分仓——责任仓由客服/订单行预先录入，系统只按录入的责任仓组织交接。
      </div>

      <div className="grid grid-2">
        <Card title="路径一：多仓物合为一包 → 寄集中点（合包路线）">
          <div className="mw-route-flow">
            <span className="mw-node mw-node-customer">顾客</span>→
            <span className="mw-node mw-node-cp">{cpNode?.name || '集中点'}</span>→
            <span className="mw-node mw-node-wh">仓 A</span>
            <span className="mw-split">/</span>
            <span className="mw-node mw-node-wh">仓 B</span>
          </div>
          <ul className="mw-steps">
            <li>把<b>所有责任仓的获准退回件合装成 1 个外包</b>，按指引逐件勾选实际装入的件（一件只能在一个包里）。</li>
            <li>首程只付 <b>1 包首程费 {fen(meta?.tariff?.FIRST_LEG?.fee_per_package_fen)}</b>（{meta?.tariff?.FIRST_LEG?.transit_days} 日到集中点）；你少分包、可能少付首程费用。</li>
            <li>集中点核外包外观与整箱到场，<b>拆包时记录本次真正取出的件、剩余件与未见件</b>；额外未申报物独立保管待查。</li>
            <li>集中点按责任仓<b>逐件内转</b>：每仓 1 个内包，内转 <b>{fen(meta?.tariff?.INTERNAL_TRANSFER?.fee_per_piece_fen)}/件</b>、{meta?.tariff?.INTERNAL_TRANSFER?.transit_days} 日，当天分拨无等待。</li>
            <li>代价：集中点增加保管与分拨，<b>最后一个仓较晚验收</b>；但各仓验收/退款互相独立，一仓先明先退。</li>
          </ul>
          {co && (
            <div className="code-block">
              题面 A/B 各 1 件、均合格：1 外包 + 2 内包 = {co.segment_count} 段承运
              {'\n'}费用 = 800 + 300 + 300 = {fen(co.total_fee_fen)}（{co.total_fee_fen / 100} 元）
              {'\n'}时间 = 首程 2 日 + 内转 2 日（当天分拨）→ 最终仓第 {co.eta_days_max} 日收
            </div>
          )}
        </Card>

        <Card title="路径二：按责任仓生成顾客直寄包（直寄路线）">
          <div className="mw-route-flow">
            <span className="mw-node mw-node-customer">顾客</span>→
            <span className="mw-node mw-node-wh">仓 A</span>
            <span className="mw-split">；</span>
            <span className="mw-node mw-node-customer">顾客</span>→
            <span className="mw-node mw-node-wh">仓 B</span>
          </div>
          <ul className="mw-steps">
            <li>系统按已录入的责任仓<b>生成 N 个直寄退包</b>，每个包只装对应仓的件，面单指向该仓。</li>
            <li>你需要<b>多次打包、分别交寄</b>，每个外包首程 {fen(meta?.tariff?.FIRST_LEG?.fee_per_package_fen)}（{meta?.tariff?.FIRST_LEG?.transit_days} 日）。</li>
            <li>各仓<b>早收、少内部转手</b>（无集中点内转段），通常第 2 日即可到仓验收。</li>
            <li>代价：你承担多个首程费用与多次打包；若贴错面单/塞错包，会出现「直寄到错仓」，由错仓保占用、客服获准改运沿原件身份转回。</li>
          </ul>
          {di && (
            <div className="code-block">
              题面 A/B 各 1 件、均合格：2 个外包 = {di.segment_count} 段承运（都是外部首程，不是 3 段）
              {'\n'}费用 = 800 × 2 = {fen(di.total_fee_fen)}（{di.total_fee_fen / 100} 元）
              {'\n'}时间 = 首程 {di.eta_days_max} 日 → 两仓第 {di.eta_days_max} 日收
            </div>
          )}
        </Card>
      </div>

      <Card title="责任仓与节点（本地演练主数据）" className="mt-16">
        <div className="table-wrap">
          <table className="tbl">
            <thead><tr><th>节点</th><th>类型</th><th>城市</th><th>职责边界</th></tr></thead>
            <tbody>
              {(meta?.nodes || []).map((n: any) => (
                <tr key={n.id}>
                  <td className="mono">{n.id}<br />{n.name}</td>
                  <td>{n.kind === 'CONSOLIDATION' ? <span className="badge badge-violet">集中点</span> : <span className="badge badge-cyan">责任仓</span>}</td>
                  <td className="tiny">{n.city}</td>
                  <td className="tiny" style={{ maxWidth: 560 }}>{n.address}；{n.note || '最终质量验收归责任仓；集中点不重复增加商品销售可用数'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="tiny mt-8">
          测试账号：集中点 <b>cp01 / demo123</b>（周集）；仓A <b>wh01</b>（王仓）；仓B <b>whb01</b>（吴仓）；客服 <b>cs01</b>；财务 <b>fin01</b>；顾客 <b>lin</b>。
          种子订单 <span className="mono">O-MW-DEMO</span> 已含 A/B 两仓各一件，可直接在「创建多仓退件」中体验。
        </p>
      </Card>

      <Card title="每个环节的事实边界（重要）" className="mt-16 mb-0">
        <div className="grid grid-2">
          <div>
            <div className="section-title">✅ 系统会记录什么</div>
            <ul className="mw-steps">
              <li>责任仓与获准退回件（直接挂原订单行/件）；</li>
              <li>真实装包关系：哪个原件这次确实封进了哪个包（一件同时只能在一个生效包内）；</li>
              <li>每段承运的交寄/签收时间、运单号与按件数计算的费用；</li>
              <li>拆包「本次取出 / 剩余 / 未见 / 额外物」四类实物记录；</li>
              <li>各仓实收、逐件质量验收、退款/换货预留的主任务合法事件。</li>
            </ul>
          </div>
          <div>
            <div className="section-title">🚫 系统不会做什么</div>
            <ul className="mw-steps">
              <li>不会凭集中点签收整箱就让两家仓退款；</li>
              <li>不会把装包计划清单当成实物全部在场；</li>
              <li>不会在集中点把退回商品增加销售可用数（质量归责任仓，合格件入隔离桶）；</li>
              <li>不会为错寄改运另建可退款副本（始终沿同一原件身份与原 RMA 件）；</li>
              <li>两仓未齐时，不会把未明件一并完结；已验明一仓可按主任务验后退款/换货预留先行。</li>
            </ul>
          </div>
        </div>
        <div className="row right mt-12">
          <Button onClick={() => nav('/drill')}>去演练中心看 8 个多仓剧本</Button>
          <Button variant="primary" onClick={() => nav('/mw/new')}>按指引创建退包</Button>
        </div>
      </Card>
    </>
  )
}
