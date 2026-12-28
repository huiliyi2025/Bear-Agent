# 两个可复现的上下文实验

## 1. 重复输出折叠与归档找回

过去 ContextBuilder 按用户轮次从新到旧装入历史，超预算时裁剪最新轮的大输出。L1 已能归档旧工具输出，但后续摘要可能隐藏归档 ID。

现在同一用户轮次中，完全相同、至少 800 字符、非错误的单段工具输出只保留最新一份全文。较早的结果保留调用 ID 和指向最新调用的标记。若折叠后整组仍放不下，回退原来的预算策略，避免生成指向裁剪内容的标记。只修改提供给模型的视图，不重写会话。不同版本、不同用户轮次不合并。

另一路恢复适用于 L1 实际归档的历史。调用 read_artifact(artifact_id="index") 列出当前会话最近 50 条工具输出归档，再以具体 ID、offset、limit 读取历史片段。索引不代表文件当前版本。未归档的截断内容不会凭空恢复。

运行 python -m pytest -qs tests/unit/test_context.py tests/unit/test_reversible_view.py tests/unit/test_artifact_tool.py 。四次相同 4000 字符读取的历史估算从 4054 降至 1090 token。该合成实验不代表生产平均节省或缓存加速。

## 2. 层次任务视图与依赖结果交接

过去每个任务看到完整 Todo，直接依赖只展示键名。现在规划器可生成 api.auth.test 等点分路径。在执行提示和每轮计划区展示当前路径、已有祖先、同级与直接依赖，其他分支显示计数。完成的直接依赖以数据形式交接结果摘要，每条最多 320 字符，总计最多 1200 字符。平面键保留原列表。路径不产生依赖关系，不改变 DAG 调度、审批或验收。

运行 python -m pytest -q tests/unit/test_tasks_service.py -k scoped_plan_handoff 。db.schema 完成后进入 api.auth.test，后者能看到 schema ready，ui.home 折叠为 ui (1)，完整 Todo 仍有三项。

设计借鉴 ReFold、Context Bookmarking 和 Spine。这里只实现确定性去重、可发现的归档索引与计划上下文投影，没有隔离完整的子任务消息流，也没有训练压缩策略。
