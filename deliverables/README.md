# 公开交付物与独立核验指南

这个目录可以整体交给陌生读者、异馆或另一个本地复核进程。它不包含见证私钥，也不要求读取 `../cabinet/private`。

## 先看结论

- 交割选择、期限、谁持有什么：[`DECISION.md`](DECISION.md)
- 实际交付 ZIP 的跨进程复核结果：[`reviews/EXTERNAL_REVIEW.md`](reviews/EXTERNAL_REVIEW.md)
- “先验证 → 移晚续存 → 恢复日期 → 换第二版”的连续操作报告：[`reviews/MUTATION_SEQUENCE.md`](reviews/MUTATION_SEQUENCE.md)
- 公钥指纹：[`trust/FINGERPRINTS.txt`](trust/FINGERPRINTS.txt)

## 目录

- `verify_independent.py`：零 Python 第三方依赖的独立验证器；调用系统 `openssl` 验 Ed25519 签名。
- `policy.json`：签名制度策略，规定各见证员有效期和替代见证生效日。
- `trust/`：公开钥匙、钥匙映射和指纹固定文件。
- `bundles/*.zip`：可直接拿走的证据包。
- `reader-originals/`：模拟“读者/复核进程自己带来的原件”，包括只差一字的 v1/v2。它们**不在** `dengying-registry-timely.zip` 轻量证据包内；放在这里只是让本题跨进程复核可重复，真实流程中应由持件读者自行提供。
- `reviews/`：另一个进程从临时目录解压 ZIP 后跑出的 JSON/Markdown 报告。

## 核验自包含跨馆证据包

```bash
tmp="$(mktemp -d)"
cp /workspace/deliverables/bundles/qixia-crosslibrary.zip "$tmp/"
cd "$tmp"
unzip -q qixia-crosslibrary.zip
python3 qixia-crosslibrary/verify_independent.py qixia-crosslibrary
```

退出码：

- `0`：请求的证明成立；
- `2`：证据可读且程序完成，但证明不成立或链断裂；
- `3`：命令或环境错误。

加 `--json` 可得到机器报告，加 `--now 2026-11-27T09:00:00Z` 可固定核验时钟。

## 核验轻量续存包并绑定读者原件

轻量包不含正文。读者必须提供自己带来的原稿：

```bash
python3 verify_independent.py \
  bundles/dengying-registry-timely \
  --original reader-originals/DENG-YING-v1-tui.txt
```

或从 ZIP 解压后运行包内验证器。

## 两个指定破坏实验

### 1. 最后一次续存被移到截止日之后

```bash
python3 verify_independent.py \
  bundles/dengying-late-renewal-after-deadline \
  --original reader-originals/DENG-YING-v1-tui.txt
```

预期：退出码 `2`，`break_at.artifact_id = "renewal-4"`，错误 ID 为 `deadline-anchor-late`。

### 2. 日期恢复，但读者带来第二版

使用未改动的 `dengying-registry-timely` 包，只把 `--original` 换成：

```bash
python3 verify_independent.py \
  bundles/dengying-registry-timely \
  --original reader-originals/DENG-YING-v2-qiao.txt
```

预期：退出码 `2`，断点为 `reader-original`，随后每个绑定摘要的历史凭据都报 `digest-mismatch`。

## 只拿登记处今日说明

```bash
python3 verify_independent.py bundles/registry-statement-only
```

预期退出码 `2`。当前说明即使有登记处签名，也不能替代历次原时点回条。

## 签名与摘要协议

每个 JSON 凭据都是 envelope：

```json
{"schema":"archive-coop-envelope/1","algorithm":"Ed25519","key_id":"...","data":{...},"signature_b64":"..."}
```

- 整件原稿使用 SHA-256；所有日期为 RFC 3339/ISO-8601 UTC。
- Ed25519 签名对象是 `envelope.data` 的规范化字节：Python 等价于  
  `json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")`。
- `signature_b64` 是 64 字节 Ed25519 签名的标准 Base64。
- 凭据间引用使用整个 envelope 文件的 SHA-256，而不是只哈希内部字段。
- 验证器调用 `openssl pkeyutl -verify -pubin -rawin`，无第三方 Python 包依赖。

## 信任锚说明

包内公钥能验证签名，但“该信哪把公钥”仍需真实部署中的线下/带外指纹渠道。这里的 `trust/anchors.json` 固定了包内公钥指纹，`trust/FINGERPRINTS.txt` 给出可读指纹；真实跨馆场景应通过馆际交换或治理公告另行确认该指纹。

