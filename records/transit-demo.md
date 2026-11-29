# 跨馆通行单：权限承认、共同票、逐段声明与最后一站交付

本记录由 `scripts/transit_demo.py` 实际执行 CLI 生成。三个分馆使用相同的获批组件，但运行代次与权限词表不同；所有“可承认用途”都由真实开机状态和现行词表推出，不是凭单据自述。签名件保存在 `records/artifacts/transit/`，可供相邻机构用登记簿独立核验。

## 自动核对点

- ✅ 初态路径可委托交集仅为当面读档
- ✅ 乙可承认交获准副本但非全路径交集
- ✅ 预查未创建任何安装单
- ✅ 承认件：交获准副本在该路径不受支持
- ✅ 承认件：当面读档在该路径受支持
- ✅ 承认件可被独立核验（签名与重算范围一致）
- ✅ Route A 确实交出一份有声文件
- ✅ Route B 交出另一份文件并留办理回单
- ✅ 两路普通共同票订单均已完成办理回单
- ✅ 合规链首次交付成功
- ✅ 失效后的请求被拒且指明哪一段未成立
- ✅ 恢复合规链后可再次交付
- ✅ 撤丙委托后丙拒领，指明委托失效
- ✅ 真实地板将第 5 代证据归类为许可已失效
- ✅ 尚不可兑现的乙请求被冻结，无争议现场播放单先兑现
- ✅ 及时到达的确认证据留住乙承诺
- ✅ 无争议现场播放单被明确结算而非静默丢弃
- ✅ 许可已失效的交付请求不可兑现
- ✅ 明确无争议的现场播放单仍可兑现
- ✅ 两路均待核时不交出同一件

## 实际命令与输出

