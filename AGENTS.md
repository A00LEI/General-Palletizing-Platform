# 通用码垛平台工作约定

本仓库是可复用算法与 Viewer 的基线，不是某一客户的生产上位机。

项目根目录为 `D:\AIAgent\codex\PalletizingPlatform`，后续以此目录作为独立项目工作区管理。本文件默认适用于整个仓库；子目录若有专门的 AGENTS.md，可补充其局部约定。

- 先读 README、docs/baseline/technical-baseline.md、docs/rules/catalog.md 和最近验收记录，再修改代码。
- 默认分支名使用 codex/ 前缀。新增项目在独立分支或独立适配仓库开发；不得向通用包引入生产上位机、PLC、物流调度或设备报文。
- 来源项目只有读取权限，不修改其文件、Git、运行数据或进程。所有本任务产物必须在本仓库下。
- 不依据聊天记忆恢复实现。核对当前 Git、未提交文件、配置及哈希；未提交内容也属于实际基线。
- 算法不得依赖 Viewer、Qt、Matplotlib。Viewer 只使用公共模型、契约与服务客户端。
- 质量公式 complete-quality-v1.3 和策略 completed_candidate_lifecycle_v7 是提取基线。改权重、比较顺序、硬约束或碰撞语义须单独说明原因和正反例，不以修复某个订单为由调参。
- 施工高度为“新箱上表面不低于同垛已放箱的最高下表面”。保持 SKU 连续、配置支撑阈值、侧向挤压、连续扫掠和进入段校验；不强求 100% 支撑，不强制填满低位。
- 完整候选统一归一化、比较与提交。修复只处理受影响范围；禁止订单名、SKU 名、箱号和见证坐标特例。
- fixture 与见证只可用于测试，生产算法不得读取它们。匿名化必须保持排序和几何信息；变化时记录原始与匿名哈希。
- 回归包括正常、问题和坏顶端/支撑不足反例。完整订单时间及节点限制均为 null；耗时保留集合与个案比较，历史例外不得重设基线掩盖。
- 不自动启动或重启现场服务。测试服务使用回环空闲端口和 runtime 下独立目录，只清理本次创建且身份核实的进程。
- 不覆盖历史结果。不自动制作部署包。运行数据、临时数据、私有来源映射统一放 runtime（Git 忽略），不提交真实客户资料。
- 接口/规则变更同步更新技术基线、规则目录、接口说明、决策和验收证据。未验证内容明确写为待验证，不能写成通过。

## 通用开发约定（继承原工作区 AGENT.md）

以下内容合并自原工作区的 AGENT.md，统一在本文件中维护。

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

### 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

### 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

### 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

### 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.
