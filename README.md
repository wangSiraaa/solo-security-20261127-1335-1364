# 匿名考试辅助安排 · 身份属性核验与答题包生成（虚构样例）

一套**完全虚构**的资格考试辅助安排流水线：把「核验谁有资格获得哪种呈现」与
「生成设备可读的答题包」两件事拆成两个互不可见的席位，并且从数据模型层面就让
姓名、证件号、申请理由**无处存放**。

> 所有考试名、考场、别名、设备号、题目文本均为虚构。无需真实学校或真实个人数据。

---

## 一、要解决的问题

报名机构认定：某次考试的持有人 + 两项**可分别选择**的辅助安排——「逐题显示」
与「计时提示」。学员可以只提交其中一项，也可以先选一项、之后再加另一项。

技术员（现场席位）只拿到**本地虚构报名凭据**和**终端设备**，不得持有实名名单、
身份证号或接受辅助安排的理由。

一道门槛：**学校的普通课程卡不能冒充这次考试的凭据。**

---

## 二、两种可互换的签发产品

题干给了两个签发产品，二者都由同一份虚构资料
（`issuer/exam_proofs.json`）驱动，都能保证正常正例通过；按规则**只选一个**即可，
不需要同时生产两套证明。本实现两个都实现了（便于对照与测试），但**每一份答题单
只按所选产品兑现**。

### 产品 A：整场匿名证（`SessionAnchorIssuer`）

- 面向**特定考场**签一张**整场**匿名证（`ExamProof`）。
- 考场自己维护本场**临时别名**与**已核能力**（本地账本，不含姓名）。
- 答题时允许用户**先选计时、下一题再开逐题**；同一张匿名证整场有效。
- **代价**：整场的「能力组合」对考场是**可见**的——一打开设备，考场账本上
  该别名的全部已核能力都会暴露。这正是本产品的语义。

### 产品 B：逐项领用件（`SingleUseIssuer`）

- 每一项能力是一张**提前签好、可独立验证**的领用件（`RightProof`），
  由发行席**绑定到这次考试 + 这台设备**（`reader`），并带 HMAC 签名防篡改。
- 每张领用件**一次性**使用。
- 设备启用「逐题显示」时**不会获悉**考生还有「计时」能力——领用件只说明它自己
  那一项。
- 若想**加做计时**，须持**另外一张**、由发行席绑定到**计时设备**的领用件。

> 选哪个？若要满足题干「办理有逐题功能需求的第一份答题单」，两个产品都能出。
> 本仓库默认走产品 B（演示 `python -m exam_desk.demo`），因为它最贴切地表达了
> 「设备只看到自己那一项」的隐私要求；`python -m exam_desk.demo anchor` 展示产品 A
> 的「整场组合可见但整场匿名证可复用」。

---

## 三、隐私边界（结构性保证，而非口头承诺）

1. **模型层**：`ArrangementRequest` 只含 `exam / room / alias / reader / initial /
   second_right / second_reader`。没有姓名字段，没有证件号字段，没有理由字段。
2. **输入层**：`loader.assert_no_pii` 会遍历读入的 JSON，遇到
   `name / real_name / id_number / national_id / reason / diagnosis / ...`
   等键，或疑似 15/18 位证件号，直接抛 `PrivacyViolation`。
3. **凭据层**：凭据里只有别名与考试/考场/设备/能力，绝无身份属性。
4. **答题包层**：`Packet` 只含公开题面文本、页号、题号与「按下一页后的题号」，
   **绝不写入** `answer_private`（测试 `TestPacketHygiene` 断言）。

---

## 四、答题包生成（publisher 独立成席）

publisher 独立持有：**原卷**、**机型每页可显示字符数**、**用户现场选择**。
它看不见姓名，也看不见答案。

两个**相互独立**的输入：

| 输入 | 来源 | 作用 |
|------|------|------|
| 已核验的辅助项 | 现场核验结果 | 决定是否「逐题」分页 |
| 机型宽度 `width` | 设备自身 | 决定每页多少字符 |

分开取值，才能做到：**只换机型、不重验凭据**也能正确重排。

### 分页规则

- `question_view`（逐题显示）**开启**：按**当前题**切分成真正的屏幕页。
- **未开启**：把各题正文拼成一条流，按设备宽度连续切页。

### 题目与设备样例

原卷（`publisher/exam_paper.json`）：

- 1 号题「星夜月光圆明」——**6 字符**
- 2 号题「青松落雪」——**4 字符**

设备 `r1` / `r2`：每页 **4 字符**，启用逐题显示后：

| 页 | 题 | 正文 | 按下一页后的题号 |
|----|----|------|------------------|
| 1 | 1 | `星夜月光` | 1 |
| 2 | 1 | `圆明` | 2 |
| 3 | 2 | `青松落雪` | — |

→ **第一题两页、第二题一页**（符合题干要求）。

### 迁移对比

把同一份已核安排迁到 `alternate`（每页 **3 字符**），不重验凭据：

