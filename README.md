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
4. 由独立 Python 进程把 ZIP/读者原件复制到临时目录，仅使用解压出的验证器复核十四类场景（含未重签的日期篡改、用途核定两路一致性、撤权只关支配链等）。

最终应看到全部预期结果通过（长期证明 `11/11`，用途核定独立复核 `6/6`），并生成：

- `deliverables/reviews/EXTERNAL_REVIEW.md`
- `deliverables/reviews/external-review-summary.json`
- `deliverables/reviews/RIGHTS_REVIEW.md`
- `deliverables/reviews/rights-review.json`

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
cabinet/private/         模拟私钥和私有工作副本，权限 700；外部核验不读取
rights_crypto.py         用途核定引擎：加密/信封/账本原语（标准库 + openssl）
rights_engine.py         逐片段决策与账本重算（lazy 路线）+ 片段定位
rights_eager.py          发行时用途链 + 本地撤权更新（eager 路线）
rights_dual.py           两路对同一场景集的比较器
verify_rights.py         用途核定的独立消费端验证器
deliverables/            可交给陌生读者/异馆的实际交付物
  verify_independent.py  独立验证器，仅标准库 + openssl
  verify_rights.py       用途核定的独立验证器
  RIGHTS.md              连载用途来源核定说明
  bundles/*.zip          自包含包、轻量链、负面变异、用途核定包
  reader-originals/      读者带来的两版差一字原稿
  reviews/               另一本地进程的实际复核报告
scripts/external_review.py
                         从 ZIP 暂存并启动新进程复核
scripts/rights_review.py 用途核定包：独立复核 + 变异实验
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

具体交割选择和谁持有材料见 [`deliverables/DECISION.md`](deliverables/DECISION.md)；陌生读者操作说明见 [`deliverables/README.md`](deliverables/README.md)。

## 第二个问题：连载合订本的用途来源核定

上面的证明回答“某版逐字节是否当年已存在”。另有 `rights_*` 子系统回答**按片段
逐处**的问题：一条授权被撤后，已发出的合订本还该允许读者取哪一部分？哪条授权
支持哪个可独立读出的片段，哪些其它部分依赖同一份来源交件？

- 一篇短文可同时作题头引文、附录全文、另一篇依据；每种用途是**独立授权**，可独立
  撤销。撤销甲准作题头引文的那条，只关 A/C/D 三册里依赖它的题头引文；甲的正文、
  丙尾注、乙/丙正文、以及 B 册里无关的全文附录都仍在，**不整册拒绝**。
- 两路并行且须给出相同分区：**eager** 发行时签发逐处 `usage-chain`、撤权沿收藏件
  写本地更新；**lazy** 每次打开按开读时间重算、撤权只关支配链。旧借、后续未借
  两批、以及编辑后新增的引用都同样处理。
- 同名两版按**精确摘要**绑定，异版 `pending`，绝不从标题或末行猜来源。
- 编辑留签名 `publication-record`；读者留自己真实取书 `reader-access-record`。

```bash
python3 deliverables/verify_rights.py deliverables/bundles/rights-serial-usage \
  --scenario A-after-title-revocation
```

详见 [`deliverables/RIGHTS.md`](deliverables/RIGHTS.md)；机器结果见
[`deliverables/reviews/RIGHTS_REVIEW.md`](deliverables/reviews/RIGHTS_REVIEW.md)。

