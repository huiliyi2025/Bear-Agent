# 任务验收与质量评测

## 导入一份可复现的计划

在仓库根目录运行以下命令。导入时只解析 JSON、校验依赖和保存计划，无需模型密钥。通过 `--cwd` 指定已有工作目录，后续执行需使用同一目录。

```powershell
uv run bear tasks plan --file examples/acceptance-plan.json --json
```

返回结果包含 `session_id`。配置好模型后，替换下方的会话 ID 执行。执行会调用模型，示例任务会写入 `bear-demo.json`，请使用空白工作目录。

```powershell
uv run bear tasks run <session-id>
uv run bear tasks show <session-id>
uv run bear tasks task <task-id>
```

也可使用 `tasks plan "目标"` 由模型拟定检查，或通过 `tasks revise <session-id> --file PLAN.json --reason "更新验收条件"` 修订计划。重要的验收条件建议手工写入计划。修改检查规则会让已完成的对应任务重新等待执行。

## 如何判定完成

任务调用 `task_complete` 提交摘要和证据后，程序先执行该任务的全部 `checks`，最多 12 条。全部通过后再按 `verification` 进行模型判断或证据检查。关闭模型判断不会跳过已声明的检查。没有 `checks` 的旧计划保持原行为，单独使用 `evidence` 只检查摘要和证据是否非空。

| kind | 字段 | 通过条件 |
|---|---|---|
| `file_exists` | path | 工作区内存在普通文件 |
| `file_written` | path | 文件仍存在，且本次尝试中有成功的 write_file 或 edit_file 记录 |
| `file_contains` | path、value | 包含指定非空字符串 |
| `file_equals` | path、value | 文件文本与预期完全相等，读取时将 CRLF 归一为 LF |
| `json_valid` | path | 可解析为 JSON，拒绝非有限数值 |
| `json_equals` | path、value | 与 value 中的 JSON 文本匹配，忽略对象键顺序和排版，保留数组顺序 |
| `command_success` | command | 本次尝试中最后一次命令文本完全匹配的 bash 工具调用成功且退出码为 0 |

文件名使用工作区相对路径。内容检查限 2 MiB 以内的 UTF-8 文件。禁止读取敏感文件、工作区外文件或 Git 内部文件。命令检查只查询已记录的结果，不会发起命令，也不会替代原有的审批和沙箱要求。仅有退出码不能证明具体测试覆盖了需要的行为。

每次尝试保存每条检查的通过状态和失败原因。允许重试时，模型会收到上一轮脱敏后的失败原因，先检查现状再修正。实际次数受任务 `max_attempts`、全局尝试上限和运行预算约束。涉及非幂等工具，或验证因路径权限等原因不可用时，任务会阻塞，需人工检查。

## 运行评测

```powershell
uv run bear eval
uv run bear eval --case fix_json --json
uv run bear eval --allow-network --case sort -o sort.json
uv run bear eval --allow-network -o model-results.json
```

前两条是离线演练，预设回复会读写真实临时文件，`fix_json` 故意在首次尝试写入错误 JSON。脚本中的 Token 用量和成功率仅供验证流程。

后两条显式启用已配置的主模型，可能产生费用。每题独立使用临时工作区和数据库，禁用 Shell、MCP、插件、Hooks 和模型降级。每题最多 2 次尝试，每次最多 8 轮。运行结束后清理临时目录，指定 `-o` 时保留报告。

10 道题包括词频统计、数字排序、有序去重、CSV 转换、数据筛选、对象合并、JSON 修复、分类汇总、函数重命名和减法错误修复。对应名称为 `count`、`sort`、`unique`、`csv`、`filter`、`merge`、`fix_json`、`totals`、`rename`、`patch`。

运行时只公开任务说明和基础文件检查。结束后，独立评分器核对参考答案、原始输入和额外文件。参考答案不会写入提示词。两道代码题按预期文本比对，不执行生成的代码。隐藏评分失败不会把答案反馈给模型。

报告中 `success_rate` 为最终通过数除以总题数，`first_pass_rate` 为一次通过数除以总题数，`repair_rate` 为多次尝试后通过的题数除以发生重试的题数。没有重试时返回 null。工具次数包含任务工具，耗时仅统计计划执行。若某题无 Token 用量，则总量显示为 null。样本范围仅覆盖短文件任务，不能据此推算完整软件项目的成功率。
