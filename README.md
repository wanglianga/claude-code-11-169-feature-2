# 网店售后退换货演练平台（React + TypeScript + FastAPI + SQLite）

一个可一键启动的网店售后（退货退款 / 同款同价换货）全流程演练应用，完整落实题目要求的
**库存承诺时点协议**、角色分工、逐件验收、差异复核、按合格件原实付退款、替换真实补发、
支付回执丢失查询、获准调整与逐项对账；并在本迭代新增 **多仓退件组织协议
`MULTI_WAREHOUSE_RETURN_V1`**：直接给原订单行/具体件录入责任仓与获准退回件，
顾客、集中点与各仓使用本地承运模拟和**逐件交接**，退件身份贯穿装包、拆包、内转与最终验收，
支持「合包经集中点」与「按责任仓直寄」两条路径、途中错寄/少件/回执未知/内包丢失/
部分退款后剩余包裹才到等全部异常的独立处理与跨段追查。承运、库存、款项全部为**本地演练端**，
不接真实商店、快递或银行。

- 前端：React 18 + TypeScript + Vite + React Router（中文界面，角色化工作台）
- 后端：FastAPI + Pydantic + 原生 sqlite3（WAL，`BEGIN IMMEDIATE` 写事务保证竞争安全）
- 数据库：SQLite（文件 `data/aftersales.db`，首次启动自动建表并播种；多仓主数据幂等补齐）
- 部署：根目录多阶段 `Dockerfile` + `docker-compose.yml`，单容器同时提供 API 与前端构建产物

> 本项目是**全栈应用**（含供用户完成业务操作的前端页面）；FastAPI 仍自带 OpenAPI/Swagger：
> 启动后访问 <http://localhost:8000/docs>，多仓接口前缀 `/api/mw`（21 个路由）。

---

## 1. 核心决策：换货替换件何时形成库存承诺？

题目给出两种商家都认可的承诺时点，并要求「落实一套库存协议，不要求两个库存引擎」。
本平台**选定并实现协议一：`APPROVE_RESERVE_V1` —— 客服批准换货申请的同一数据库事务内，
把同款同规格替换件从可售库存原子转为「预留」**。承诺说明页（`/commitment`）同时用纯计算轨迹
对照协议二（验收入仓后才预留）在题目五日样例下的不同结果，但不实现第二套库存引擎。

精确规则（后端 `backend/app/domain.py`）：

1. 库存按 **SKU（商品型号 + 规格的精确键）** 分三个桶记账：
   `stock_on_hand`（可售在库，含已预留）、`stock_reserved`（换货预留）、`stock_quarantine`（退回合格件隔离保管）；
   `available = on_hand - reserved`。所有变动追加 `stock_ledger`（append-only）。
2. 客服「批准换货」与预留处于**同一事务**：`available ≥ 1` 时生成 `ACTIVE` 预留、`reserved + 1`，
   **库存承诺此刻形成**；`available = 0` 时生成 `WAITING` 预留并进入 FIFO 等待队列，
   页面明确提示「承诺尚未形成」，顾客必须**明确选择继续等补货或改退款**，不假称批准保证现货。
3. **预留 ≠ 出库**。顾客撤销只释放本申请、本具体件名下未消耗的预留（`ACTIVE→RELEASED`）并解锁具体件，
   释放/补货触发等待队列 FIFO 分配（销售等待→出库交付；换货等待→激活预留）。
4. 补发岗真实发货时才同时 `on_hand -1, reserved -1`（`EXCHANGE_OUT`），预留转 `CONSUMED`；
   **已发出的预留不可能再释放回可售**。
5. 同型号不同规格是不同 SKU，库存与预留绝不按型号名混用；一张申请只能含同一精确规格的具体件。
6. **同一具体件任一时刻只能占用一张未结束售后申请**（申请即置 `IN_RMA + current_rma_id`，
   并有跨单重复校验）；并发争用由 SQLite 写锁 + 读-改-写守卫保证「两人争最后件只许一人取得有效占用」。

题目五日样例在本协议下的真实演算结果（剧本 `canonical-five-days`，13 项断言全过）：

| 时间 | 动作 | 本协议演算结果 |
| --- | --- | --- |
| 第0日 | A/B 获准换货 | 各预留 1 件，`reserved=2, available=0`，承诺形成 |
| 第1日 | C/D 依序各买1件 | 无现货，进入销售等待队列 |
| 第2日 | B 未寄并撤销 | 仅释放 B 自己的预留 → FIFO 分给 C，C 当日交付 |
| 第3日 | A 退物验收合格 | A 的预留早已有效 → 当日真实补发并妥投；A 原物入隔离桶 |
| 第5日 | 补货 2 件到仓 | D 按队列取得 1 件；最终 `on_hand=1, reserved=0, quarantine=1` |

