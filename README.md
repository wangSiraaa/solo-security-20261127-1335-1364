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
4. 由独立 Python 进程把 ZIP/读者原件复制到临时目录，仅使用解压出的验证器复核场景（含未重签的日期篡改，以及月刊双站的有范围可信更正）。

最终应看到全部预期结果通过（当前外部复核为 `19/19`，另有 5 步变异序列与一次预审+三次现场校核），并生成：

- `deliverables/reviews/EXTERNAL_REVIEW.md`
- `deliverables/reviews/external-review-summary.json`
- `deliverables/reviews/SCOPED_FLOW.md`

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
deliverables/            可交给陌生读者/异馆的实际交付物
  verify_independent.py  独立验证器，仅标准库 + openssl
  bundles/*.zip          自包含包、轻量链、月度双站包、负面变异
  reader-originals/      读者带来的原稿（含差一字的 v1/v2，及月刊 YUEKAN-QIXI-v1.txt）
  gazettes/              后来发布的有范围可信更正公报（按天分别传入，不进历史包）
  reviews/               另一本地进程的实际复核报告，含 SCOPED_FLOW.md
scripts/external_review.py
                         从 ZIP 暂存并启动新进程复核
scripts/online_flow.py   启动 HTTP 见证进程并办理在线正常稿
scripts/scoped_flow.py   一次预审 + 三次现场校核的月刊双站流程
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
- 有范围的可信更正只作用于“席位 + 工作日期区间”，同一机构的其它日期/席位回条仍采信；同名机构不被整体作废。
- 依赖同一条坏日回条的后来转录塌缩到同一独立依据；两条引用同一坏日的续存只剩一条时点依据，独立依据不足即失败。
- 政策要求的单处失效后继续核验：删去任一仍采信的依据后若仍能核验则通过，并记录被剔除与仍采信来源。
- 只凭行前“合格”字样、既无原始历史副本也无审查席依据明细者，`material-form-missing` 失败。

具体交割选择和谁持有材料见 [`deliverables/DECISION.md`](deliverables/DECISION.md)；陌生读者操作说明见 [`deliverables/README.md`](deliverables/README.md)。

## 有范围的可信更正（月刊、双站）

除上面的跨馆/续存场景外，本仓库还实现了“旧见证哪天不再采信、但只作废某席某段工作日期”的情形：

- 月刊 `YUEKAN-QIXI` 在甲、乙两座档案站分别交存；甲 6 日、乙 9 日各有独立收见。登记截止在 12 日之前。
- 出差核验员离线三天，联合通信站每天送来一张**有范围的可信更正公报**（`deliverables/gazettes/`）。每张只作废“某席 + 某段工作日期”，**不会**因同一机构名称就把该机构所有回条作废。
- 验真时把来源归并为**独立依据**（席位 + 工作日期）：依赖甲 6 日回条的后来转录会塌缩到同一依据，不构成独立第二条。删去甲 6 日之后乙 9 日仍足够；把乙独立收件换成依赖甲 6 日的转录，则因独立依据不足而失败。
- 接收政策同时接受两类行前材料：**原始历史副本**（form 1）或**现时合格审查席逐来源复核后所签的依据明细**（form 2）。只凭行前“合格”字样不给通过信。
- 验真器每收到一页旧记录都重验签名，再逐案应用公报：命令 `./verify_independent.py BUNDLE --original FILE --gazette G1 [--gazette G2]`。

一次预审 + 三次现场校核的实际记录见 [`deliverables/reviews/SCOPED_FLOW.md`](deliverables/reviews/SCOPED_FLOW.md)，可运行 `python3 scripts/scoped_flow.py`。外部进程复核这些场景见 `EXTERNAL_REVIEW.md` 的 10–17 号用例。
