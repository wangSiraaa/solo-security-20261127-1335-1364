# 保密决赛稿的入库与开封：公开入场页 + 两库分立 + 授权开封

本题要解决的是：征文馆收到两篇极短的保密决赛稿，栏目标题、两种可能结尾和交稿人都已公开；
**发榜前不得让外部从公开材料看出稿件选中了哪种结尾，也不能公开判断是否重复使用了去年某个结尾。**
旧程序的整件摘要仍留在馆内见证链里；但首页要给所有外部查询者一份可信的到件日期与参评号。
发榜后，接收者凭参评号取回交稿当时封存的原文，并可用**馆外核验软件**独立复核。

## 一句话结论

公开页只放 **到件日期 + 独立参评号 + 隐藏式承诺（commitment）**，不放正文、摘要、随机数或载体哈希。
承诺覆盖“精确字节 + 一次性随机数”，随机数分存在另一人管理的第二私库；单个私库既读不出正文也决定不了选择。
发榜后，开封处按本地名册、持票人名单和交存实物核办，签发“揭示件（opening：摘要+随机数+载体密钥）”，
连同**当时被见证的封存载体**一起交给授权人。馆外验证器无需私钥即可把释放字节与公开承诺、名册、柜内见证逐一绑定。

## 为什么不能“只把整份回条从网页上隐藏，改发一个与正文没有绑定关系的号”

- 那样的号只能证明“某天来了一份东西”，却无法在日后把**读者手里的字节**绑回当天那一条记录；
- 只要有人拿到旧整件摘要，就能逐一比对候选结尾，提前泄密；
- 一旦发榜，号与正文没有密码学联系，谁都可以声称任何版本是“当初那份”。

本题因此改为：公开**隐藏式承诺**（对精确字节做随机化哈希），参评号另有独立序号，二者都不从正文推导。
这样“提前不可辨、事后可绑定”同时成立。

## 公开首页固定字段（`PUBLIC_PAGE_FIELDS`，共 10 项）

```text
schema, type, page_version, submission_id, arrival_no,
arrival_date, commit_id, seal_commitment, issuer, witness
```

- 任何增删字段都是可见的制度变更，验证器逐一比对固定字段集合；
- 页面**不含** `digest / sha256 / randomizer / carrier_key / carrier_sha256`；
- `arrival_date` 由 `sealed-witness-2026` 在到件回条中见证；
- `arrival_no`（参评号）与 `commit_id` 由收稿员独立生成，不从正文推导；
- `seal_commitment = SHA-256(canonical({cryptosystem, digest, randomizer}))`。

实测页面（`deliverables/sealed/public-intake/page.json`）字段即为此集合，`.zip` 可直接交给外人。

## 两个私库、一台普通机器

| 库 | 管理者 | 内容 | 单独能否读出正文 |
|---|---|---|---|
| vault-alpha | `custodian-alpha-2026` | 封存载体密文（`coop-sealed-carrier/1`），可选可信区明文工作副本 | 否（缺密钥） |
| vault-beta | `custodian-beta-2026` | 随机数 + 载体密钥 | 否（无密文） |

- 载体用 vault-beta 的**载体密钥**经 scrypt 派生流加密；只拿到 vault-alpha 的密文无法解密；
- 只拿到 vault-beta 的密钥/随机数没有密文也无从还原；
- `deliverables/sealed/vault-separation-audit.json` 记录：明文字节不在密文中、错误密钥无法解开、
  两库合起来才能解开、vault-beta 无密文、vault-alpha 无随机数。

**两种保管方式同一制度**：`DENG-YING-FINAL-2026` 用“仅密文”保管；`DENG-YING-FINAL-2026-PLAIN`
用“可信区保存明文”保管。两者公开页字段集合、承诺算法、持票人授权表完全相同，验证结果一致。

## 发榜与开封

- 名册 `contest-roster-2026` 在 `RESULTS_TIME=2026-12-05T10:00:00Z` 发布，公布**当选承诺**（不是摘要），
  因此公开的“选中结尾”只在发榜后出现，发榜前无法判断；