协议二的对照（C/D 第1日买走两件、A 第3日无替换件只能等第5日或明确改退款）由
`GET /api/drill/whatif/protocol-b` 纯函数生成、在承诺说明页与演练中心展示，**不写库**。

---

## 2. 多仓退件组织协议 `MULTI_WAREHOUSE_RETURN_V1`（本迭代新增）

### 2.1 要解决的问题与设计原则

一个退货包裹里装了两个仓的商品，集中点签收整箱**只能证明箱子到了**，不能让两家仓都凭这一条轨迹
给顾客退款。本平台新增独立的多仓退件组织层（后端 `backend/app/mw.py` + `routers/mw.py`，
剧本 `backend/app/mw_scenarios.py`，前端 `frontend/src/pages/mw/`），并与主任务 RMA 协议打通：

1. **责任仓直接录入原订单行与获准退回件**：`mw_org_items` 以 `order_units` 实物件为身份粒度，
   每件指定 `warehouse_id`（责任仓 `mw_nodes`：集中点 `MW-CP`、仓A `MW-WHA`、仓B `MW-WHB`）
   与处理方式（`RETURN_REFUND` / `EXCHANGE`）；建组织时按 **(责任仓, SKU, 处理方式)** 分组调用
   主任务 `domain.apply_rma` / `cs_decide`，所以验收、退款、`APPROVE_RESERVE_V1` 换货预留、
   争议复核、支付回执查询、对账全部复用既有合法路径，MW 只桥接「对应商品的合法实物事件」。
2. **身份贯穿**：同一个 `MwOrgItem`（= 同一个 `order_unit`）贯穿装包关系、拆包记录、承运段、
   内转/改运、各仓实收与验收；错寄改运沿原件身份新建 `REROUTE` 包，**绝不另建可退款副本**
   （有部分唯一索引 `mw_package_items ... WHERE state='ACTIVE'` 与对账检查兜底）。
3. **包裹与商品是多对多的实际装包关系**（`mw_package_items`，含 `ACTIVE/REMOVED` 历史）：
   同一原件同一时刻只能有一条生效装包关系——「一件被塞进两包」在第二次装包时被
   `ITEM_PACKED_TWICE` 拦截并随事务回滚；拆包取出后关系置 `REMOVED`，改运可与新包建立关系。
4. **拆包记录实物真相**（`mw_unpacks`）：每次拆包必须记录本次**真正取出的件** `taken`、
   **仍在包内的剩余件** `remaining`、有装包关系但未见的**短少件** `missing`（由系统据装包关系推导）、
   以及**未申报额外物** `extra_items`（自动生成 `mw_holds=EXTRA_UNDECLARED` 独立保管待查，
   不套进原订单、不入库存、不退款）。计划/装包清单不等于实物全在。
5. **运输签收与质量验收始终可分**：承运段 `mw_segments` 的 `arrive` 只是运输签收/整包到场；
   责任仓拆包实收才桥接主任务 RMA 到场（补一条 `BRG-` 桥接运单），随后 `mw.inspect` 才提交
   逐件质量结论；集中点只核外包外观与内件到场，**不在中转点重复增加商品销售可用数**，
   合格退回件仍由责任仓验收后经主任务入隔离桶。
6. **异常独立处理、进度不互相阻塞**：物流核查 `mw_investigations` 的范围严格限定
   该段/该包**实际所含件**（跨包越界返回 `SCOPE_NOT_IN_PACKAGE`）；某内包丢失只核查其所含件，
   另一内包已收事实与退款保留；两仓未齐不妨碍已验明一仓按主任务验后退款/换货预留继续，
   未明件不得一并完结（组织状态 `PARTIAL_DONE` → `COMPLETED` 由实时 RMA 终态推导）。

### 2.2 两条实物路径与题面 A/B 样例（页面按真实动作计费计时）

协议下提供两种商家都接受、顾客可任选的组织路径（`route_mode`）；费用口径固化在 `mw.TARIFF`：
首程外包 **每包 800 分（8 元）/ 2 日**；集中点内转与获准改运 **每件 300 分（3 元）/ 2 日**。
费用在段交寄时按段类型与**真实装包件数**快照到 `mw_segments.fee_fen`，时间取真实交寄/签收时间戳。

