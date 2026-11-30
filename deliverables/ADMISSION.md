# 参评资格与入场单：只保留本活动公开资格的独立验件

## 一句话回答

**可以，但只能保留“本届公开征集”所必需、且最小化的那一份资格。** 交给评稿组（评委端）
的证据里，不允许出现其他征集活动的参加情况，也不允许出现能把两个年度的报名人认定
为同一人的稳定标识。这份限制由独立的 `verify_admission.py` 在只读公开 ZIP 的前提下
机器校验，而不是靠主办方自律。

## 这个子系统解决什么

年度读本评稿接受“曾在坊间档案站存证、在本次截止前可查”的手稿。资料员（记录岗）从
**真实存证链**核对作品对应的报名人、版本与活动规则，产生一个**对本届评稿有限**的凭件：

```
真实证据包(ZIP)  --记录岗按独立验证器核验-->  有限参评资格 (single-event qualification)
   --报到处-->  可下载的独立入场单 (admission slip)
   --评稿端-->  决策/票号 (decision)
```

关键点：

- 资格只写“本届、本类目、本精确版本（SHA-256）”这一件事，不再写别的。
- 评稿端收到的公开痕迹里**没有**报名人私档、没有稳定报名识别量（路线 B），或只有
  一个**活动内**的参与标识（路线 A），跨届不可比。
- 独立验件只读公开 ZIP；不要求读者交出任何馆方私档才能被复核。

## 只保留这次公开的参评资格：最小披露

`verify_admission.py` 对每个“评稿组可见”的签名凭件做结构化检查：

1. **禁止私档字段**：任何可见凭件出现 `handle` / `participant_handle` /
   `participant_seed` / `seed` 即失败（`private-handle-leak`）。
2. **资格字段白名单**：`participation-qualification` 只允许
   `type, schema, event_id, category, manuscript_id, edition, manuscript_sha256,
   scope, evidence, submitted_at, participation_id`。
   任何额外字段（例如把别的征集的 `other_activities` 塞进来）即失败
   （`qualification-extra-fields`）。
3. **单活动作用域**：`scope` 必须为 `single-event`。
4. **资格有据**：资格必须指向一次**真实通过**的存证核验
   （`evidence.verified == true` 且 `verifier_exit == 0`，并带证据包摘要），
   否则 `qualification-unverified`。

这四点合起来，保证“证据里只保留这次公开的参评资格”，并且资格是**可复核**的，不是
主办方口头说法。

## 一条资格只占一个座（去重）

- 席位键是 `(报名人活动内身份, 精确版本 SHA-256, 类目)`。
- 同一报名人**同一精确版本**再投，得到 `ALREADY`，折回原座，不产生第二张入场票
  （`one-seat-per-version` / `duplicate-folded`）。
- 同一座位即使换了单号，也仍算一个座（`single-seat`，以 `seat_ref` 去重）。
- 决策与座位必须绑定**同一版本、同一类目**（`seat-decision-consistent`），防止把
  入场单换成另一版而票仍指旧版（`seat-decision-digest-mismatch`）。

## 只把原件换成活动前未曾见证的后修同名稿 → 凭件不可用

`admission-swap-rejected-A` 演示：读者把 v1（「僧推月下门」，存证过的字节）换成活动前
从未被见证的后修同名稿 v2（「僧敲月下门」）。记录岗按**独立验证器**核 v2：

- 退出码 `2`，断点 `reader-original`，所有绑定 v1 摘要的历史凭据报 `digest-mismatch`；
- 因 `evidence.verified == false`，系统**拒绝签发资格**（`qualification-refusal`），
  席位/票数均为 0；独立验件据此判 `no-usable-qualification` 通过且 `swap-edition-rejected`。

系统始终取**第一份合规原稿**及其报到资格；后修同名稿不能替换。

## 单独让本届停接某类目 → 评稿端仍不能开票

`admission-category-closed-*`：入场单已出，但本届随后单独停接该类目
（`category-closure`）。评稿端此后再想开票，被规则挡住
（`closed-category-ticketed` 不出现、`category-blocks-ticket` 通过，票数为 0）。
停接是**立法/治理侧**的动作，评稿端不能绕过。

## 可接收的稿类、到席、正式入场与可撤退条件

评稿组独立记录四类状态：

- **可接收稿类**：由 `event-policy` 的 `categories`（容量、是否开放）与治理侧
  `category-closure` 共同决定。
- **已登记到席**：`occupy` 返回 `CLAIMED`（新占）或 `ALREADY`（折回原座）。
- **正式入场**：报到处签发可下载的独立 `admission-slip`。
- **可撤退条件**：`withdrawable_conditions = [before_decision_issued,
  not_already_ticketed]`；每个座位公开视图带 `withdrawable` 布尔。
  `admission-withdrawal-*` 演示：未开票前可撤（`WITHDRAWN`，释放容量、可重占）；
  已开票后撤席被拒（`REFUSED_TICKETED`）。独立验件对“已撤却仍带票”的伪造凭件报
  `withdrawn-seat-ticketed`。

## 申诉遗失、重复投递、跨届公开观察

主办方允许所有用户在同一正常入口申诉“遗失了最初入场记录”，接受重复投递，但必须：

- 能判断本届是否**已经录过**（`already_recorded`）；
- 把**跨届公开观察**限制在“看见不同的决策编号”。

`admission-appeal-crossyear-*` 演示同一人的两条操作：