## 一键重建并复核

在仓库根目录：

```bash
./run_demo.sh
```

它会重建所有原稿、钥匙、回条、ZIP 和变异样本，启动本地 HTTP 见证进程办理在线正常稿，然后运行 `scripts/external_review.py`。复核进程只把 ZIP 和读者原件复制到系统临时目录，并用 ZIP 内的验证器核验。

---

# 收件册封册与复核（register sealing）

这一组交付物回答一个独立的问题：

> **封册当天没见到回条，能否据此驳回档主的补录申请？**
> 不能。一份本馆确实签收、却没被封进册的有效回条，不能被“册中未见”推翻。

## 结论（四种唯一合法处置）

经办对每位来人的单独范围，只能得出下列之一，且由证据唯一决定：

| 处置 | 含义 | 产出 |
|---|---|---|
| `recorded` | 该不透明键是封册的已提交叶节点 | 已收件回执 |
| `pending` | 册未完整封存，缺席尚不能证明什么 | “待查”，须待完整封册后复查 |
| `omission-supplement` | 完整封册里缺席，但来人持有本馆真实回条 | **进入补录流程**，给下一环节编号 |
| `not-recorded` | 完整封册里确凿缺席，且无真实回条 | 未收录证明（缺证待补） |

关键规则：

- **补录不可被“册中未见”推翻**：真实回条 + 完整封册缺席 ⇒ 只能是 `omission-supplement`。
- **未完整封册不出未收录证明**：册未封全时只能是 `pending`；登记员事后补写的“重查无件”不能替当时收件范围作证。
- **撤完整标记、固定条目**：只撤掉早班封册的完结标记时，已提交条目（键与根）必须保持不动，状态改为“待查”。
- **已提交条目不可被后册丢弃**：任何后册若删去前一册已提交的键，整份封册证据被拒。
- **案号绑定**：回执须绑定来人本人的案号；仅把委托案号改成同姓另一件，不能拿到原案凭件。
- **隐私范围**：公开回执/补录凭件只含不透明 32 位十六进制键与计数；姓名、题目、件数从不离开私有柜。

## 两条可互换路线

同一读者、同一封册、同一补录，两条路线都必须办得成，并得出同一结论：

1. **commitment-reuse**：复核柜持有封册的不透明键集合，针对已发布且不可变的根，生成收录/缺席证明。
2. **secret-shard-seat**：各收件位秘存自己辖段的完整键；受托席（trusted seat）只按来人的单独范围复查，向复核柜交出范围化证明，证明可对已发布的各站子树根校验。

每周新增复核请求只需动用与**本人范围**相关的材料：commitment-reuse 路线用已封册键集；secret-shard-seat 路线用受托席按本人键生成的 `scoped-recheck-evidence`。两者都不暴露他人。

当某个登记位不再接受新任务时，它把辖段秘存**托管（escrow）**给继任受托席，已经签下的复核安排因此继续兑现。

## 自查命令

```bash
# 单份封册复核（ZIP 内自带验证器，可交给异馆）
python3 verify_register.py bundles/register-omission-supplement.zip
python3 verify_register.py bundles/register-tamper-case-swap.zip   # 退出码 2

# 跨进程复核全部十种情形
python3 scripts/register_review.py

# 每周单独复核（两条路线 + 隐私范围 + 登记位退任）
python3 scripts/weekly_recheck.py
```

结果见 [`reviews/REGISTER_REVIEW.md`](reviews/REGISTER_REVIEW.md)、[`reviews/WEEKLY_RECHECK.md`](reviews/WEEKLY_RECHECK.md)。

## 封册回条协议

回条是**纯文本签名信封**，可直接打印、交接、再由陌生人读回：

```text
ARCHIVE-COOP-RECEIPT/1
key_id: <签发收件位的键 id>
data: <回条负载的规范化 JSON>
signature_b64: <对 data 规范化字节的 Ed25519 签名>
```

- `data.receipt_key` 是不透明 32 位十六进制查找键，由随机 nonce 派生；同一人/题目的两次申请不会共用键，手持本人回条也无法枚举或关联他人。
- `data.return_no`、`data.period_label` 印在回条上，用于路由到正确的册。
- 分类（`sealed` / `not-in-register` / `pending`）由复核柜只看键与封册证据决定；签名真伪由验证器另行核验。