| 路径 | 段构成（A/B 各 1 件、均合格、无等待） | 段数 | 费用 | 到仓时间 |
| --- | --- | --- | --- | --- |
| `CONSOLIDATED` 合包经集中点 | 1 个顾客合包外包（首程→集中点，8 元）＋ 2 个集中点内包（仓A/仓B 各 1 件，各 3 元）＝ **1 首程 + 2 内转** | **3 段** | **1400 分 = 14 元** | 首程第 0 日交、第 2 日集中点签收并当天分拨、内转 2 日 → **最终仓第 4 日收** |
| `DIRECT` 按责任仓直寄 | 2 个顾客直寄外包（仓A/仓B 各 1 包，每包 8 元）＝ **2 个外部首程** | **2 段** | **1600 分 = 16 元** | 首程 2 日 → **第 2 日两仓收** |

> 关键防误称：合包路线的 3 段里只有 **1 段是外部首程**，另外 2 段是集中点内转；
> 直寄路线的 2 段才都是外部首程。系统在费用汇总中分别计数 `first_leg_count/internal_count/reroute_count`，
> 剧本 `mw-ab-routes-cost` 对上述数字与日期偏移做了逐断言（12 项）。

两条路径的取舍（页面指引 `/mw/guide` 完整说明）：合包顾客少分包、可能少付首程费用，
但集中点增加保管与分拨、最后仓较晚验收；直寄各仓早收、少内部转手，却要求顾客多次打包、承担多个首程。
平台**不做最短路线推荐或自动分仓算法**——分仓只按已录入的责任仓分组。

### 2.3 五个演示点对应的 8 个剧本（演练中心可一键运行，均调用与 HTTP 相同的领域服务）

| 剧本 key | 对应题面演示点 | 关键断言 |
| --- | --- | --- |
| `mw-ab-routes-cost` | **A/B 双路径费用时间样例**（合包 3 段 14 元第4日 / 直寄 2 段 16 元第2日） | 12 |
| `mw-double-pack` | **一件被塞进两包**：`ITEM_PACKED_TWICE` 拦截、坏包回滚、纠正后完成 | 4 |
| `mw-outer-short-extra` | **外包已收内件短少**：拆包取出 A/短少 B、额外鼠标独立保管、A 仓先退 100、B 仅对外包段开核查、跨包越界被拒 | 10 |
| `mw-inner-lost-other-kept` | **某内包丢失**：仅对实际所含 B 开 `INNER_LOST` 核查；A 内包已收/验收/退款事实保留 | 5 |
| `mw-receipt-unknown` | **分拨回执未知**：`UNKNOWN` 时拆包被 `BAD_STATE` 拒绝；按原运单查询幂等确认后 B 才完成 | 6 |
| `mw-direct-wrong-warehouse` | **直寄到错仓**：仓A收B件/仓B收A件保错寄占用；客服批准 `REROUTE` 沿原件身份改运；全程仅 2 张 RMA、2 笔各 100 退款、总费 2200（1600+600） | 7 |
| `mw-partial-refund-late` | **部分退款后剩余包裹才到**：A 第2日先退 100（`PARTIAL_DONE`），B 第6日才到再退，跨度 6 天 | 4 |
| `mw-exchange-independent` | **两仓未齐不阻塞**：A 仓换货批准即 `ACTIVE` 预留→验收→真实补发妥投 `CONSUMED`；B 仍在途，随后退款完结 | 7 |

8 个剧本合计 **55 项断言全部通过**；加上原 10 个剧本 66 项，`run-all` 共 **18 个剧本 / 121 项断言**。

### 2.4 页面与角色

| 页面 | 路由 | 角色 | 内容 |
| --- | --- | --- | --- |
| 顾客退包指引 | `/mw/guide` | 全部（顾客为主） | 两条路径图解、题面费用时间表、分步打包说明、节点职责与事实边界 |
| 多仓中心/工作台 | `/mw` | 全部（顾客看本人组织；集中点/仓管/客服看待办队列） | 组织列表（路径/状态/件仓数/运费/异常）、集中点待拆包/额外物/回执未知、各仓待实收/错寄/待验收、开放核查 |
| 创建多仓退件 | `/mw/new` | 顾客（admin 可代 `u_lin`） | 选订单→勾选具体件→逐件选责任仓与退款/换货→选路径→同口径实时费用时间估算→提交 |
| 跨段追查与处理 | `/mw/:id` | 全部（按角色开放动作） | 费用/时间/各仓进度、件级身份与 RMA/退款、包裹装包关系与拆包记录、承运段签收/回执丢失/查询、拆包/装包/验收/核查弹窗、集中点分拨、错寄批准改运、额外物处置、append-only 事件时间线 |