### 建立同一起点：甲机第六代已试启一次未烧桥；乙、丙运行第五代

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/transit-main/controller-state.json
```

### 甲馆：旧词表只许当面读档

`$ python3 -m museum_update --state-dir <state> transit-vocab M1`

```text
M1 词表=old-read-only（epoch 0）用途=['read-in-person']
```

### 乙馆：旧词表当面读档 + 交获准副本

`$ python3 -m museum_update --state-dir <state> transit-vocab M2`

```text
M2 词表=old-read-hand（epoch 0）用途=['hand-approved-copy', 'read-in-person']
```

### 丙馆：新词表当面读档 + 现场播放

`$ python3 -m museum_update --state-dir <state> transit-vocab M3`

```text
M3 词表=new-read-play（epoch 0）用途=['play-on-site', 'read-in-person']
```

### 甲、乙可不下单先查路径的可委托范围（不建单、不留订单）

`$ python3 -m museum_update --state-dir <state> transit-scope --route 甲,乙,丙 --json`

```text
{
  "delegable_labels": [
    "当面读档"
  ],
  "delegable_scope": [
    "read-in-person"
  ],
  "legs": [
    {
      "branch": "甲",
      "generation": 6,
      "machine": "M1",
      "name": "甲馆",
      "observation": "运行第 6 代，词表 old-read-only（epoch 0）",
      "recognizable_labels": [
        "当面读档"
      ],
      "recognizable_uses": [
        "read-in-person"
      ],
      "role": "出借馆",
      "running": true,
      "vocabulary": "old-read-only",
      "vocabulary_epoch": 0
    },
    {
      "branch": "乙",
      "generation": 5,
      "machine": "M2",
      "name": "乙馆",
      "observation": "运行第 5 代，词表 old-read-hand（epoch 0）",
      "recognizable_labels": [
        "把获准副本交给指定客户",
        "当面读档"
      ],
      "recognizable_uses": [
        "hand-approved-copy",
        "read-in-person"
      ],
      "role": "中转馆",
      "running": true,
      "vocabulary": "old-read-hand",
      "vocabulary_epoch": 0
    },
    {
      "branch": "丙",
      "generation": 5,
      "machine": "M3",
      "name": "丙馆",
      "observation": "运行第 5 代，词表 new-read-play（epoch 0）",
      "recognizable_labels": [
        "现场播放",
        "当面读档"
      ],
      "recognizable_uses": [
        "play-on-site",
        "read-in-person"
      ],
      "role": "最后一站",
      "running": true,
      "vocabulary": "new-read-play",
      "vocabulary_epoch": 0
    }
  ],
  "note": "不建单、不留订单；仅报告各段可承认用途和路径可委托的交集。",
  "order": [
    "甲",
    "乙",
    "丙"
  ],
  "per_leg_union": [
    "hand-approved-copy",
    "play-on-site",
    "read-in-person"
  ],
  "schema": "museum-path-scope/v1",
  "scope_digest": "sha256:9fcd41621ef4d833b5cf41b93a1019aca8fa84f33119466bae1e7482244262d6"
}
```

### 发布各馆词表与验证密钥登记簿，供相邻机构离线核验

`$ python3 -m museum_update --state-dir <state> transit-registry --out /workspace/records/artifacts/transit/registry.json`

```text
- 甲 M1: 词表=old-read-only epoch=0 用途=['read-in-person'] 指纹=sha256:67a8c89d2…
- 乙 M2: 词表=old-read-hand epoch=0 用途=['hand-approved-copy', 'read-in-person'] 指纹=sha256:5884f4054…
- 丙 M3: 词表=new-read-play epoch=0 用途=['play-on-site', 'read-in-person'] 指纹=sha256:60f47de17…
已导出登记簿: /workspace/records/artifacts/transit/registry.json
```

### 按真实开机状态签出承认件：申请用途为交获准副本

`$ python3 -m museum_update --state-dir <state> transit-recognize --request REQ-HAND --purpose hand-approved-copy --out /workspace/records/artifacts/transit/recognition-hand.json`

```text
已签出承认件 REQ-HAND，可委托=['read-in-person']，该用途支持=False
写出: /workspace/records/artifacts/transit/recognition-hand.json
```

### 同一路径签出承认件：申请用途为当面读档

`$ python3 -m museum_update --state-dir <state> transit-recognize --request REQ-READ --purpose read-in-person --out /workspace/records/artifacts/transit/recognition-read.json`

```text
已签出承认件 REQ-READ，可委托=['read-in-person']，该用途支持=True
写出: /workspace/records/artifacts/transit/recognition-read.json
```

### 相邻机构仅用导出的登记簿独立核验承认件

`$ python3 -m museum_update --state-dir <state> transit-verify /workspace/records/artifacts/transit/recognition-hand.json --registry /workspace/records/artifacts/transit/registry.json --json`

```text
{
  "ok": true,
  "problems": [],
  "purpose": "hand-approved-copy",
  "purpose_supported": false,
  "recomputed_delegable_scope": [
    "read-in-person"
  ]
}
```

### 建立同一起点：甲机第六代已试启一次未烧桥；乙、丙运行第五代

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/transit-routes/controller-state.json
```

### 为演示当日新用途，甲馆获批词表扩到交获准副本

`$ python3 -m museum_update --state-dir <state> transit-vocab M1 new-read-hand`

```text
✅ M1 词表设为 new-read-hand（epoch 1，用途 ['read-in-person', 'hand-approved-copy']）
```

### 丙馆窗口词表也涵盖交获准副本

`$ python3 -m museum_update --state-dir <state> transit-vocab M3 new-read-hand`

```text
✅ M3 词表设为 new-read-hand（epoch 1，用途 ['read-in-person', 'hand-approved-copy']）
```

### 重发登记簿

`$ python3 -m museum_update --state-dir <state> transit-registry`

```text
- 甲 M1: 词表=new-read-hand epoch=1 用途=['hand-approved-copy', 'read-in-person'] 指纹=sha256:fa9b858dc…
- 乙 M2: 词表=old-read-hand epoch=0 用途=['hand-approved-copy', 'read-in-person'] 指纹=sha256:f428f05fd…
- 丙 M3: 词表=new-read-hand epoch=1 用途=['hand-approved-copy', 'read-in-person'] 指纹=sha256:9f2845caf…
```

### Route A：三馆提前各核签一张最窄共同票，冻结当面读档

`$ python3 -m museum_update --state-dir <state> transit-ticket --ticket JT-A --purpose read-in-person --out /workspace/records/artifacts/transit/ticket-A.json`

