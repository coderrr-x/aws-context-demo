# AWS Context 演示：理解业务数据的 Agent 答得更准

能写 SQL 的 Agent 不一定能答对经营问题。它看得到表和列，却不知道「销售额」怎么算、哪家门店是测试门店、财年从几月开始。结果是 SQL 能跑通，数字却是错的。

本项目用一家虚构连锁咖啡品牌「云栖咖啡」的数据来演示 [AWS Context](https://aws.amazon.com/data/context/) 如何解决这个问题。

- **两个 Agent**：基于 [Strands Agents](https://strandsagents.com)（Python），使用同一个模型、同一份数据，都能执行 SQL。
- **唯一区别**：一个 Agent 能访问 AWS Context，先查业务口径、数据字典、已验证查询和业务文档，再写 SQL；另一个只知道表名。
- **业务规则从哪来**：Agent 的 system prompt 中不写任何业务规则，所有规则都在运行时从 AWS Context 获取。

![对比模式](docs/ui-compare.png)

## 为什么没有业务上下文会答错

示例数据中有意埋入了这类细节：

| 不了解业务时的常见错误 | AWS Context 提供的业务知识 |
| --- | --- |
| 直接汇总 `paid_amount` 当作销售额 | 销售额指净销售额：有效订单实付 − 配送费 − 退款 |
| 把金额当作元 | 金额单位是分 |
| 把已取消订单算进销售额（它们的 `paid_amount` 仍有数值） | `order_status` 是数字码，2 表示已取消 |
| 计入测试门店 S999（含单笔 99,999 元的测试订单） | S999 是 IT 测试门店，所有分析都要排除 |
| 会员指标里混入员工账号 | 会员类指标须排除员工账号（约占会员的 2%） |
| 按自然年算「本财年」，加盟门店全额计入营收 | 财年从 4 月 1 日开始；公司营收 = 直营 + 加盟 × 8% |
| 能算出华南同店增长偏低，但说不出原因 | 门店事件记录：闭店与新店、华南 POS 故障、深圳台风、单店人员更替、App 改版 |
| 不知道「红灯门店」是什么、该怎么处理 | 报损率 > 12% 为红灯；按 SOP 次月 5 日前提交整改计划 |

以「本财年到目前为止，公司营收是多少？」为例：

- **标准答案**：1,147.13 万元。
- **没有上下文时**：常见答法是按自然年统计，并把加盟门店全额计入，结果明显偏高。

## 架构

![架构图](docs/architecture.png)

可编辑源文件为 `docs/architecture.drawio`，由 `docs/make_architecture.py` 生成。

- **问答链路**：
  1. 用户经 CloudFront 访问私有子网中的 EC2（Web UI + Strands Agent）。
  2. Agent 用 Amazon Bedrock 推理。
  3. Agent 通过 SigV4 签名的 MCP 调用 AWS Context：先检索业务口径，再用 `ExecuteSql` 实时读取 S3 中的数据（数据不搬移）。
- **上下文来源**：Glue Data Catalog（表结构元数据）和 Amazon Bedrock 托管知识库（业务文档），两者都通过 Connection 接入 Agent Context。
- **Agent 可用工具**：5 个只读工具，即 `AgenticRetrieve`、`SearchAgentContext`、`TraverseAgentContext`、`ExecuteSql` 和 `GetAgentContext`。

## 业务数据与业务知识

`seed/generate.py` 用固定随机种子生成 2025-01-01 至 2026-11-30 的数据：

| 表 | 内容 |
| --- | --- |
| dim_region / dim_store | 4 个大区，32 家门店（直营与加盟；旗舰店、标准店、快取店、得来速），以及测试门店 S999 |
| dim_product / dim_campaign | 饮品、季节限定、烘焙、周边；会员日、季节新品、开业买一送一等营销活动 |
| dim_member | 会员及会员等级，约 2% 为员工账号 |
| fct_order / fct_order_item | 订单头与订单行：5 个渠道，数字状态码，金额单位为分 |
| fct_refund | 退款：原因、审批层级 |
| fct_bakery_inventory_daily | 烘焙品每日到货、售出、报损 |
| fct_store_monthly_target / fct_nps_survey | 门店月度目标、NPS 问卷 |

业务知识分 5 层导入 AWS Context：

1. **Glue 元数据**：表和列的简短描述，由 Glue 推送。
2. **业务文档**：位于 `seed/docs/`，另有一份由数据渲染生成的季度经营回顾。内容包括公司概况、《经营指标口径手册》、会员规则、退款政策、营销活动、门店事件记录、烘焙 SOP 和数据平台 FAQ。
3. **数据字典**：由 `seed/schema.py` 生成，说明单位、码值、关联键和业务规则。
4. **已验证查询**：位于 `seed/verified_queries.py`，是问题与 SQL 的配对。导入前会逐条用 `ExecuteSql` 校验。
5. **检索指令**（retrieval instructions）：约束回答方式的通用规则。

## 快速开始

**前提条件**：

- Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。
- AWS 凭证，需要 S3、Glue、IAM、Amazon Bedrock、AWS Context、CloudFormation、EC2、CloudFront 和 SSM 的权限。
- Amazon Bedrock 上 Anthropic Claude 模型的访问权限。
- 支持 AWS Context 的 Region：`us-east-1`、`us-west-2` 或 `eu-west-1`。

### 1. 初始化 AWS Context

```bash
uv sync
uv run python setup_context.py
```

脚本依次完成以下步骤，并把创建的资源记录在 `.state.json` 中。脚本可重复执行，中断后会从上次的位置继续。

1. 生成示例数据，上传到 S3 并注册 Glue 表。
2. 创建 IAM 角色、Bedrock 托管知识库、Connection 和 Agent Context。
3. 导入业务文档，并等待 Glue 元数据进入上下文图谱。
4. 用 `ExecuteSql` 校验已验证查询，然后导入已验证查询和数据字典。
5. 写入检索指令。

### 2. 在命令行对比

```bash
uv run python agent.py                         # 交互对话
uv run python agent.py -q "上个月有多少活跃会员？"   # 单个问题
uv run python agent.py --demo                  # 运行 7 个常见问题
uv run python agent.py --demo --no-context     # 对照组：只能用 ExecuteSql，没有业务上下文
```

### 3. 部署 Web UI

```bash
uv run python deploy/deploy.py                  # 创建或更新；修改代码后再次运行即可更新
uv run python deploy/deploy.py --password <新密码>
```

访问地址由脚本输出，默认登录密码为 `abc123`。

### 配置项

通过环境变量或 `.env` 文件设置：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AWS_REGION` | `us-west-2` | 部署 Region |
| `AWS_PROFILE` | — | AWS 凭证 profile |
| `BEDROCK_MODEL_ID` | `us.anthropic.claude-sonnet-5-5` | Strands Agent 使用的模型 |
| `DEMO_PREFIX` | `yunqi-ctx-demo` | 资源名前缀 |
| `DEMO_TODAY` | `2026-12-01` | Agent 看到的「今天」，固定为数据截止日的次日，使「上个月」「本财年」等相对时间的标准答案保持不变 |

如果 Bedrock 返回 `Access to Anthropic models is not allowed from unsupported countries`，说明客户端出口 IP 不在 Anthropic 支持的地区。

## Web UI

- **对比模式**（右上角开关，默认打开）：同一个问题同时交给两个 Agent 并行回答，左侧能访问 AWS Context，右侧只知道表名。关闭开关后只运行使用 AWS Context 的 Agent。
- **预置问题与标准答案**：
  - 左侧始终显示 14 个预置问题，分为「常见问题」（C1–C7，已导入对应的已验证查询）和「进阶问题」（U1–U7，没有已验证查询）。
  - 点击后先显示标准答案和口径要点，再显示两个 Agent 的回答。
- **过程可见**：每列显示用时和工具调用次数，工具调用过程可以展开查看。
- **可复核**：
  - 每个回答下方默认展开 Agent 实际执行的全部 SQL，表名显示为 `库.表`。
  - 复制后可直接在 Amazon Athena 中运行。
- **架构图**：
  - 顶部「🗺 架构图」按钮在页面内打开架构图，可点击放大，也可在新标签页查看原图。
  - 部署时 `deploy.py` 会把 `docs/architecture.png` 打包为 `web/static/architecture.png`。

部署形态（`deploy/web.yaml`）：

- **网络**：独立 VPC。EC2 实例（t4g.medium，Amazon Linux 2023）位于私有子网，没有公网 IP，经 NAT 网关出网，通过 SSM 运维。
- **对外访问**：CloudFront 通过 VPC Origin 提供 HTTPS 访问。实例安全组只允许 CloudFront-VPCOrigins-Service-SG 访问 8080 端口。
- **回源校验**：CloudFront 回源时附带密钥请求头 `X-Origin-Verify`，应用拒绝不带该请求头的请求。
- **登录**：密码在服务端校验。登录成功后签发 HttpOnly、Secure、SameSite=Strict 的签名 Cookie，有效期 12 小时。
- **应用**：`web/app.py`（FastAPI）与命令行共用 `agent.py` 中的 Agent，通过 SSE 流式返回回答和工具调用过程。
- **实例角色权限**：
  - 只能调用 Bedrock 模型、执行限定于本 Agent Context 的 AWS Context 只读操作、读取应用包和使用 SSM。
  - 没有 Glue 或 S3 数据权限，数据由 Connection 的数据访问角色读取。

> 固定密码仅用于演示。生产环境应改用 Amazon Cognito 或 IAM Identity Center 认证，并在 CloudFront 前启用 AWS WAF。

## 评测：用标准答案量化准确率

`scripts/eval.py` 用同一组带标准答案的问题，分别评测使用和不使用 AWS Context 的 Agent：

```bash
uv run --group dev python scripts/eval.py                   # 两种模式各跑 1 次
uv run --group dev python scripts/eval.py --runs 3          # 每题重复 3 次，衡量稳定性
uv run --group dev python scripts/eval.py --mode context --only U1,U3
uv run --group dev python scripts/eval.py --regrade data/eval/<时间戳>.json   # 按当前规则重新评分，不调用模型
```

- **标准答案**：
  - 在本地用 DuckDB 直接读取生成的 Parquet 文件计算，不经过 AWS Context。
  - 计算用的 SQL 与导入 AWS Context 的已验证查询分开编写。
- **题目分组**：
  - `covered`（C1–C7）：与已验证查询相近。
  - `uncovered`（U1–U7）：没有对应的已验证查询，需要 Agent 自行运用口径，例如客单价、外卖销售额、杯量、会员消费占比、退款率。
- **判分规则**：
  - 每道题列出正确答案必须包含的事实（数字和关键词），全部出现才算通过。
  - 数字容差按回答中显示的精度计算，例如「68.19 万元」能匹配 681,934.60 元。
  - 只检查回答的结论部分，也就是第一个「口径 / 方法 / 来源 / 注意事项」类小节之前的内容。因此「如果按另一种口径则为 X」这类备选数字不计分。
- **输出**：每题的通过情况、缺失的事实、用时、工具调用次数和执行的 SQL，保存在 `data/eval/<时间戳>.json` 和 `.md`。
- **与 UI 共用标准答案**：
  - Web UI 的预置问题和标准答案来自 `web/static/questions.json`，由同一份题目定义导出。
  - 修改题目或数据后需要重新导出：

    ```bash
    uv run --group dev python scripts/eval.py --export-questions web/static/questions.json
    ```

评测失败不一定是 Agent 的问题，也可能是口径文档写得不清楚。修正文档或数据字典并重新导入后，再跑一次评测即可对比。

## 实现要点

- **Glue 元数据推送**：
  - Glue 在表发生变更时向 AWS Context 推送元数据。
  - Agent Context 创建之前就已存在的表，需要重新保存一次才会进入图谱。
  - `setup_context.py` 会自动完成这一步，并轮询确认所有表都已入图。
- **ExecuteSql 写法**：
  - 表名写成带双引号的完整 Glue 表 ARN，列名也加双引号。
  - 按月分组用 `SUBSTRING(CAST(col AS VARCHAR), 1, 7)`，不要用 `TO_CHAR` 格式模板。
- **工具列表分页**：MCP `tools/list` 分页返回，客户端需要翻完所有页才能拿到全部工具。
- **超时设置**：AgenticRetrieve 可能运行接近 100 秒，因此 MCP 客户端超时设为 360 秒。
- **导入顺序**：知识库文档要在 Connection 映射到 Agent Context 之后导入，才会推送到 AWS Context。

## 费用与清理

**费用组成**：

- **AWS Context**：按 agent unit 计费；从 Glue、S3 等结构化来源建图和存储图谱不收费。
- **Amazon Bedrock**：模型调用和托管知识库。
- **Web UI**：EC2、NAT 网关和 CloudFront。

用完后删除所有资源：

```bash
uv run python teardown.py
```

脚本按 `.state.json` 依次删除：

1. Web UI 栈（EC2、VPC、NAT 网关、CloudFront）
2. Agent Context、Connection、知识库
3. IAM 角色
4. Glue 库表和 S3 桶

所有资源都带有 `project=yunqi-ctx-demo` 标签，IAM 角色名以 `YunqiCtxDemo-` 开头。

## 目录结构

```
agent.py                  Strands Agent（MCP + SigV4）：交互、单问、示例、对照组四种模式
config.py                 Region、模型、资源命名
setup_context.py          初始化 AWS Context
teardown.py               删除全部资源
web/app.py                Web UI 后端（FastAPI + SSE）
web/static/               Web UI 前端
deploy/web.yaml           Web UI 的 CloudFormation 模板
deploy/deploy.py          Web UI 部署脚本
seed/schema.py            表定义（Glue 注释与数据字典的来源）
seed/generate.py          示例数据生成器
seed/render.py            渲染业务文档、数据字典和检索指令
seed/verified_queries.py  已验证查询
seed/docs/                业务文档
docs/                     架构图与截图
scripts/eval.py           有 / 无 AWS Context 对比评测
scripts/check_data.py     本地数据校验（uv run --group dev python scripts/check_data.py）
```