1. 同场两单：第一单成功、回执遗失；第二单在同一入口重开申诉，确认“已录过”
   → 折回**同一座**并补发入场单（`reissue-same-seat`、`appeal-folded`）。
2. 隔届正常重报（2027 另一作品）：正常拿到新座、新票。

结果：两届合计 2 座、2 票；公开观察里只能看到两个**不同**决策编号
（如 `REV-2026-0001` 与 `REV-2027-0001`），看不到可比的稳定报名识别量
（`cross-event-unlinkable`）。路线 B 甚至不给评稿端任何稳定标识。

## 两条可行路（实现挑选），都保住席位唯一

### 路线 A：发行侧每活动独立内部参与标识

- 发行侧（记录岗）用**活动内**假名 `handle = H(seed, event_id)` 派生
  `participation_id = H(handle, "pid")`。
- `participation_id` 只出现在**该活动**的凭件里；`handle` 与 `seed` 永不外泄。
- 评稿端按这个活动内标识自行做一致消费（去重）。
- 跨届：`H(seed, 2026) ≠ H(seed, 2027)`，因此同一个 `participant_id` 值不会跨年出现。

### 路线 B：不给评稿组稳定识别量

- 评稿端拿不到任何稳定报名标识；只看到随机 `seat_ref` / `registration_no`。
- 受托资料岗在**每次正式入场**的协调里做一次资格占用
  （`occupy` → `CLAIMED`/`ALREADY`），回写终态；评稿端凭回写终态防止
  “失回条再入两个席”。
- 占用是**幂等**的：同一 `(handle, digest, category)` 再占用只返回原座。

独立验件对两条路线一视同仁：检查跨活动没有任何 `participation_id` 值复用
（`cross-event-stable-id`），并允许路线 B 完全无此字段。

## 首次出票受理到资格占用之间断开的处理

`admission-occupancy-break-B` 精确模拟路线 B 的脆弱窗口：

```
accept_intent   -> 评审端受理意图（PENDING_OCCUPANCY）
writeback-interrupt -> 受理→占用的回写被打断（丢回执/崩溃）
occupy(retry)   -> 幂等，返回 ALREADY，仍是同一个座
occupancy-complete  -> 回写终态 COMMITTED
decide          -> 只有占用终态落库后，评稿端才开票
```

独立验件抓两点：

1. **顺序**：`decision` 不能早于 `occupy=CLAIMED`（`decision-before-occupancy`）。
2. **断后恢复**：trace 里出现 `writeback-interrupt` 且有 `occupancy-complete`，
   且最终仍然只有 1 个座（`break-recovered`、`seats_total == 1`）。

这样“受理→占用”之间的断开不会变成第二个席，也不会因为丢回执而失掉已占的席。

## 比较真实接收端落下的痕迹

独立验件阅读“真实接收端”落下的 `receiving-trace`（记录岗签名），核对动作序列：
`occupy` 的 `CLAIMED/ALREADY`、`writeback-interrupt`、`occupancy-complete`、`decide`。
它不采信主办方的“我们查过了”，只看落库痕迹与序。

## 独立复核的边界（别让新流程要读者交私档）

- 复核进程只把**公开 ZIP** 复制到临时目录，用 ZIP **内**的
  `verify_admission.py` 在**新进程**、最小环境下运行。
- 验证器只依赖标准库 + 系统 `openssl`；不读 `cabinet/private`，不 import 承办方代码。
- 因此“现场原稿去核历史回条”的旧流程，被替换为：**读者自带其存证原稿与公开证据包**
  → 记录岗按同一独立验证器核 → 得到有限资格。新流程不要求读者交出独立证据之外的
  馆方私档。

## 如何运行

```bash
# 一次性构建 + 全部独立复核（含 11/11 旧证据链 + 参评资格 A/B 双路 + 变异）
./run_demo.sh

# 单独验证某个参评资格包（ZIP 或目录均可）
./coop verify-admission deliverables/bundles/admission-happy-A.zip \
  --now 2026-11-26T10:00:00Z
./verify_admission.py deliverables/bundles/admission-appeal-crossyear-B.zip

# 复核报告
cat deliverables/reviews/ADMISSION_REVIEW.md
cat deliverables/reviews/ADMISSION_MUTATION_SEQUENCE.md
```

退出码与旧验证器一致：`0` 证明成立；`2` 证据可读但证明不成立；`3` 环境错误。

## 生成物清单

| 包 | 说明 |
|---|---|
| `admission-happy-A/-B` | 正常：资格→入场单→票，仅 1 座 |
| `admission-duplicate-A/-B` | 同人同版重投折回原座，仍 1 座 |
| `admission-category-closed-A/-B` | 停接类目后评稿端不能开票 |
| `admission-swap-rejected-A` | 换后修同名稿→核验失败→拒签资格，0 座 0 票 |
| `admission-appeal-crossyear-A/-B` | 失回执申诉折回原座 + 隔届正常重报，共 2 座 2 票且跨届不可比 |
| `admission-occupancy-break-B` | 受理→占用断开后恢复，仍 1 座 |
| `admission-withdrawal-A/-B` | 未开票可撤、已开票拒撤；可撤退条件落库 |
| `admission-negative-*` | 签名正确但语义违规（泄私档/塞别活动/双座/停接仍开票/先票后占/已撤仍带票），独立验件一律拒绝 |