```text
✅ 共同票 JT-A 已三方签核，冻结用途=read-in-person 版本=V-07E451
   签票时范围=['hand-approved-copy', 'read-in-person'] 范围摘要=sha256:7caa269875f1a9baa…
   写出: /workspace/records/artifacts/transit/ticket-A.json
```

### Route A：乙中转现场席离线，但批准版本经守班人确认未变；凭预签共同票离线交付文件

`$ python3 -m museum_update --state-dir <state> transit-deliver --delivery DL-A --request REQ-A --purpose read-in-person --via joint-ticket --ticket JT-A --ticket-version V-07E451 --copy-serial AUDIO-A`

```text
✅ 丙已出有声文件，交付给 designated-customer（用途 当面读档）
```

### Route B：甲 现场席按现行词表逐段核明并转出受限声明

`$ python3 -m museum_update --state-dir <state> transit-leg-declare --request REQ-B --branch 甲 --purpose hand-approved-copy --index 0`

```text
✅ 甲 已出具受限声明（支持=True，用途=['hand-approved-copy', 'read-in-person']）
```

### Route B：乙 现场席按现行词表逐段核明并转出受限声明

`$ python3 -m museum_update --state-dir <state> transit-leg-declare --request REQ-B --branch 乙 --purpose hand-approved-copy --index 1`

```text
✅ 乙 已出具受限声明（支持=True，用途=['hand-approved-copy', 'read-in-person']）
```

### Route B：丙 现场席按现行词表逐段核明并转出受限声明

`$ python3 -m museum_update --state-dir <state> transit-leg-declare --request REQ-B --branch 丙 --purpose hand-approved-copy --index 2`

```text
✅ 丙 已出具受限声明（支持=True，用途=['hand-approved-copy', 'read-in-person']）
```

### 反例：乙中转现场席离线时不能临时出该段声明

`$ python3 -m museum_update --state-dir <state> transit-leg-declare --request REQ-B --branch 乙 --purpose hand-approved-copy --index 1 --offline`

```text
错误: 乙 中转现场席离线，不能临时出该段声明
```

### 登记 甲 对客户 CUST-9 的委托

`$ python3 -m museum_update --state-dir <state> transit-delegation --branch 甲 --customer CUST-9`

```text
甲 对客户 CUST-9 的委托 active=True 范围=['hand-approved-copy']
```

### 登记 乙 对客户 CUST-9 的委托

`$ python3 -m museum_update --state-dir <state> transit-delegation --branch 乙 --customer CUST-9`

```text
乙 对客户 CUST-9 的委托 active=True 范围=['hand-approved-copy']
```

### 登记 丙 对客户 CUST-9 的委托

`$ python3 -m museum_update --state-dir <state> transit-delegation --branch 丙 --customer CUST-9`

```text
丙 对客户 CUST-9 的委托 active=True 范围=['hand-approved-copy']
```

### Route B：三馆可达且逐段已授权，丙核完真实链交件

`$ python3 -m museum_update --state-dir <state> transit-deliver --delivery DL-B --request REQ-B --purpose hand-approved-copy --via leg-declarations --customer CUST-9 --copy-serial AUDIO-B`

```text
✅ 丙已出有声文件，交付给 CUST-9（用途 把获准副本交给指定客户）
```

### 当日另有一张各方可达、已授权益的普通共同票

`$ python3 -m museum_update --state-dir <state> transit-ticket --ticket JT-ORD --purpose read-in-person --out /workspace/records/artifacts/transit/ticket-ordinary.json`

```text
✅ 共同票 JT-ORD 已三方签核，冻结用途=read-in-person 版本=V-484923
   签票时范围=['hand-approved-copy', 'read-in-person'] 范围摘要=sha256:7caa269875f1a9baa…
   写出: /workspace/records/artifacts/transit/ticket-ordinary.json
```

### 普通共同票应办：DL-A2 凭当日共同签票交付

`$ python3 -m museum_update --state-dir <state> transit-deliver --delivery DL-A2 --request REQ-A2 --purpose read-in-person --via joint-ticket --ticket JT-ORD --ticket-version V-484923`

```text
✅ 丙已出有声文件，交付给 designated-customer（用途 当面读档）
```

