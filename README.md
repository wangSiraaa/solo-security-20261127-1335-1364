# 档案合作社：长期保存与独立核验程序

这是一个可运行的模拟实现，回答的问题是：

> 旧电子签章/旧见证制度停用后，档主还能不能向陌生读者证明“哪一个逐字节版本”在当年已经存在？

答案是：**只能证明摘要被当年有效回条绑定、且在旧制度可采信期内完成了不断链的新制度移存或连续续存的那个版本。** 过期后补盖今日章、登记处今日新说明、或读者拿来的另一版原稿，都不能获得旧证明背书。

## 快速运行

```bash
./run_demo.sh
```

该命令：

1. 生成 Ed25519 模拟见证钥匙、签名策略、虚构书稿、旧回条、当年核对材料、移存见证和续存链；
2. 启动本机 HTTP 见证服务，实际办理一份“在线正常、材料完整”的原稿；
3. 生成公开 ZIP 交付包和指定负面变异；
4. 由独立 Python 进程把 ZIP/读者原件复制到临时目录，仅使用解压出的验证器复核十一类场景（含未重签的日期篡改）。

最终应看到全部预期结果通过（当前为 `11/11`），并生成：

- `deliverables/reviews/EXTERNAL_REVIEW.md`
- `deliverables/reviews/external-review-summary.json`

## 常用命令

```bash
# 只重建证据
./coop build

# 直接验证自包含跨馆包
./verify_independent.py deliverables/bundles/qixia-crosslibrary

# 验证轻量续存包与读者原件
./verify_independent.py deliverables/bundles/dengying-registry-timely \
  --original deliverables/reader-originals/DENG-YING-v1-tui.txt

# 机器可读报告
./verify_independent.py <bundle-dir> --original <file> --json

# 启动本地模拟见证/登记服务（127.0.0.1；端口自选或固定）
./coop serve --port 8765
curl http://127.0.0.1:8765/health
```

服务还提供 `POST /v1/witness/<key-id>/sign` 与 `GET /v1/registry/<manuscript-id>`；
`scripts/online_flow.py` 会自动启动一个临时端口的服务并走完整 HTTP 办理流程。

也可以直接核验 ZIP：

```bash
tmp=$(mktemp -d)
unzip -q deliverables/bundles/qixia-crosslibrary.zip -d "$tmp"
python3 "$tmp/qixia-crosslibrary/verify_independent.py" "$tmp/qixia-crosslibrary"
```

## 目录边界

```text
cooplib/                 合作社/见证服务/场景生成代码（承办方）
  admission.py           参评资格/入场/席位台账（活动层，不含私档外泄）
  admission_scenario.py  用真实证据包生成参评资格 A/B 双路与变异包
cabinet/private/         模拟私钥和私有工作副本，权限 700；外部核验不读取
deliverables/            可交给陌生读者/异馆的实际交付物
  verify_independent.py  存证链独立验证器，仅标准库 + openssl
  verify_admission.py    参评资格层独立验证器，仅标准库 + openssl
  ADMISSION.md           参评资格层说明与两条路线
  bundles/*.zip          自包含包、轻量链、负面变异、参评资格包
  reader-originals/      读者带来的两版差一字原稿
  reviews/               另一本地进程的实际复核报告
scripts/external_review.py
                         从 ZIP 暂存并启动新进程复核存证链
scripts/admission_review.py
                         从 ZIP 暂存并启动新进程复核参评资格（A/B 双路）
scripts/mutation_sequence.py / admission_mutation_sequence.py
                         连续破坏-恢复序列；证明语义违规也难逃拒绝
scripts/online_flow.py   启动 HTTP 见证进程并办理在线正常稿
```

## 已实现的关键安全性质

- 每份回条/见证/策略均为 Ed25519 签名 JSON envelope。
- 原稿使用整件 SHA-256 绑定；改一个字就会在所有历史凭据上摘要不匹配。
- 引用的旧回条/核对材料使用整个 envelope 文件的 SHA-256 固定，替换旧文件会断链。
- 新见证移存必须发生在策略规定的旧见证 `trust_not_after` 之前；晚一天或今天补章都会被定位到具体 `migration` artifact。
- 续存链检查序号、前件 ID、前件哈希、时间顺序和有效期间隙。
- 截止后重签的“最后一次续存”会被精确定位为 `renewal-4` / `deadline-anchor-late`。
- 只有登记处今日说明、没有历次原始凭据时，声明类型 `registry-statement-only` 验证失败。
- 登记处闭馆后，完整历史签名包仍可离线验证，但报告在线核对不可用。

## 参评资格层（新增，独立于存证链）

在存证链之上另有一个**只保留本届公开参评资格**的有限凭件与入场层，详见
[`deliverables/ADMISSION.md`](deliverables/ADMISSION.md)。它：

- 由记录岗按**同一独立验证器**核对真实存证包后才签发“单活动有限资格”；
- 只让评稿组看到本次活动所需的最小字段（拒绝私档、拒绝别家征集的参加情况）；
- 一人同版只占一座，重复投递/失回执申诉都折回原座；
- 换活动前未见证的后修同名稿则核验失败、不发资格；
- 单独停接某类目后，评稿端不能再开票；
- 跨届公开观察只限“不同决策编号”；两条路线（A 活动内标识 / B 每次入场占用回写）
  都保住席位唯一，且不给评稿组稳定报名识别量；
- 能处理“受理→资格占用”之间断开（丢回执/崩溃），幂等恢复仍只一座。

独立复核见 `reviews/ADMISSION_REVIEW.md` 与 `reviews/ADMISSION_MUTATION_SEQUENCE.md`。

具体交割选择和谁持有材料见 [`deliverables/DECISION.md`](deliverables/DECISION.md)；陌生读者操作说明见 [`deliverables/README.md`](deliverables/README.md)。