新增演示账号（密码均 `demo123`，登录页一键填充）：`cp01` 周集（角色 `consolidation`，
多仓集中点经办：核外包、拆包分拨、保管）、`whb01` 吴仓（角色 `warehouse`，仓B 实收验收）；
仓A 复用 `wh01` 王仓、客服 `cs01`、财务 `fin01`、顾客 `lin`。种子订单 **`O-MW-DEMO`**
属于 lin，含 `L-MW-DEMO-A`（SKU `P-MW-A-EP`，责任仓 `MW-WHA`，件 `MW-A-0001`）与
`L-MW-DEMO-B`（SKU `P-MW-B-KB`，责任仓 `MW-WHB`，件 `MW-B-0001`）各一件，可直接在页面走完整流程。

### 2.5 多仓 API 速览（完整文档见 `/docs`，标签 `multi-warehouse-returns`）

- 元信息/工作台：`GET /api/mw/meta`（费率/节点/题面双路径报价）、`GET /api/mw/workbench`
- 组织：`GET/POST /api/mw/orgs`、`GET /api/mw/orgs/{id}`、`POST /api/mw/orgs/{id}/approve|inner-transfers|sort-dispatch|inspect|refresh`
- 包裹：`POST /api/mw/orgs/{id}/packages`、`POST /api/mw/packages/{pid}/pack|seal|handover|unpack`
- 承运段演练：`POST /api/mw/segments/{sid}/arrive|receipt-loss|query`
- 保管/改运/核查：`POST /api/mw/holds/{hid}/reroute|resolve`、`POST /api/mw/investigations`、`POST /api/mw/investigations/{id}/update`

多仓不变量已并入 `GET /api/ops/reconcile`：件身份↔主任务 RMA 指针一致、同一原件无两条生效装包关系、
段费用=口径×真实件数、拆包取出/剩余/短少不重叠、核查范围不越组织/包、额外物不挂单、
错寄改运精确关联本 hold 的 REROUTE 包且沿同一原件。

---

## 3. 页面与交付物地图

| 题目要求的页面 | 路由 | 说明 |
| --- | --- | --- |
| 顾客申请与承诺说明 | `/apply`、`/commitment` | 选订单→勾选具体件→退货退款/同款换货；未知交付日期强制补证；两种承诺时点对照 |
| **多仓退包指引** | `/mw/guide` | 两条实物路径图解、A/B 样例费用时间（合包 14 元/第4日、直寄 16 元/第2日）、分步装包说明 |
| **多仓中心/集中点/各仓工作台** | `/mw` | 组织列表与角色待办：集中点核外包/拆包分拨/保管、各仓实收/验收/错寄改运、回执未知与核查 |
| **多仓创建与装包拆包** | `/mw/new`、`/mw/:id` | 录入责任仓与获准件、选路径、实时费用估算；真实装包关系、拆包取出/剩余/额外物、承运段与跨段追查、全部角色操作 |
| 客服处理 | `/cs` | 资格/30日期限/规格/补证核验，批准（同事务预留）/驳回/要求补证；多仓组织核准在 `/mw/:id` |
| 仓检差异 | `/warehouse` | 单仓流程：包裹到场登记、逐件验收（合格/错物/少件/损坏）、差异由**非原经办**复核；多仓各仓实收验收在 `/mw/:id` |
| 替换库存与真实补发 | `/dispatch` | 三桶库存、台账、等待队列、补货分配、补发发货、承运妥投、末件竞争、对账 |
| 退款及未完事项 | `/finance`、`/pending` | 退款发起/回执丢失按号查询/幂等；资金调整审批付款；九类待办聚合 |
| 我的售后与详情 | `/my-rmas`、`/rma/:id` | 时间线、预留状态、运单、退款、按角色开放的全部操作（多仓件可跳转对应 RMA） |
| 演练中心 | `/drill` | **18 个**可重复运行的剧本（10 主任务 + 8 多仓），含轨迹与逐项断言 |
| 登录 | `/login` | 10 个测试账号一键填充登录（含集中点 cp01、仓B whb01） |

每个售后单详情页（`/rma/:id`，组件 `src/components/RmaPanel.tsx`）按登录角色内联开放
补证、批准、交寄、到场、验收、复核、撤销、等待/改退款选择、退款发起与查询、调整申请、
补发与妥投等全部操作，并展示 append-only 事件时间线。

### 演练剧本（`backend/app/scenarios.py` + `backend/app/mw_scenarios.py`，均调用与 HTTP 相同的领域服务）

主任务 10 个剧本如下；**多仓退件 8 个剧本（题面五个演示点 + A/B 费用时间样例）见第 2.3 节专表**。
`run-all` 共 18 个剧本 / 121 项断言，全部通过。