### 普通共同票应办：DL-B2 凭当日共同签票交付

`$ python3 -m museum_update --state-dir <state> transit-deliver --delivery DL-B2 --request REQ-B2 --purpose read-in-person --via joint-ticket --ticket JT-ORD --ticket-version V-484923`

```text
✅ 丙已出有声文件，交付给 designated-customer（用途 当面读档）
```

### 建立同一起点：甲机第六代已试启一次未烧桥；乙、丙运行第五代

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/transit-main/controller-state.json
```

### M1 词表扩到可交获准副本，使该用途可作交付目的

`$ python3 -m museum_update --state-dir <state> transit-vocab M1 new-read-hand`

```text
✅ M1 词表设为 new-read-hand（epoch 1，用途 ['read-in-person', 'hand-approved-copy']）
```

### M3 词表扩到可交获准副本，使该用途可作交付目的

`$ python3 -m museum_update --state-dir <state> transit-vocab M3 new-read-hand`

```text
✅ M3 词表设为 new-read-hand（epoch 1，用途 ['read-in-person', 'hand-approved-copy']）
```

### 登记 甲 对 CUST-7 的委托

`$ python3 -m museum_update --state-dir <state> transit-delegation --branch 甲 --customer CUST-7`

```text
甲 对客户 CUST-7 的委托 active=True 范围=['hand-approved-copy']
```

### 登记 乙 对 CUST-7 的委托

`$ python3 -m museum_update --state-dir <state> transit-delegation --branch 乙 --customer CUST-7`

```text
乙 对客户 CUST-7 的委托 active=True 范围=['hand-approved-copy']
```

### 登记 丙 对 CUST-7 的委托

`$ python3 -m museum_update --state-dir <state> transit-delegation --branch 丙 --customer CUST-7`

```text
丙 对客户 CUST-7 的委托 active=True 范围=['hand-approved-copy']
```

### 重发登记簿

`$ python3 -m museum_update --state-dir <state> transit-registry`

```text
- 甲 M1: 词表=new-read-hand epoch=1 用途=['hand-approved-copy', 'read-in-person'] 指纹=sha256:4345d7a18…
- 乙 M2: 词表=old-read-hand epoch=0 用途=['hand-approved-copy', 'read-in-person'] 指纹=sha256:6627e7fc4…
- 丙 M3: 词表=new-read-hand epoch=1 用途=['hand-approved-copy', 'read-in-person'] 指纹=sha256:7453488bd…
```

### 新请求起点：三方签好交获准副本的共同票

`$ python3 -m museum_update --state-dir <state> transit-ticket --ticket JT-H --purpose hand-approved-copy --out /workspace/records/artifacts/transit/ticket-H.json`

```text
✅ 共同票 JT-H 已三方签核，冻结用途=hand-approved-copy 版本=V-69345C
   签票时范围=['hand-approved-copy', 'read-in-person'] 范围摘要=sha256:7caa269875f1a9baa…
   写出: /workspace/records/artifacts/transit/ticket-H.json
```

### 合规链：交付成功

`$ python3 -m museum_update --state-dir <state> transit-deliver --delivery DL-H0 --request REQ-H0 --purpose hand-approved-copy --via joint-ticket --ticket JT-H --ticket-version V-69345C --customer CUST-7 --copy-serial AUDIO-H0`

```text
✅ 丙已出有声文件，交付给 CUST-7（用途 把获准副本交给指定客户）
```

### 只改乙回退后可承认的用途（旧代仅准现场播放），使旧共同票版本条件失效

`$ python3 -m museum_update --state-dir <state> transit-vocab M2 old-play-only`

```text
✅ M2 词表设为 old-play-only（epoch 1，用途 ['play-on-site']）
```

### 丙重核不能沿用原交付权：版本条件不成立，出拒领回单

`$ python3 -m museum_update --state-dir <state> transit-deliver --delivery DL-H1 --request REQ-H1 --purpose hand-approved-copy --via joint-ticket --ticket JT-H --ticket-version V-69345C --customer CUST-7 --copy-serial AUDIO-H1`

```text
⛔ 丙给拒领回单 DL-H1：
   - 用途 hand-approved-copy 不在当前路径可委托范围 []
   - 乙 当前不能承认用途 hand-approved-copy
   - 路径词表/代次已变，票面冻结的适用范围不再成立（版本条件失效）