| 页 | 题 | 正文 |
|----|----|------|
| 1 | 1 | `星夜月` |
| 2 | 1 | `光圆明` |
| 3 | 2 | `青松落` |
| 4 | 2 | `雪` |

→ **第二题也变成两页**（符合题干要求）。

---

## 五、交卷收据与局部复评（anonymous receipt + single-question appeal）

在既有「本场资格核验 + 终端按宽度显示」之上，新增两个边界：

### 一次正式交卷、一张匿名总收据

- 考生可在若干**草稿页**填写同一题的答案（`DraftBook.write` 逐页追加）。
- **正式交卷**只发生一次（`ExamRoom.confirm_submission`）：取每题**最新**的草稿页作为正式作答。
  同一场再交一次会抛 `DuplicateSubmission`——**不能制造第二份交卷**。
- 考场返回一张**整场匿名总收据**（`Receipt`）：只有 `exam / room / receipt_id / signature`，
  没有姓名、别名、逐题指针，也不含任何答案文本。考生离场只带这一张。
- 本场资格仍走既有 `Desk.submit`：未核验不得正式交卷（`ExamVenue.confirm` 先核后交）。
  同一终端**换页面宽度**用 `Desk.rerender(width=...)` 重排，**不重验凭据、不产生第二份交卷**。

### 独立保管席按题封存（本题选用的方案）

- 交卷时 `CustodianDesk` 为**每一题**封一格（`SealedSlot`：正式作答版本 + 封卷时题面文本/版本）。
- 申诉受理后，保管席**只开被申诉的那一格**，并记录**取件时间**（`openings`）。
  代价正是「复核依赖保管席，且它会看到取件时间」——与题干给出的取舍一致。

### 阅卷席按「作答版本」记分

- `GradingDesk` 独立记下逐题评分，**绑定到确切作答版本**（内容摘要 `version_id`），而不仅是题号。
- 版本号是规范化文本的摘要：**字数相同、匿名题号相同但字不同**的两稿（如 `南桥` / `东桥` / `北桥`，
  都 2 字、都在第 2 题）得到**不同版本号**，因此能区分「分数打在旧稿」与「原分数确认无误」。
  纯空白差异不另立版本（`" 北桥 "` 与 `"北桥"` 同版本）。

### 仲裁包只含争议题

`ArbitrationDesk.admit` 产出的 `ArbitrationPacket` 精确包含：

- 争议题的**原文 + 版本**（来自原卷，只查这一题）；
- `scored`：评分实际绑定的**作答版本 + 文本**（可能是旧稿）；
- `formal`：保管席开格得到的**正式作答版本 + 文本**；
- 该题的**评分记录**。

**不含**：考生姓名、辅助安排、未申诉题目的答案、仍属草稿的改动。
`to_dict()` 里 `scored_is_stale` 直接给出「旧稿 / 一致」判定。

### 改分回到同一成绩单一次，且不覆盖之后的复核

`ArbitrationDesk.apply` 在**原成绩单**上追加一代（`ScoreRecord.generation`）：

- 评分绑在旧稿 → `score_was_on_old_draft`，按正式作答改判，`generation+1`；
- 评分已绑正式作答（或本次规则得同分）→ `original_score_confirmed`，**不重复加分**；
- 若受理后已有**更晚的复核生效** → `superseded`，**不覆盖**（`GradingDesk.apply_appeal` 还要求
  generation 严格 +1，拒绝跳代）。
- 原始记录（第 1 代）作为历史保留，`GradingDesk.transcript` 给出**复评前后原记录与最终结果**，
  且 `submission_count` 始终为 1——没有第二份交卷。

### 演示

```bash
python3 -m exam_desk.demo_appeal          # 两题小考试完整走查
python3 -m exam_desk.demo_appeal --json   # 机器可读
```

走查覆盖：草稿页 `南桥` + 正式稿 `北桥` → 阅卷误绑旧稿给 1 → 只申诉第 2 题并改判 2 →
第 1 题正文不出现在仲裁包 → 只恢复真实交卷为 `南桥` 时旧分维持 → 恢复正式稿 `北桥` 且已按同版给 2 时
再申诉只确认、不再加 1 → 原终端换宽度再交卷 → 成绩单展示复评前后。

---

## 六、要求 → 实现 / 测试对照