| 剧本 key | 对应题目演示点 | 断言 |
| --- | --- | --- |
| `canonical-five-days` | 五日样例（批准即预留协议完整演算） | 13 |
| `short-pack` | **拆包少件**：两件各实付50、合格退1件只退50；原经办不能自审 | 6 |
| `wrong-extra` | **错物/多塞一件独立核查**，不按整单退款、不混规格库存 | 4 |
| `duplicate-unit` | **跨申请重复退同一具体件**被 `UNIT_OCCUPIED` 拦截，撤销后恢复 | 5 |
| `cancel-race` | **撤销与收货同刻**：8 轮真实线程竞争，唯一生效且账目一致 | 9 |
| `last-unit-race` | **旧库存页抢末件**：并发购买仅一人出库，另一人排队 | 4 |
| `payment-lost` | **支付回执丢失**：UNKNOWN→按原退款号查询→幂等唯一钱账 | 6 |
| `miscount-stock` | **换货后原物被误计销售库存**：错误更正 422 拦截，RESHELF 获批后才转可售 | 6 |
| `post-exchange-adjust` | **换货已发后又请求退钱**：直接退款被拒，走获准调整单独付款、不双履约 | 6 |
| `stockout-choice` | 无库存时顾客**明确选择继续等补货 / 改退款**两条路径 | 7 |

---

## 4. 技术栈与目录

```
/workspace/169-feature-2
├── Dockerfile                 # 多阶段：node 构建前端 → python:3.12-slim 运行
├── docker-compose.yml         # 一键启动，SQLite 数据卷持久化
├── .dockerignore
├── README.md
├── data/                      # 运行时 SQLite（首次启动自动生成，已 gitignore）
├── backend/
│   ├── requirements.txt
│   ├── pytest.ini
│   ├── scripts/verify_e2e.py  # 对运行中服务的 73 项 HTTP 端到端验证（含多仓协作流）
│   ├── tests/                 # 26 个 pytest（18 剧本断言 + 领域不变量 + HTTP 流程 + 多仓）
│   └── app/
│       ├── main.py            # FastAPI、CORS、SPA 托管与深链接回退（挂载 api + mw 路由）
│       ├── db.py              # SQLite schema（含 mw_* 多仓表）、事务、种子数据、增量迁移
│       ├── auth.py            # HMAC 令牌与角色依赖（含 consolidation 集中点角色）
│       ├── domain.py          # 主任务领域服务/状态机/库存台账/退款/调整/对账
│       ├── mw.py              # 多仓退件组织领域：责任仓/装包/承运段/拆包/交接/改运/核查/对账
│       ├── scenarios.py       # 10 个主任务剧本 + 注册 8 个多仓剧本 + 协议二纯算对照
│       ├── mw_scenarios.py    # 8 个多仓剧本（题面五演示点 + A/B 样例 + 换货独立）
│       └── routers/
│           ├── api.py         # 主任务全部 /api 路由（含 cp01/whb01 账号元信息）
│           └── mw.py          # 多仓 /api/mw 21 个路由（角色鉴权）
└── frontend/
    ├── package.json / vite.config.ts / tsconfig.json
    └── src/
        ├── api.ts             # 类型化 API 客户端、金额/状态/多仓字典
        ├── auth.tsx           # 登录态 Context（consolidation 首页 /mw）
        ├── App.tsx            # 路由与角色化导航（含 /mw、/mw/guide、/mw/new、/mw/:id）
        ├── styles.css
        ├── components/        # ui.tsx、RmaPanel.tsx、ScenarioView.tsx
        └── pages/
            ├── Login/Shop/Apply/Commitment/MyRmas/RmaDetail
            ├── CsWorkspace/Warehouse/Finance/Dispatch/Drill/Pending
            └── mw/            # MwGuide（退包指引）、MwHub（中心工作台）、
                               # MwNew（创建组织）、MwDetail（跨段追查与全部操作）
```

金额一律以**整数分**存储与计算（前端显示元）；订单行快照保存商品规格、整数分实付单价、
已交付量与原付款人；售后退款始终回到订单 `payer_user_id`。

---

## 5. 本地启动

> 容器内已预装运行时：Python 3.12.10（`/opt/python-3.12/bin/python3`）、Node 22.14 / npm 10.9
> （`/opt/node-22/bin/node`、`/opt/node-22/bin/npm`）。下列命令在本工作区已实际执行通过。

### 方式 A：Docker Compose 一键启动（推荐交付方式）

```bash
cd /workspace/169-feature-2
docker compose up --build
# 打开 http://localhost:8000 （前端与 API 同源；Swagger 在 /docs）
# 数据持久化在命名卷 aftersales-data（容器内 /app/data/aftersales.db）
docker compose logs -f
docker compose down          # 停止；加 -v 同时删除数据卷
```

Dockerfile 内 pip 使用清华镜像、npm 使用 npmmirror（均带官方源回退）。
当前验证容器内无 Docker 守护进程，故镜像构建未在本环境执行；应用本身已用下述本机方式完整验证。