```

### 乙恢复原用途；旧共同票仍因 epoch 改变不能复用

`$ python3 -m museum_update --state-dir <state> transit-vocab M2 old-read-hand`

```text
✅ M2 词表设为 old-read-hand（epoch 2，用途 ['read-in-person', 'hand-approved-copy']）
```

### 恢复到合规链：必须重新三方签票，不能沿用原票

`$ python3 -m museum_update --state-dir <state> transit-ticket --ticket JT-H2 --purpose hand-approved-copy --out /workspace/records/artifacts/transit/ticket-H2.json`

```text
✅ 共同票 JT-H2 已三方签核，冻结用途=hand-approved-copy 版本=V-094DB8
   签票时范围=['hand-approved-copy', 'read-in-person'] 范围摘要=sha256:9c2d2412c5022288f…
   写出: /workspace/records/artifacts/transit/ticket-H2.json
```

### 合规链恢复后，重签共同票可交付

`$ python3 -m museum_update --state-dir <state> transit-deliver --delivery DL-H2 --request REQ-H2 --purpose hand-approved-copy --via joint-ticket --ticket JT-H2 --ticket-version V-094DB8 --customer CUST-7 --copy-serial AUDIO-H2`

```text
✅ 丙已出有声文件，交付给 CUST-7（用途 把获准副本交给指定客户）
```

### 只撤丙地持单人的委托

`$ python3 -m museum_update --state-dir <state> transit-delegation --branch 丙 --customer CUST-7 --revoke`

```text
丙 对客户 CUST-7 的委托 active=False 范围=['hand-approved-copy']
```

### 仅撤丙委托后仍不能拿件，出拒领回单

`$ python3 -m museum_update --state-dir <state> transit-deliver --delivery DL-H3 --request REQ-H3 --purpose hand-approved-copy --via joint-ticket --ticket JT-H2 --ticket-version V-094DB8 --customer CUST-7 --copy-serial AUDIO-H3`

```text
⛔ 丙给拒领回单 DL-H3：
   - 丙 的客户委托不在有效状态
```

### 保存已签件与最终交付的独立记录，可回查转出范围及哪一段未成立

`$ python3 -m museum_update --state-dir <state> transit-audit --out /workspace/records/artifacts/transit/audit-main.md`

```text
# 跨馆通行单权限承认与交付记录

## 各馆词表与真实运行

- 甲馆 M1: 第 6 代, 词表=new-read-hand(epoch 1), 运行=True, 可承认=['hand-approved-copy', 'read-in-person']
- 乙馆 M2: 第 5 代, 词表=old-read-hand(epoch 2), 运行=True, 可承认=['hand-approved-copy', 'read-in-person']
- 丙馆 M3: 第 5 代, 词表=new-read-hand(epoch 1), 运行=True, 可承认=['hand-approved-copy', 'read-in-person']

## 共同票
- JT-H: 用途=hand-approved-copy 版本=V-69345C 签票时范围=['hand-approved-copy', 'read-in-person']
- JT-H2: 用途=hand-approved-copy 版本=V-094DB8 签票时范围=['hand-approved-copy', 'read-in-person']

## 承认件

## 交付/拒领回单
- DL-H0 [delivered]: 用途=hand-approved-copy 问题=[]
- DL-H1 [refused]: 用途=hand-approved-copy 问题=['用途 hand-approved-copy 不在当前路径可委托范围 []', '乙 当前不能承认用途 hand-approved-copy', '路径词表/代次已变，票面冻结的适用范围不再成立（版本条件失效）']
- DL-H2 [delivered]: 用途=hand-approved-copy 问题=[]
- DL-H3 [refused]: 用途=hand-approved-copy 问题=['丙 的客户委托不在有效状态']

## 副本交错