| 题干要求 | 实现 | 测试 |
|----------|------|------|
| 两个签发产品都保证正常正例 | `issuers.py` | `TestBothProductsDeliverFirstPacket` |
| 产品 A 整场组合对考场可见 | `SessionAnchorIssuer.verify` 返回整场能力 | `TestSessionAnchorVisibility` |
| 产品 A 可先计时、下一题再开逐题 | 匿名证整场复用 | `test_anchor_reusable_within_session` |
| 产品 B 逐题不获悉计时能力 | 领用件只回单项 | `test_question_view_does_not_reveal_timer` |
| 产品 B 加计时须另张绑定计时设备的领用件 | `ReaderMismatch` / 设备绑定校验 | `test_timer_needs_separate_chit...`、`test_chit_device_binding_enforced` |
| 课程卡不能冒充 | `ProofTypeMismatch` | `TestSchoolCourseCard` |
| 技术员不持实名/证件号/理由 | 模型无字段 + 输入门禁 | `TestPrivacyBoundary` |
| 原卷 6/4 字符、每页 4 → 第一题两页第二题一页 | `PacketGenerator` | `test_required_pagination` |
| 换成本校上一场 → 待核 | 考试不符 → `WrongExam` | `test_swap_to_previous_session_is_pending` |
| 恢复本场证明 + 机型改 3 → 第二题两页 | `rerender` 独立取宽度 | `test_restore_then_widen`、`test_width_three_...` |
| 展示跳到第二题时设备所见 | `Packet.device_view/after_next` + demo | `test_device_view_on_jumping_to_second_question` |
| 支持另加考试、设备和候选页 | `Publisher.add_paper`、`Desk.add_presenter`、`candidate_pages` | `TestExtensibility` |
| 不要求生产两套证明 | 每份答题单只按所选产品兑现 | （设计层面） |
| 一次正式交卷 + 匿名总收据 | `ExamRoom.confirm_submission`、`Receipt` | `TestReceiptAndSubmission` |
| 考生离场只带收据、只申诉一题 | `OrdinaryEntrance.file`、`AppealRequest` | `test_appeal_request_has_no_identity_or_other_questions` |
| 仲裁包只含争议题（无姓名/其他题/草稿） | `ArbitrationDesk.admit`、`ArbitrationPacket` | `TestArbitrationPacketScope` |
| 保管席只开一格并记录取件时间 | `CustodianDesk.open_slot` / `openings` | `test_custodian_opens_exactly_one_slot` |
| 区分「分数打在旧稿」与「确认无误」 | 内容摘要版本号 + `scored_is_stale` | `TestScoreCorrection`、`TestEqualLengthSameQuestionNumber` |
| 改分一次、不造第二份、不覆盖后续复核 | `generation+1` 守卫、`superseded` | `test_later_review_not_overwritten_by_earlier_appeal` |
| 原终端换宽度再交卷 | `Desk.rerender(width=...)` | `TestTerminalWidthIndependent` |
| 成绩单展示复评前后原记录 | `GradingDesk.transcript` | `TestTranscriptView` |

---

## 七、运行

```bash
# 测试（标准库 unittest，无需第三方依赖）
python3 -m unittest -v test_exam_desk

# 演示：产品 B（逐项领用件）——默认
python3 -m exam_desk.demo

# 演示：产品 A（整场匿名证）
python3 -m exam_desk.demo anchor

# 机器可读
python3 -m exam_desk.demo --json

# 演示：交卷收据 + 局部复评（两题小考试）
python3 -m exam_desk.demo_appeal
python3 -m exam_desk.demo_appeal --json
```

### 跳到第二题时设备看到了什么（真实生成的答题包输出，截取自 demo）

```
生成的答题包（3 页）：
  页1  第1题[0]  '星夜月光'  → 下一页题号 1
  页2  第1题[1]  '圆明'      → 下一页题号 2
  页3  第2题[0]  '青松落雪'  → 下一页题号 None

跳到第二题时设备看到了什么：
  最初:       页1 第1题[0] 正文='星夜月光'  按下一页后题号=1
  按1次下一页: 页2 第1题[1] 正文='圆明'      按下一页后题号=2
  按2次下一页: 页3 第2题[0] 正文='青松落雪'  按下一页后题号=None
```

设备在每个片段上只看到：**当前正文片段**与**按下一页后将进入的题号**——
既不提前暴露后道题答案，也不携带任何实名信息。

---

## 八、代码结构

```
exam_desk/
  model.py       数据模型（凭据 / 设备 / 试卷 / 答题包 / 收据 / 评分 / 申诉）
  signing.py     HMAC 演示签名（防篡改；非生产密码学）
  issuers.py     两个签发产品
  publisher.py   答题包生成器 + 多考试注册表（Publisher）
  session.py     现场核验台（Desk）与场次（Session），含原终端换宽度的 rerender
  appeal.py      交卷收据 / 保管席 / 阅卷席 / 仲裁席 / 普通入口
  loader.py      输入加载 + 隐私门禁
  demo.py        走查脚本（资格与答题包）
  demo_appeal.py 走查脚本（收据 + 局部复评）
test_exam_desk.py 56 项端到端测试
```

## 九、说明与边界

- 签名使用演示 HMAC 密钥，仅用于本虚构样例的防篡改演示，**非生产密码学**。
- 别名是**本场临时**的；模型与凭据都不含跨场持久身份。
- 产品 A 的「整场组合可见」是语义要求，不是缺陷；若需要「只看自己那一项」，
  请选产品 B。两者不必同时上线。
