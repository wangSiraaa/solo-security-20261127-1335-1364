# 离线无障碍报名台 · 双辅助席

两位办事人共用一台离线报名机的报名台，外加一个导办公开交接台。两位办事人各用一套辅助方式：

- **甲（席 A）**：键盘 + 读屏的**标题导航**（逐级跳转、读回本席当前草稿、从错误提示跳回草稿）。
- **乙（席 B）**：**单开关按分组扫描**（分组逐项高亮、单次选择、可临时跳过一组）。

公开窗口可由导办员示范；**个人字段只允许送到当前本人使用的辅助席**。

---

## 直接回答题目中的问题

> **无障碍报名台换人后，读屏光标回到上一层会把哪一位的草稿读出来？**

**读出的是“当前在座那一位自己的草稿”，绝不会把上一人（另一位）的输入当成说明、值或名称。**

原因在于本实现所选的架构（见下）：**每位办事人都有一棵独立、从本人状态派生的辅助导航树**。`station.js` 中的切换（`switchActiveSeat`）只改“谁是当前席”，而任何读屏读数（包括“回到上一层”的 `navigateUp`）都只从**当前席自己的**投影（`buildSeatProjection(state, seatId)`）派生。因此：

- 甲在座时回到上一层 → 读甲的草稿；
- 切到乙、乙在座后回到上一层 → 读乙的草稿；
- 切回甲（`clampLogicalPosition` 恢复甲本人的逻辑位置）→ 再回到上一层 → 读甲自己的草稿。
- **并发**（甲从错误提示跳回草稿、乙同时从公开选择下一级）时也成立：乙的扫描读数/目标不会因为甲的动作而变化，甲的输入也永远不会成为乙的可访问说明或值。

这条不变量有专门的测试：`test/navigate.test.js`（含并发、私区、切换往返）与 `test/integration.test.js`（真实浏览器式 DOM 下的“回到上一层”读数）。

---

## 架构：选“独立导航树 + 公开交接投影”（Route A）

每个席位有**独立**的辅助导航树，从该席位自己的 values / 逻辑光标 / 扫描状态派生；导办交接台只投影**可共享的公开步骤**。

```
core/fields.js     表单定义（含条件补充项、锚点 after、扫描候选值）
core/ordering.js   deriveOrder：条件补充项出现后重新排序（纯函数，不改定义）
core/validate.js   仅基于“某一席位自己”的 values 校验
core/station.js    两席位状态、切换、撤销、暂存/恢复、私区受限焦点代理
core/projection.js 每席位从本人状态派生辅助树（public / private 作用域）
core/a11y.js       纯 ARIA 契约：name/value/description/required/invalid/错误链接
core/scan.js       单开关分组扫描（本轮可跳一组，预算独立，逐轮自动重新纳入）
core/navigate.js   “回到上一层”等层级读数（只读本席树）
ui/controller.js   事件 → 纯 core 的接线，含扫描定时器、草稿存储、受限焦点代理
ui/render.js       把 ARIA 契约贴到真实 DOM（真标签、真 describedby 目标、真错误链接）
ui/main.js         页面引导；暴露只读 __station 供外部验收
```

依赖方向无环：`fields ← ordering ← validate ← station ← projection ← {a11y, scan}`；`navigate` 位于其上。

### 隔离不变量（全部由代码 + 测试强制）

1. **派生即隔离**：`buildSeatProjection(state, seatId)` / `buildA11yProjection` 只读 `state.seats[seatId]`；没有跨席读取路径。别的席位的输入不可能成为本席位的名称/值/说明。
2. **公开操作可并发**：编辑、错误跳转、提交、撤销都按席位独立，甲的动作不会改动乙的扫描目标或值。
3. **个人字段仅当前席送达**：`buildPrivateScope` 仅对 `activeSeat` 且经 `enterPrivate`（受限焦点代理）准入的席位返回内容，否则返回 `null`。非当前席只显示“个人字段不向本席送达”。
4. **草稿归属**：草稿以 `seatId` 命名空间存储；`applyDraft` 校验 `draft.seatId === seatId`，否则 `draft_seat_mismatch`。乙不能恢复甲的草稿。
5. **撤销记录可见**：每席位保留操作/撤销历史，作为可见材料（`buildPublicScope` 的 `history` 节点）。
6. **条件分支回退落到有意义的位置**：补充项消失时，`clampLogicalPosition` 回退到其锚点（如 `authorization → identity`、`materialDetail → event`），否则回退到最近的**可见**前一步。
7. **换人恢复本人逻辑位置**：切换重新 `clamp` 该席位自己的光标；私区光标在下台后降级为公开根。