## 审计时间线
- #1 [vocabulary_changed] 甲馆 词表改为 new-read-hand（epoch 1）。
- #2 [vocabulary_changed] 丙馆 词表改为 new-read-hand（epoch 1）。
- #3 [delegation_updated] 甲 对客户 CUST-7 的委托已设 active=True。
- #4 [delegation_updated] 乙 对客户 CUST-7 的委托已设 active=True。
- #5 [delegation_updated] 丙 对客户 CUST-7 的委托已设 active=True。
- #6 [registry_published] 已发布各馆词表与验证密钥登记簿。
- #7 [joint_ticket_signed] 三方共同签核共同票 JT-H，冻结用途 hand-approved-copy，版本 V-69345C。
- #8 [escrow_stocked] 丙地托管唯一副本 AUDIO-H0（交付槽 DL-H0）。
- #9 [delivery_released] 丙核完真实链，交付有声副本给 CUST-7（用途 hand-approved-copy）。
- #10 [vocabulary_changed] 乙馆 词表改为 old-play-only（epoch 1）。
- #11 [escrow_stocked] 丙地托管唯一副本 AUDIO-H1（交付槽 DL-H1）。
- #12 [delivery_refused] 丙重核未通过，为请求 REQ-H1 出拒领回单。
- #13 [vocabulary_changed] 乙馆 词表改为 old-read-hand（epoch 2）。
- #14 [joint_ticket_signed] 三方共同签核共同票 JT-H2，冻结用途 hand-approved-copy，版本 V-094DB8。
- #15 [escrow_stocked] 丙地托管唯一副本 AUDIO-H2（交付槽 DL-H2）。
- #16 [delivery_released] 丙核完真实链，交付有声副本给 CUST-7（用途 hand-approved-copy）。
- #17 [delegation_updated] 丙 对客户 CUST-7 的委托已设 active=False。
- #18 [escrow_stocked] 丙地托管唯一副本 AUDIO-H3（交付槽 DL-H3）。
- #19 [delivery_refused] 丙重核未通过，为请求 REQ-H3 出拒领回单。

已写出: /workspace/records/artifacts/transit/audit-main.md
```

### 建立同一起点：甲机第六代已试启一次未烧桥；乙、丙运行第五代

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/transit-contest/controller-state.json
```

### 用真实控制器把甲机最低可启动代次提到 6（烧桥），作为回退地板

`$ python3 -m museum_update --state-dir <state> commit M1 --accept-early-risk --by guard-luo --reason 把甲机最低代次提到 6，模拟回退后旧代许可失效的地板`

```text
🔥 M1 已作出不可逆承诺，最低代次=6。
# M1（甲机 / JIA-0001）

- 当前状态: **第六代已永久承诺；最低代次已提高，不能回第五代** (`gen6_committed`)
- 解释: M1 最终运行第 6 代；回旧版的桥已烧，最低代次=6。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 6（单调上升）；回旧版桥: 已烧毁/不可逆
- 第 5 代在当前班点是否还能启动: 否
- 连续合格自检: 1
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无
- 不可逆承诺记录:
  - 班0 由 guard-luo 执行；5→6；理由: 把甲机最低代次提到 6，模拟回退后旧代许可失效的地板

## 历次试启动/恢复回执
- R-M1-0001 班0 b槽 第6代 trial=pass (sig e3ae90e7dfc2…)；起点前已见到的甲机第一次试启合格回执

## 班次时间线
- 班0 #2 [trial_pass] 甲机第六代第一次试启自检通过，已登记接班；回旧版的桥仍在。
- 班0 #3 [bridge_burned] 不可逆承诺：最低可启动代次 5→6；此后第 5 代启动会被拒绝。
```

### 守点离线时，凭真实最低代次 6 辨别申报第 5 代的证据已不可兑现（许可已失效）

`$ python3 -m museum_update --state-dir <state> transit-classify --service 乙-承诺 --arrived evidence-received --generation 5 --branch 甲`

```text
乙-承诺 按真实地板归类为 permission-expired（申报代次 5）
```

### 乙刚承认交件但确认回单在路上；丙另收一张无争议现场播放单；只有一份副本

`$ python3 -m museum_update --state-dir <state> transit-contest --copy AUDIO-ONLY-1 --claim 乙-承诺:copy-handover:pending:1 --claim 丙-来客:on-site-play:pending:0 --onsite 丙-来客`