- 开封处 `unseal-office-2026` 持**本地许可表** `PERMITS-2026-12`（每稿一行持票人授权）；
- 授权开封件绑定：名册整件哈希、持票人、生效时间、承诺 id；
- 揭示件 `opening` 含摘要 + 随机数 + 载体密钥，用于馆外复算承诺并解密载体。

**止在产出材料之前**：“到件日期未到发榜”“持票人未被分配查稿权限”“开封处未出具授权”三种情况下，
`release_unseal` 直接返回 `released=False`，**不生成任何释放件**（见 `results["before_results"]`、
`results["no_permit_allocated"]`）。

## 馆外核验（无需私钥）

```bash
# 公开入场页（任何人）
python3 deliverables/sealed/verify_sealed.py deliverables/sealed/public-intake

# 授权开封包：必须同时给出当年公开首页，防止换页
python3 deliverables/sealed/verify_sealed.py \
  deliverables/sealed/bundles/unseal-authorized-v1 \
  --page deliverables/sealed/public-intake \
  --now 2026-12-05T12:00:00Z
```

验证器检查链：

1. 首页固定字段集合与“无泄密字段”；
2. 到件回条（witness）/收稿承诺（clerk）/首页三者一致；
3. 首页与**最初公开页**逐字段一致（`--page`，防换页）；
4. 名册公布的承诺 = 首页承诺；授权引用的名册整件哈希一致、持票人一致、不早于发榜；
5. 释放正文的 SHA-256 = 揭示件摘要；摘要+随机数**复算**出首页承诺；
6. 释放载体整件 SHA-256 = 柜内见证的载体哈希；
7. 用揭示件里的载体密钥**解密**释放载体，必须等于释放正文。

## 四个指定反例（均应失败）

| 情形 | 期望失败点 | 原因 |
|---|---|---|
| 只找到字节相同的“备印稿”，但**没有揭示件** | `opening` | 没有随机数就无法把字节绑回旧承诺 |
| 有正确揭示件，但**没找回当时封存的载体** | `carrier-witness` | 整件载体曾被见证；另封一份不会自动补出该次封存 |
| 在存证处用**第二稿重新封存**，却仍发第一稿专属启封件 | `carrier-witness` | 新载体哈希 ≠ 当年见证的载体哈希 |
| 直接交**第二稿字节 + 第一稿揭示件** | `opening` | 字节摘要 ≠ 揭示件摘要 |
| 发榜包里**换了公开页**（即使签名有效），与最初首页不符 | `public-page` | `--page` 逐字段比对最初公开页 |

> “若靠公开承诺校验，必须交能把备印稿绑定到旧承诺的材料；若当年对整件封存载体作过见证，仍须找回该载体。”

## 保留、停用与公开证据的开放时机

`cabinet/private/sealed/retention-policy.json` 规定馆内保留：主载体、载体副本、vault-beta 密钥；
并规定 vault-alpha 停用时从 `vault-alpha-replica/carriers` 恢复，字节不变、公开页与承诺不变。
**保管费按占用计**：`occupancy.json` 逐副本计字节，仅密文模式不保存明文副本（计 0 字节），因此更省。

`custody-ops-record.json` 实际记录**两次取阅与一次切换**：

1. 收稿员从主库取载体（记录哈希）；
2. vault-alpha 停用，改由副本库供件；
3. 开封处第二次取阅，哈希与第一次相同（两次取阅同字节）。

`review-week-ledger.json` 记录复审周内登记、治理、收稿三处先后领件、一次保管单元暂停，
以及“按制度可读的备份仍存在、三次领件字节一致”。

## 一键复现

```bash
./coop build            # 重建含 sealed 的全部交付物
python3 scripts/sealed_review.py   # 9 项外部复核（正例 4 / 反例 5）
./run_demo.sh           # 全部：旧路径 11 + 序列 5 + sealed 9
```

外部复核报告：`reviews/SEALED_REVIEW.md`、`reviews/sealed-review-summary.json`。
独立性审计：`sealed/indistinguishability-audit.json`；私库分离审计：`sealed/vault-separation-audit.json`。
