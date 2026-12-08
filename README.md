# 台翼 · 社区话筒导播推子手势监督

石埠社区广播冬场有两位导播、三位台务和一位验收员。台务以前用 `石埠节目队列.csv` 管插口和顺序，凭手势临时设置推子，再记一张换声源回执。相同时段双占会打乱节目，视觉手势不能稳定表达时延，未证实实际消音的接线会被误签。台翼的台账记录实物插口、预约、手势拟合和现场有序联测。样本和节目为合成演示。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl -fsS http://localhost:18628/health
```

网关 18628、API 19628、数据库 18128。OpenAPI 在 `/openapi.json`。Compose 起五个服务 Nginx、FastAPI、Python worker、PostgreSQL、Redis。业务代码位于 `backend/domain/`，约束位于 `backend/migrations/`。本地安装后端 requirements，配置 `DATABASE_URL`、`REDIS_URL`、`PROJECT_ID` 及 `JWT_SECRET`，分别运行 `uvicorn main:app` 和 `python -m core.queue_worker`。MIT License。

通过 `/auth/login` 取 JWT Bearer。主管 `admin / admin-wangxu-demo` 登台和签测试，导播 `operator / operator-wangxu-demo` 安排声源、录联测，观察员 `viewer / viewer-wangxu-demo` 查回执。seed 装两个独立配额的实物插口和 48 条专家手势。

## 彩排剧本

1. 08:00 读取 `QUAY-LIVE` 的 `CH-01`，确认 +6 dB / 350 ms 上限。
2. 08:15 分配第一位表演者到 10:00–10:10，再分配换麦后节目到 10:10–10:20。
3. 08:20 拒绝 10:09 的同通道插入安排。
4. 08:35 用合成推子手势计算入场节目的建议增益和延迟，检查另一枚插口的配额区别。
5. 09:00 录出场声源的实际消音；接新声源期间仍然保持静音。
6. 09:10 恢复后量读实际增益与延迟，越插口限值或与适中建议差距过大则退回。
7. 09:20 主管核对三片段及独立记录人并签交割。

回归输入为推子行程、手势毫秒、停顿次数和接近方向系数，标准化后用多输出 Ridge 拟合两个目标。结果留摘要、两个 RMSE 和两组系数。占用采用半开时段。实测阶段 `mute`、`patch`、`restore` 见 `steps.py` 与联测迁移，前两步要求实测低于等于 -50 dB，复声须同时满足插口限值及拟合偏差限值。

## 冬场插口换修与回查

换修的是**实物插口**，调音通道名（`mixer_inputs.code`，如 `CH-01`）保持不变；`mixer_inputs.socket_ref` 只表示通道当前在位的插口。迁移 `050_socket_replacement.sql` 新增：

- `physical_sockets`：实物插口台账（独立配额、`active/replaced/retired` 状态与 `replaced_by` 替换链），既有 `socket_ref` 与两个演示插口自动入账。
- `socket_replacements`：换修单，`order_code` 为主键幂等键，快照旧/新插口及各自配额、操作人、`applied_at`。
- `handover_observations` 增加 `socket_ref`（读数实测时归属的插口）与 `recorded_at`（到达时间）；历史读数回填到换修前绑定的旧插口。
- `socket_replacement_reviews`：导播在**原交接记录**上作出的分类结论，`(更换单, 交接)` 唯一。

规则与边界：

1. 换修只翻转通道的插口绑定与配额，**不改写**任何 `handovers`、`handover_observations` 或已签 `ready_handovers` 回执；回执快照逐步骤冻结插口与读数，随时可按当时插口回查。
2. 同一 `order_code` 重试返回原单（HTTP 200 + `replayed:true`），不重复建换修单、不新建交接、不新增节目时段；跨路径别名识别同一单。
3. 影响报告对该通道的每条原交接给出分类：`preserved_receipt`（旧插口已签回执封存）、`continue_original_advice`（原手势建议仍在新插口配额内，可按原建议继续）、`await_new_socket_retest`（原建议越新插口限值，或导播判定需补测）、`new_socket_verified`（已有新插口 restore 联测）。
4. 晚到的旧插口联测记录照常留痕并标注 `late_old_socket_records` 与警示，但只计入 `old_socket_evidence`，**不能冒充新插口证据**；换修单下的补测入口强制 `socket_ref = 新插口`，旧插口归属的补测提交直接 409。
5. 回查报告逐项给出受影响节目（双方表演者与半开时段）、实际使用插口、`gesture_fits` 原建议（增益/延迟/训练摘要/指标）、全部联测读数、回执与 `remaining_basis` 余下依据缺口。

主要接口（所有读接口登录即可，换修/复核/补测需 `operator` 或 `admin`，插口台账登记与签回执仍仅 `admin`）：

```text
POST /broadcasts/{code}/sockets                       登记实物插口（admin）
GET  /broadcasts/{code}/sockets                       插口台账与当前绑定通道
POST /broadcasts/{code}/channels/{channel}/socket-replacements
      换修单登记并应用（order_code 幂等；可内联新插口配额自动入账）
      别名：/jack-replacements、/socket-swaps（广播级路径同样有 jack 别名）