```text
副本 AUDIO-ONLY-1: released  交付给=丙-来客
   - 冻结 乙-承诺：尚不可兑现（确认回单仍在途中）
   - 现场结算 {'service': '丙-来客', 'outcome': 'delivered'}
```

### 乙的确认证据及时到达：足以留住原承诺，后来客按现场播放结算而不重复交件

`$ python3 -m museum_update --state-dir <state> transit-contest --copy AUDIO-ONLY-2 --claim 乙-承诺:copy-handover:evidence-received:1 --claim 丙-来客:on-site-play:pending:0 --onsite 丙-来客`

```text
副本 AUDIO-ONLY-2: released  交付给=乙-承诺
   - 现场结算 {'service': '丙-来客', 'outcome': 'settled-play-without-copy', 'note': '无争议现场播放单：唯一副本已交他方，按现场播放结算，不重复交出同一件。'}
```

### 乙回退到仅准现场播放旧代，原交付许可已失效；后来客现场播放单可领

`$ python3 -m museum_update --state-dir <state> transit-contest --copy AUDIO-ONLY-3 --claim 乙-承诺:copy-handover:permission-expired:5 --claim 丙-来客:on-site-play:pending:0 --onsite 丙-来客`

```text
副本 AUDIO-ONLY-3: released  交付给=丙-来客
   - 冻结 乙-承诺：许可已失效
   - 现场结算 {'service': '丙-来客', 'outcome': 'delivered'}
```

### 两路确认都未到：都不能凭两边重开各自交出同一件，副本冻结待核

`$ python3 -m museum_update --state-dir <state> transit-contest --copy AUDIO-ONLY-4 --claim 乙-承诺:copy-handover:pending:1 --claim 丙-来客:copy-handover:pending:2`

```text
副本 AUDIO-ONLY-4: frozen-pending  交付给=None
   - 冻结 乙-承诺：尚不可兑现（确认回单仍在途中）
   - 冻结 丙-来客：尚不可兑现（确认回单仍在途中）
```

### 保存两份服务同一组往返消息与回退的判定记录

`$ python3 -m museum_update --state-dir <state> transit-audit --out /workspace/records/artifacts/transit/audit-contest.md`

```text
# 跨馆通行单权限承认与交付记录

## 各馆词表与真实运行

- 甲馆 M1: 第 6 代, 词表=old-read-only(epoch 0), 运行=True, 可承认=['read-in-person']
- 乙馆 M2: 第 5 代, 词表=old-read-hand(epoch 0), 运行=True, 可承认=['hand-approved-copy', 'read-in-person']
- 丙馆 M3: 第 5 代, 词表=new-read-play(epoch 0), 运行=True, 可承认=['play-on-site', 'read-in-person']

## 共同票

## 承认件

## 交付/拒领回单

## 副本交错
- AUDIO-ONLY-1: released 交付给=丙-来客 冻结=[{'reason': '尚不可兑现（确认回单仍在途中）', 'service': '乙-承诺'}]
- AUDIO-ONLY-2: released 交付给=乙-承诺 冻结=[]
- AUDIO-ONLY-3: released 交付给=丙-来客 冻结=[{'reason': '许可已失效', 'service': '乙-承诺'}]
- AUDIO-ONLY-4: frozen-pending 交付给=None 冻结=[{'reason': '尚不可兑现（确认回单仍在途中）', 'service': '乙-承诺'}, {'reason': '尚不可兑现（确认回单仍在途中）', 'service': '丙-来客'}]

## 审计时间线
- #1 [contest_released] 唯一副本 AUDIO-ONLY-1 交付给 丙-来客；其余请求进入待核或现场播放结算。
- #2 [contest_released] 唯一副本 AUDIO-ONLY-2 交付给 乙-承诺；其余请求进入待核或现场播放结算。
- #3 [contest_released] 唯一副本 AUDIO-ONLY-3 交付给 丙-来客；其余请求进入待核或现场播放结算。
- #4 [contest_frozen] 唯一副本 AUDIO-ONLY-4 暂冻结待核。

已写出: /workspace/records/artifacts/transit/audit-contest.md
```