---

## 实际可操作的功能

- **填报**：公开必填项可逐项填写；事项/身份改变会即时触发补充项的重排与消失。
- **错误提醒 + 错误链接**：提交为空时，每个错误渲染为**独立可聚焦链接**，点击/激活即把本席光标跳回对应草稿字段（`jumpToErrorField`）。
- **撤销**：工具栏“撤销上一步”，逐席位回滚 values + 逻辑光标，并写入历史。
- **暂存/恢复**：`暂存草稿` 写入 `localStorage`（键 `regstation.draft.<seatId>`）；`恢复本人草稿` 仅能恢复本席草稿，并恢复其逻辑位置；条件分支变化后仍落在有意义的位置。
- **甲**：标题导航按钮逐级跳转，“↑ 上一层”读回本席当前草稿；Enter/空格激活。
- **乙**：开始/下一个/选择当前项/跳过当前组（仅本轮）；跳过组在下一轮自动重新纳入；预算独立计数；扫描选择直接写入本席 values（或跳转错误字段）。
- **导办交接台**：开启示范后只投影**公开可共享步骤**；个人字段与个人值永不出现在该台。
- **无障碍语义**：真实 `<label for>`、`aria-label`、`aria-describedby` 指向真实帮助/错误元素、`aria-required`/`aria-invalid`、错误链接 `role=link` + 跳转目标、回执 `role=status`、逐席位 live region。

---

## 外部验收（浏览器无障碍树 或 可替换辅助客户端）

### 在浏览器里
```bash
npm run serve         # python3 -m http.server 8080 --directory src
# 打开 http://localhost:8080/
```
- 用浏览器 DevTools 的 **Accessibility** 面板查看两席位各自的无障碍树；每个控件的名称/值/说明/必填/无效状态、错误链接的跳转目标都可直接核对。
- 可自选控件顺序与停留时间（扫描间隔可在 UI 中手动“下一个”，或用外部辅助客户端只读消费契约）。

### 可替换辅助客户端 / 脚本验收（不依赖浏览器）
页面暴露只读入口（在浏览器中）：
```js
await __station.snapshot('B')   // 乙席位的 ARIA 快照（不含甲席任何字符串）
await __station.handoff()       // 公开交接投影（无个人字段）
```
同一份契约也能在纯 Node 中直接构造（`core/a11y.js` 的 `ariaSnapshot` / `publicHandoffAria`），因此**无需浏览器**即可做语义断言。

### 自动化测试
```bash
npm test
```
覆盖 42 个断言场景：跨席隔离、错误跳转不影响乙、私区送达、草稿归属、条件重排与回退落点、扫描跳过一轮后仍能按预算完成公开正例、并发、以及真实 DOM 渲染下的隔离与“回到上一层”读数。

> 说明：本环境完全离线，无浏览器与 DOM 库。为**实际验证渲染路径**，`test/dom-shim.js` 提供了一个最小 DOM 模型，`test/integration.test.js` 用**真实的 Controller + render.js** 在它上面跑端到端，并检查贴到 DOM 之后的可访问属性。浏览器无障碍树的行为与这份契约一致（render.js 是对 `core/a11y.js` 契约的薄贴附）。

---

## 题目要点对照

| 要求 | 落点 |
|---|---|
| 出现后重新排序的补充项 | `fields.js` 的 `after` + `ordering.js` 的 `deriveOrder`；测试 `model.test.js` |
| 沿说明跳转的错误链接 | `projection.js` 错误链接节点 + `station.jumpToErrorField`；DOM 真链接 `render.js` |
| 暂存后重开的草稿 | `serializeDraft`/`applyDraft` + localStorage 命名空间；`model.test.js`/`integration.test.js` |
| 公开窗口导办示范 | `buildPublicHandoff` + 交接台；仅公开步骤 |
| 个人字段只送当前本人辅助席 | `buildPrivateScope` 仅 active+准入；受限焦点代理 `enterPrivate` |
| 甲标题导航 / 乙单开关分组扫描 | `a11y` headings + `scan.js` 分组令牌 |
| 换人后回到上一层读谁的草稿 | 本架构：当前在座者本人；`navigate.js` + `navigate.test.js` |
| 甲退回到仍有意义的位置 | `clampLogicalPosition` 锚点/可见前一步 |
| 乙临时跳一组仍能按预算完成公开正例 | `scan.js` 逐轮重纳 + 独立预算；`scan.test.js` |
| 甲已填资料完整 | 跨席隔离 + 切换恢复本人光标/values；`isolation.test.js` |