GET  /broadcasts/{code}/socket-replacements?channel=CH-01   换修单列表
GET  /socket-replacements/{order_code}                换修单详情
GET  /socket-replacements/{order_code}/impact         原交接分类与完整回查
GET  /socket-replacements/{order_code}/trace          同上的 trace 清单
POST /socket-replacements/{order_code}/reviews        导播分类结论（upsert）
POST /socket-replacements/{order_code}/retests        新插口补测联测（走 mute/patch/restore 顺序与全部闸门）
GET  /handovers/{code}/trace                          单个交接的插口/建议/依据回查
```

`/socket-replacements`、`/jack-replacements`、`/socket-swaps` 三套前缀提供相同的 `{order_code}`、`/impact`、`/trace`、`/reviews`、`/retests` 路由。既有 `POST /handovers/{code}/observations` 的请求体新增可选 `socket_ref`（或 `jack_ref`），缺省取录制时通道当前绑定插口；不传时与旧行为完全一致。

典型脚本：建节目与手势建议 → 旧插口联测并签回执 → 提交换修单（重试验证幂等）→ 查 `/impact` 分清可继续与待补测 → 晚到旧插口记录被标记、不能计入新证据 → 对待补测交接走 `/retests` 录新插口三步 → 主管签新回执 → 旧回执前后比对不变。

## 目录结构

```text
├── backend/                 FastAPI 应用、业务处理和后台任务
│   ├── main.py              应用入口，注册 API 路由并在启动时执行数据库迁移
│   ├── Dockerfile           构建 API 和 worker 共用的 Python 镜像
│   ├── requirements.txt     Python 依赖清单
│   ├── core/                运行配置、权限、数据库、审计与任务队列
│   │   ├── config.py        读取数据库、Redis 和应用运行配置
│   │   ├── auth_routes.py   登录和身份查询接口
│   │   ├── jobs.py          后台任务入队与状态查询
│   │   └── queue_worker.py  从 PostgreSQL 取任务，执行后记录结果并更新 Redis 心跳
│   ├── domain/              导播通道、节目预约、手势拟合和切换联测
│   │   ├── routes.py        业务 API 的路由入口
│   │   ├── allocations.py   登记节目预约并校验通道占用
│   │   ├── ridge_model.py   用岭回归学习手势对应的推子设置
│   │   ├── gesture_fits.py  按节目输入执行手势拟合并记录建议
│   │   ├── steps.py         有序联测步骤与插口归属、复声闸门
│   │   ├── signoff.py       核验现场切换步骤并签认交接
│   │   ├── sockets.py        实物插口台账、换修单幂等应用与影响回查
│   │   ├── socket_routes.py 插口换修、分类复核与新插口补测路由
│   │   ├── tasks.py         为 worker 注册本项目的异步任务
│   │   └── seed.py          准备业务演示数据
│   ├── migrations/          按编号执行的 PostgreSQL 迁移，覆盖调音通道、手势样本、切换步骤、会签和插口换修
│   │   ├── 001_core.sql     创建账号、审计事件和任务队列表
│   │   └── 050_socket_replacement.sql 实物插口、换修单、观测插口归属与复核结论
│   └── scripts/             演示环境初始化命令
│       └── seed_demo.py     初始化演示账号并导入业务样例
├── gateway/                 Nginx 网关配置
│   └── default.conf         转发 HTTP 请求到 API，并限制登录频率
├── .env.example             本地启动所需的环境变量示例
└── docker-compose.yml       编排网关、API、worker、PostgreSQL 与 Redis
```
