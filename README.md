# AWS Context 演示：理解业务数据的 Agent 答得更准

能写 SQL 的 Agent 不一定能答对经营问题。它看得到表和列，却不知道「销售额」怎么算、哪家门店是测试门店、财年从几月开始。结果是 SQL 能跑通，数字却是错的。

本项目用一家虚构连锁咖啡品牌「云栖咖啡」的数据，演示 [AWS Context](https://aws.amazon.com/data/context/) 如何解决这个问题。

- **两个 Agent**：基于 [Strands Agents](https://strandsagents.com)（Python），使用同一个模型、同一份数据，都能执行 SQL。
- **唯一区别**：一个 Agent 能访问 AWS Context，会先查业务口径、数据字典、已验证查询和业务文档，再写 SQL；另一个只知道表名。
- **业务规则从哪来**：Agent 的 system prompt 中不写任何业务规则，所有规则都在运行时从 AWS Context 获取。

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

下图是 Web UI 中的实际对比：上方是标准答案，左侧使用 AWS Context 的 Agent 答对了；右侧没有业务上下文的 Agent 按自然年统计、没有扣除配送费，也没有区分直营和加盟，答案偏高。

![有 / 无 AWS Context 的回答对比](docs/compare.png)

## 架构

![架构图](docs/architecture.png)

- **Agent 运行在 Amazon Bedrock AgentCore Runtime 上**：
  1. Strands Agent 通过 SigV4 签名的 MCP 调用 AWS Context，先检索业务口径和相关知识。
  2. Agent 再用 `ExecuteSql` 实时查询 S3 中的数据，数据不搬移。
  3. 运行时角色只能调用 Bedrock 模型，以及对本 Agent Context 执行只读操作。
- **AWS Context 的上下文来源**：都通过 Connection 接入 Agent Context。
  - Glue Data Catalog：表结构元数据。
  - Amazon Bedrock 托管知识库：业务文档。
- **Web UI**：
  - 静态页面存放在 S3，经 CloudFront（Origin Access Control）提供 HTTPS 访问。
  - 用户用 Amazon Cognito 登录后，浏览器带着 JWT 直接调用 AgentCore Runtime，由 Runtime 的 JWT 授权器校验，回答通过 SSE 流式返回。
  - 两个 Agent 使用不同的 Runtime 会话，各自保存对话历史。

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
4. **已验证查询**（verified queries，也称参考 SQL）：位于 `seed/verified_queries.py`，是数据团队确认过的「业务问题 + 正确 SQL」配对，告诉 Agent 业务规则落到 SQL 里该怎么写。
5. **检索指令**（retrieval instructions）：约束回答方式的通用规则。

## 准确率评测

`scripts/eval.py` 用 14 道带标准答案的问题，分别评测使用和不使用 AWS Context 的 Agent。

- **标准答案**：在本地用 DuckDB 直接读取原始数据计算，不经过 AWS Context。
- **题目分组**：
  - **常见问题**（C1–C7）：数据团队已提供参考 SQL，即导入了对应的已验证查询。
  - **进阶问题**（U1–U7）：没有参考 SQL，Agent 需按业务口径自己写，例如客单价、外卖销售额、杯量、会员消费占比、退款率。
- **判分**：正确答案必须包含的数字和要点都出现在回答的结论中，才算通过。

## 快速开始

**前提条件**：

- Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。
- AWS 凭证，权限见下文「部署所需权限」。
- Amazon Bedrock 上 Anthropic Claude 模型的访问权限。
- 支持 AWS Context 的 Region：`us-east-1`、`us-west-2`（默认）或 `eu-west-1`，用 `AWS_REGION` 指定。
- 该 Region 的 AWS Glue 已开启目录自动发现（catalog discovery），Glue 才会把表元数据推送给 AWS Context。在 AWS Context 控制台创建 Connection 时可以开启。

**部署所需权限**：[`deploy/iam-policy.json`](deploy/iam-policy.json) 是运行本项目全部脚本所需的 IAM 策略，可直接附加给部署用的角色或用户。

- **覆盖范围**：`setup_context.py`、`deploy/deploy.py`、`teardown.py`，以及在本地运行 `agent.py` 和评测。也包括 CloudFormation 代为创建 AgentCore Runtime、Cognito、S3 静态站点、CloudFront 和运行时角色所需的权限。
- **权限范围**：S3、Glue、IAM 和 CloudFormation 的权限按本项目的默认资源名限定，分别是 `yunqi-ctx-demo-*` 桶、`yunqi_coffee_dw` 库、`YunqiCtxDemo-*` 与 `yunqi-ctx-demo-app-*` 角色、`yunqi-ctx-demo-app` 栈。修改资源名前缀后需要同步修改策略。
- **`iam:PassRole`**：只允许把上述角色传给 Glue、Bedrock、AWS Context 和 AgentCore。
- **只在本地运行 Agent 时**：可以删除策略中以 `AppStack` 开头的语句和 `RuntimeLogGroups`。

```bash
uv sync
uv run python setup_context.py                     # 生成数据，创建并导入 Agent Context

uv run python agent.py --demo                      # 使用 AWS Context 回答 7 个常见问题
uv run python agent.py --demo --no-context         # 对照组：只能用 ExecuteSql，没有业务上下文
uv run python agent.py                             # 交互对话

uv run --group dev python scripts/eval.py          # 两个 Agent 的准确率评测
uv run python deploy/deploy.py                     # 可选：部署到 AgentCore Runtime，并发布对比两个 Agent 的 Web UI（默认密码 abc123）
```

## 清理

```bash
uv run python teardown.py
```

该命令删除本项目创建的全部 AWS 资源。