### 方式 B：本机单进程（后端托管已构建的前端）

```bash
# 1) 后端依赖（工作区已创建 backend/.venv 并安装好依赖）
cd /workspace/169-feature-2/backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt \
  -i https://pypi.tuna.tsinghua.edu.cn/simple

# 2) 前端构建（依赖已安装在 frontend/node_modules）
cd /workspace/169-feature-2/frontend
/opt/node-22/bin/npm install --registry=https://registry.npmmirror.com
./node_modules/.bin/npm run build        # 产物 frontend/dist

# 3) 启动后端（会自动托管 frontend/dist，并把 /cs 等深链接回退到 index.html）
cd /workspace/169-feature-2/backend
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

打开 <http://localhost:8000>。删除 `data/aftersales.db*` 后重启即恢复初始种子。

### 方式 C：前后端开发模式（热更新）

```bash
# 终端 1：后端
cd /workspace/169-feature-2/backend && .venv/bin/uvicorn app.main:app --reload --port 8000

# 终端 2：前端（Vite 5173，/api 代理到 127.0.0.1:8000）
cd /workspace/169-feature-2/frontend && /opt/node-22/bin/npm run dev
# 打开 http://localhost:5173
```

### 重置演示数据

- 界面：用 `admin` 登录 → 调用 `POST /api/admin/reset`（管理员工具，或在演练页重新运行剧本，剧本按 tag 自清重跑）。
- 命令行：`rm -f /workspace/169-feature-2/data/aftersales.db*` 后重启后端。

---

## 6. 测试账号（密码均为 `demo123`）

登录页提供一键填充按钮；也可直接在登录表单输入。

| 账号 | 姓名 | 角色 | 用途 |
| --- | --- | --- | --- |
| `lin` | 林晓 | 顾客 | 主顾客：订单含 14/25 天内交付、45 天超 30 日期限、**交付日期未知需补证**等样例；原付款人 |
| `he` | 何雨 | 顾客 | 第二位顾客 |
| `cs01` | 陈静 | 客服 | 核资格、批准换货（形成预留）、要求补证、调整审批 |
| `wh01` | 王仓 | 仓管（仓A） | 到场登记、逐件验收（差异原经办）；多仓组织中负责仓A `MW-WHA` 实收验收 |
| `wh02` | 李复核 | 仓管 | **仓检争议非原经办复核**（wh01 不能自审，后端 403） |
| `whb01` | 吴仓 | 仓管（仓B） | **多仓新增**：负责仓B `MW-WHB` 的直寄/内转包实收与逐件验收 |
| `cp01` | 周集 | 集中点 | **多仓新增**（角色 `consolidation`）：核外包外观、拆包清点（取出/剩余/短少/额外物）、按责任仓逐件内转、未申报物独立保管、回执查询 |
| `fin01` | 钱进 | 财务 | 退款发起 / 按原退款号查询 / 调整付款（多仓各仓退款单同样在此付款） |
| `dp01` | 赵发 | 补发岗 | 替换件真实出库发货、模拟妥投 |
| `admin` | 管理员 | admin | 全部权限（仍受职责分离业务校验约束）、补货、重置、运行演练 |

建议体验路径：

1. `admin` 登录 → 演练中心「一键运行全部剧本」查看 **18 个剧本 / 121 项断言**轨迹；
2. 多仓主线：`lin` 登录 → 打开 `/mw/guide` 看两条路径 → `/mw/new` 对种子订单 `O-MW-DEMO`
   （A/B 两仓各一件）选「合包经集中点」创建 → 切 `cs01` 核准 → 切 `lin` 在 `/mw/:id`
   装包交寄 → 切 `cp01` 签收/拆包/分拨 → 切 `wh01`、`whb01` 分别签收拆包验收 →
   切 `fin01` 对两张退款单付款，观察组织变为「多仓全部完结」、运费 14 元/3 段；
3. 异常演示：演练中心直接运行 `mw-direct-wrong-warehouse`（错寄改运无副本）、
   `mw-outer-short-extra`（短少+额外物+部分退款）、`mw-receipt-unknown`（回执未知）等剧本，
   或在 `/mw/:id` 用「模拟回执丢失 / 对该包发起核查 / 批准改运」按钮手动演练；
4. 主任务单线：`lin` 对 `O-SEED-001`（两件耳机）发起申请，依次切换
   `cs01 → wh01/wh02 → dp01 → fin01` 完成协作闭环。

---

## 7. 验证方式与已实际执行的结果

以下验证均在本工作区真实执行（2026-12-08，Python 3.12.10 venv + Node 22.14），结论只记录实际输出：

1. **后端全量测试**：`cd backend && .venv/bin/python -m pytest tests/`
   → **`26 passed`**（基线 13 + 多仓新增 13：8 个 MW 剧本参数化断言、A/B 费用时间精确断言、
   双包装拦截/错寄身份断言、部分退款与换货独立断言、MW 元信息/新角色、TestClient 上的
   种子订单 `O-MW-DEMO` 合包全角色 HTTP 闭环含对账）。覆盖原 10 剧本全部内置断言、
   同一具体件唯一占用、部分合格只退 5000 分、争议复核非原经办 403、回执丢失幂等、
   末件并发唯一胜者、撤销/验收 6 轮竞争恒一致、全剧本运行后 `reconcile()` 全平衡。
2. **18 个剧本演算**：`scenarios.run_all()`（或演练中心「一键运行」）→ **18/18 `ok=True`**，
   断言合计 **121/121 通过**：主任务 10 剧本 66 项（13+6+4+5+9+4+6+6+6+7，含 8 轮真实线程竞争）；
   多仓 8 剧本 **55 项**（12+4+10+5+6+7+4+7），覆盖题面五个演示点与 A/B 样例
   （合包 3 段/1400 分/第 4 日、直寄 2 段/1600 分/第 2 日的精确数字与日期偏移）。
3. **真实 HTTP 端到端**：全新 `data/` 启动 `uvicorn app.main:app --host 127.0.0.1 --port 8000`
   后运行 `.venv/bin/python scripts/verify_e2e.py`（客户端超时 300s，`run-all` 18 剧本约 64s）
   → 退出码 0、**`VERIFY_OK`，73 项检查全部 PASS、0 FAIL**：健康检查、SPA 深链接回退、
   构建 JS 资源、**10 个账号**（含 cp01/whb01）登录角色、401 守卫、`run-all` 18 剧本、
   五日样例终态、lin 补证申请完整角色流程、以及新增的**多仓 HTTP 协作流**
   （meta 双路径报价 → lin 建合包组织 → 顾客越权核准 403 → cs01 核准 → 装两件交首程 800 分 →
   cp01 签收/拆包/当天分拨 2 内包各 300 分 → wh01/whb01 签收拆包实收 → 一次提交两仓验收 →
   fin01 两笔各 10000 退款成功 → 组织 COMPLETED、费用 1400/3 段 → 全局对账含多仓不变量通过）。
4. **前端类型与构建**：`cd frontend && ./node_modules/.bin/tsc --noEmit` → 退出码 0；
   `./node_modules/.bin/vite build` → 成功（55 模块；`dist/index.html` + CSS 16.21KB + JS 298.65KB）。
5. **多仓页面 jsdom 真实挂载冒烟**：临时安装 jsdom（`--no-save`，冒烟脚本用后已删除），
   以 `createRoot` + `MemoryRouter` 挂载真实 `App`/`AuthProvider`，对接运行中的服务与真实数据，
   对 `/mw/guide`、`/mw`（cp01 工作台）、`/mw/new`（lin，加载 O-MW-DEMO）、
   `/mw/:id`（lin 的已完结组织）共 **16 项断言全部 `SMOKE-PASS / ALL_RENDER_OK`**，
   覆盖关键文案、¥14.00/¥16.00 口径、件身份、COMPLETED 状态、事件时间线，且无严重运行时错误。
6. **手工/页面验证建议**：启动后按第 6 节四条体验路径点击；演练中心每个剧本可展开完整轨迹与断言；
   `/mw/:id` 可手动操作拆包弹窗、装包、验收、回执丢失/查询、批准改运、发起核查；
   `/dispatch` 的「运行钱物对账」与 `/api/ops/reconcile` 可查看含多仓检查的逐项平衡。

> 说明：本容器内没有 Docker 守护进程/`docker` CLI（`which docker` 无结果），因此未实际执行
> `docker compose build`；`Dockerfile`（多阶段：node:22-alpine 构建 → python:3.12-slim 运行，
> pip 清华源/npm npmmirror 带官方回退）与 `docker-compose.yml`（8000 端口、`aftersales-data`
> 卷、健康检查）按规范编写且会自动包含新增的 `app/mw.py`、`app/mw_scenarios.py`、
> `app/routers/mw.py` 与 `src/pages/mw/`；应用已用等价的本机运行时（同一 Python/Node 版本体系）
> 完成上述全部验证。

---

## 8. 关键业务与合规规则（与题目逐条对应）

- **订单快照**：商品规格、整数分实付单价、已交付量、原付款人；无优惠券、无运费争议。
- **30 日售后期限**为虚构商家规则，按服务端/剧本时间与订单 `delivered_at` 计算；
  **交付日期未知时必须补证**（`proof_text`），申请与客服批准两处强制，绝不改用下单日。
- **交寄、包裹到场、逐件验收合格/不符分别记录**（`shipments` + `rma_events` + `rma_items`）；
  客服动作不产生实收效果。
- **退款**：仅对 `refund_eligible=1` 的合格件按 `unit_price_fen` 汇总，退到 `order.payer_user_id`；
  两件各 50 元、退 1 件合格只退 50 元；少件/错物/多塞件独立核查，不按整单退款、不给额外物退款。
- **支付未知**：退款置 `UNKNOWN`，禁止再次发起（`PAY_UNKNOWN_QUERY`），只能按原退款号查询
  本地网关交易；查询成功幂等补记唯一钱账（`money_ledger.idempotency_key` 唯一）。
- **仓检争议**：`review_cases` 记录原经办，复核人等于原经办时后端 403 `REVIEWER_CONFLICT`。
- **真实钱物只能经获准调整**：`adjustments` 有 PROPOSED→APPROVED→EXECUTED 流程；
  库存更正不得把隔离桶退件直接转入可售（执行层 422），再上架必须走 `RESHELF`；
  换货已发后的退款走 `MONEY_ADJUST` 独立退款单（`idempotency_key=ADJUST:{id}`），不双履约；
  所有历史通过事件/台账追加，不覆写。
- **对账** `GET /api/ops/reconcile`：库存桶与台账重算一致、ACTIVE 预留合计=reserved、
  具体件无跨单重复占用、退款金额=合格件原实付、成功退款钱账唯一、换货出库=CONSUMED 预留、
  等待队列与预留/订单状态一致，以及第 2.5 节列出的 7 类多仓不变量。
- **多仓退件（本迭代）**：责任仓直接录到原订单行/获准件；集中点签收整箱不等于各仓实收或验收；
  装包关系以实际动作为准且同一原件同时只在一个生效包内（重复塞入 `ITEM_PACKED_TWICE`）；
  拆包必须记录取出/剩余/短少，计划清单不得当实物全在；额外未申报物独立保管不套单；
  段费用按真实交寄段与件数快照（首程每包 8 元、内转/改运每件 3 元），时间按真实戳计算；
  错寄件保占用、获准改运沿原件身份走 `REROUTE`，不另建 RMA/退款副本；核查范围仅限该段/包实际所含件；
  回执未知不得假设签收或推进验收；一仓验明可独立走主任务退款/换货预留，未明件不得一并完结；
  集中点不增加销售可用数，最终质量与库存入账归责任仓主任务流程。
- 全部操作有角色令牌鉴权（`Authorization: Bearer <token>`），前端按角色显示操作，后端强制角色与职责规则
  （新增 `consolidation` 集中点角色；顾客只能操作本人组织，客服核准、仓管验收、财务付款、集中点拆包分拨各有端点守卫）。

## 9. API 速览（完整文档见 `/docs`）

- 认证：`POST /api/auth/login`、`GET /api/auth/me`、`GET /api/meta/demo-accounts`、`GET /api/meta/protocol`
- 商城/订单：`GET /api/catalog/skus`、`POST /api/shop/orders`、`GET /api/orders`
- 售后：`POST /api/rmas`、`GET /api/rmas`、`GET /api/rmas/{id}`、`POST /api/rmas/{id}/proof|cancel|decision|request-refund|return-handover|cs-decision|cs-proof-request|inspect|ship-replacement|money-adjustment`
- 复核/承运：`POST /api/reviews/{caseId}/decide`、`POST /api/sim/return-shipments/{id}/arrive`、`POST /api/sim/shipments/{id}/deliver`
- 财务/调整：`GET /api/finance/refunds`、`POST /api/finance/refunds/{id}/submit|query`、`GET/POST /api/adjustments`、`POST /api/adjustments/{id}/review|execute`
- 运营：`GET /api/ops/inventory|ledger|waitlist|reconcile`、`POST /api/ops/restock|inventory-adjustments`、`GET /api/workbench`、`POST /api/admin/reset`
- 演练：`GET /api/drill/scenarios|runs|whatif/protocol-b`、`POST /api/drill/run/{key}|run-all`
- **多仓退件**：`GET /api/mw/meta|workbench|orgs`、`POST /api/mw/orgs`、`GET /api/mw/orgs/{id}`、
  `POST /api/mw/orgs/{id}/approve|inner-transfers|sort-dispatch|inspect|refresh|packages`、
  `POST /api/mw/packages/{pid}/pack|seal|handover|unpack`、
  `POST /api/mw/segments/{sid}/arrive|receipt-loss|query`、
  `POST /api/mw/holds/{hid}/reroute|resolve`、`POST /api/mw/investigations`、`POST /api/mw/investigations/{id}/update`
