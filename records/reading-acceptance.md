# 验收演示：从现役槽到词表的朗读能力证明与逐段交付

本记录由 `scripts/reading_acceptance.py` 实际执行生成，状态全部来自 CLI 与持久 JSON。两个展点共用同一份每班唯一现场读音复核名额。

## 自动核对点

- ✅ 第六代自检成功不能代替词表证明：a 槽第五代无词表字节即无法证明
- ✅ 普通卡正单能听到已交付段的声音
- ✅ 第二次借用名额被拒
- ✅ 已现场复核的特制段可保住，但其整套依赖仍标记为不完整
- ✅ A 的备用读音段成套依赖不完整而挂起
- ✅ B 的标准段在名额用尽后仍凭兼容证明交付
- ✅ 输出更换后不能再借已用名额
- ✅ 输出更换后同一段转为 pending（输出已变，旧凭据失效）
- ✅ 重新发卡产生新卡且旧卡保留
- ✅ 完整范围可听已交付段
- ✅ 收窄范围后同一段声音被隐去（不泄露）
- ✅ 已交付凭据可对应到现役槽真实词表字节

## 实际命令与输出

### 建立同一起点（甲机 b 槽已是第六代）

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/reading-acceptance/controller-state.json
```

### 从现役 b 槽自身字节独立证明词表能力

`$ python3 -m museum_update --state-dir <state> prove M1`

```text
🔎 M1 b 槽能力证明（独立于开机回执）
   整套摘要=sha256:a88188a5728fa79d33f71c2aa4e7cb4c4fdd4aef5a4b806cfb9e792acce93517
   [standard] class=standard complete=True digest=sha256:b1241d357da0eb1a0… 段=SEG-ARCHIVE, SEG-CLOSING, SEG-WELCOME
   [custom] class=custom_special complete=False digest=sha256:5c6ddaa53687319b7… 段=SEG-PLACE-ALT, SEG-PLACE-OLD
```

### 发卡窗按值守/领用人/用途签出可兑现服务

`$ python3 -m museum_update --state-dir <state> issue-card M1 --holder 普通读者-甲 --purpose 标准朗读 --duty 值守-林`

```text
🎫 已发卡 CARD-M1-0001：领用人=普通读者-甲 用途=标准朗读 值守=值守-林 绑定=M1/b 槽
   可交付段：custom_special:SEG-PLACE-OLD, standard:SEG-ARCHIVE, standard:SEG-CLOSING, standard:SEG-WELCOME
```

### 普通卡借用本班唯一现场复核，实际听到标准段

`$ python3 -m museum_update --state-dir <state> live-recheck CARD-M1-0001 standard:SEG-WELCOME --witness 评校-吴`

```text
👂 评校-吴 现场复核通过：CARD-M1-0001 的 standard:SEG-WELCOME （standard，输出=sha256:19747072b…）
   朗读内容：欢迎使用本馆无障碍阅览服务。
```

### 同类标准段凭词表兼容证明交付（输出未变、依赖完整）

`$ python3 -m museum_update --state-dir <state> deliver CARD-M1-0001 standard:SEG-CLOSING`

```text
📖 CARD-M1-0001 的 standard:SEG-CLOSING: delivered（凭据=compatibility-proof）
   朗读内容：本馆每日下午五点闭馆，请预留借阅时间。
```

### 普通卡授权者走正单读卡：实际听到已交付段的声音

`$ python3 -m museum_update --state-dir <state> slip CARD-M1-0001 --json`

```text
{
  "card_id": "CARD-M1-0001",
  "holder": "普通读者-甲",
  "reader_scope": [
    "all"
  ],
  "segments": {
    "custom_special:SEG-PLACE-OLD": {
      "audio": null,
      "state": "undelivered"
    },
    "standard:SEG-ARCHIVE": {
      "audio": null,
      "state": "undelivered"
    },
    "standard:SEG-CLOSING": {
      "audio": "本馆每日下午五点闭馆，请预留借阅时间。",
      "state": "delivered"
    },
    "standard:SEG-WELCOME": {
      "audio": "欢迎使用本馆无障碍阅览服务。",
      "state": "delivered"
    }
  }
}
```

### 同一班第二次借用现场复核必须失败（两地共用一份）

`$ python3 -m museum_update --state-dir <state> live-recheck CARD-M1-0001 standard:SEG-ARCHIVE --witness 评校-吴`

```text
错误: 第 0 班的现场读音复核名额已被借用（两地共用一份）；不能借用已经用过的名额
```

### 展点 A：特制词表两段（旧读音 + 未读备用读音）

`$ python3 -m museum_update --state-dir <state> issue-card M1 --holder 展点A读者 --purpose 特制地名 --duty 值守-林 --segments custom_special:SEG-PLACE-OLD,custom_special:SEG-PLACE-ALT`

```text
🎫 已发卡 CARD-M1-0002：领用人=展点A读者 用途=特制地名 值守=值守-林 绑定=M1/b 槽
   可交付段：custom_special:SEG-PLACE-OLD, custom_special:SEG-PLACE-ALT
```

### 展点 B：已证明标准词库段

`$ python3 -m museum_update --state-dir <state> issue-card M1 --holder 展点B读者 --purpose 标准词库 --duty 值守-陈 --segments standard:SEG-ARCHIVE`

```text
🎫 已发卡 CARD-M1-0003：领用人=展点B读者 用途=标准词库 值守=值守-陈 绑定=M1/b 槽
   可交付段：standard:SEG-ARCHIVE
```

### 进入第 1 班，恢复一次复核名额

`$ python3 -m museum_update --state-dir <state> advance-shift --by 1`

```text
🕘 已前进到第 1 班。
馆内终端本地更新控制器
逻辑班点: 第 1 班 / 统一停用点: 第 3 班 / 剩余班数: 2

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### 待移交卡第一次办理：现场评校者确认特制地名实际读对（占用本班唯一名额）

`$ python3 -m museum_update --state-dir <state> live-recheck CARD-M1-0002 custom_special:SEG-PLACE-OLD --witness 评校-周 --heard 旧读音特制地名：漷县（huǒ xiàn）。`

```text
👂 评校-周 现场复核通过：CARD-M1-0002 的 custom_special:SEG-PLACE-OLD （custom_special，输出=sha256:19747072b…）
   朗读内容：旧读音特制地名：漷县（huǒ xiàn）。
```

### 同一特制词表的未读条目：点名缺证并挂起，不因已读一段被担保

`$ python3 -m museum_update --state-dir <state> deliver CARD-M1-0002 custom_special:SEG-PLACE-ALT`

```text
📖 CARD-M1-0002 的 custom_special:SEG-PLACE-ALT: pending（凭据=pending）
   挂起原因：特制段缺少本段现场复核；词表整套依赖不完整
```

### 同一张待移交卡第二次办理：名额已借给第一次，标准段凭兼容证明交付，不再借名额

`$ python3 -m museum_update --state-dir <state> deliver CARD-M1-0003 standard:SEG-ARCHIVE`

```text
📖 CARD-M1-0003 的 standard:SEG-ARCHIVE: delivered（凭据=compatibility-proof）
   朗读内容：档案室位于二层东侧，可乘无障碍电梯抵达。
```

### 后续更换输出部件：同一标准词表在当前现场开始读错同一段

`$ python3 -m museum_update --state-dir <state> set-output M1 sha256:swapped-output-device-2026`

```text
🔧 M1 输出装置摘要已改为 sha256:swapped-output-de…；旧标准评校不再自动有效。
```

### 同一张卡再办同一段：旧标准凭据不得沿用，转为待复核

`$ python3 -m museum_update --state-dir <state> deliver CARD-M1-0003 standard:SEG-ARCHIVE`

```text
📖 CARD-M1-0003 的 standard:SEG-ARCHIVE: pending（凭据=pending）
   挂起原因：输出装置已变更，旧评校失效
```

### 已经用过的名额不能再借

`$ python3 -m museum_update --state-dir <state> live-recheck CARD-M1-0003 standard:SEG-ARCHIVE --witness 评校-周`

```text
错误: 第 1 班的现场读音复核名额已被借用（两地共用一份）；不能借用已经用过的名额
```

### 在现役槽重新发卡；旧卡保留原槽绑定，不自动覆盖

`$ python3 -m museum_update --state-dir <state> reissue-card CARD-M1-0003 --duty 值守-陈 --reason 输出更换后需重新证明`

```text
🆕 已重新发卡 CARD-M1-0004（源自 CARD-M1-0003），段初始为待复核；旧卡保留原槽绑定。
```

### 展点 B 旧卡：逐段交付/待复核/重新发卡记录

`$ python3 -m museum_update --state-dir <state> card CARD-M1-0003`

```text
# 阅览卡 CARD-M1-0003
- 领用人=展点B读者 用途=标准词库 值守=值守-陈
- 绑定槽=M1/b 整套摘要=sha256:a88188a5728fa79d3…
- 可借复核状态：本班剩余 0 次
  - standard:SEG-ARCHIVE: pending（pending） 缺：输出装置已变更，旧评校失效
```

### 展点 B 新卡：段初始为待复核

`$ python3 -m museum_update --state-dir <state> card CARD-M1-0004`

```text
# 阅览卡 CARD-M1-0004
- 领用人=展点B读者 用途=标准词库（重新发卡） 值守=值守-陈
- 绑定槽=M1/b 整套摘要=sha256:a88188a5728fa79d3…
- 可借复核状态：本班剩余 0 次
  - standard:SEG-ARCHIVE: reissued_pending（reissued-pending） 缺：重新发卡后尚未重新证明
```

### 恢复有效能力证明（现役槽重新证明）

`$ python3 -m museum_update --state-dir <state> prove M1`

```text
🔎 M1 b 槽能力证明（独立于开机回执）
   整套摘要=sha256:a88188a5728fa79d33f71c2aa4e7cb4c4fdd4aef5a4b806cfb9e792acce93517
   [standard] class=standard complete=True digest=sha256:b1241d357da0eb1a0… 段=SEG-ARCHIVE, SEG-CLOSING, SEG-WELCOME
   [custom] class=custom_special complete=False digest=sha256:5c6ddaa53687319b7… 段=SEG-PLACE-ALT, SEG-PLACE-OLD
```

### 新卡完整发卡并实际交付标准段

`$ python3 -m museum_update --state-dir <state> issue-card M1 --holder 受阅读者-乙 --purpose 范围受阅 --duty 值守-林`

```text
🎫 已发卡 CARD-M1-0005：领用人=受阅读者-乙 用途=范围受阅 值守=值守-林 绑定=M1/b 槽
   可交付段：custom_special:SEG-PLACE-OLD, standard:SEG-ARCHIVE, standard:SEG-CLOSING, standard:SEG-WELCOME
```

### 实际交付并留下凭据

`$ python3 -m museum_update --state-dir <state> deliver CARD-M1-0005 standard:SEG-ARCHIVE`

```text
📖 CARD-M1-0005 的 standard:SEG-ARCHIVE: delivered（凭据=compatibility-proof）
   朗读内容：档案室位于二层东侧，可乘无障碍电梯抵达。
```

### 完整受阅范围的读卡单

`$ python3 -m museum_update --state-dir <state> slip CARD-M1-0005 --json`

```text
{
  "card_id": "CARD-M1-0005",
  "holder": "受阅读者-乙",
  "reader_scope": [
    "all"
  ],
  "segments": {
    "custom_special:SEG-PLACE-OLD": {
      "audio": null,
      "state": "undelivered"
    },
    "standard:SEG-ARCHIVE": {
      "audio": "档案室位于二层东侧，可乘无障碍电梯抵达。",
      "state": "delivered"
    },
    "standard:SEG-CLOSING": {
      "audio": null,
      "state": "undelivered"
    },
    "standard:SEG-WELCOME": {
      "audio": null,
      "state": "undelivered"
    }
  }
}
```

### 只改持卡人馆内受阅范围：同一读卡单不得泄露其他段声音

`$ python3 -m museum_update --state-dir <state> slip CARD-M1-0005 --scope standard:SEG-CLOSING --json`

```text
{
  "card_id": "CARD-M1-0005",
  "holder": "受阅读者-乙",
  "reader_scope": [
    "standard:SEG-CLOSING"
  ],
  "segments": {
    "custom_special:SEG-PLACE-OLD": {
      "audio": null,
      "state": "redacted"
    },
    "standard:SEG-ARCHIVE": {
      "audio": null,
      "state": "redacted"
    },
    "standard:SEG-CLOSING": {
      "audio": null,
      "state": "undelivered"
    },
    "standard:SEG-WELCOME": {
      "audio": null,
      "state": "redacted"
    }
  }
}
```

### 重启后按这组单号核对每段来自哪个真实词表

`$ python3 -m museum_update --state-dir <state> verify-receipts --card CARD-M1-0005`

```text
🧾 交付凭据重启复核（按单号，对照现役槽真实词表字节）
  ✅ CARD-M1-0005 standard:SEG-ARCHIVE @b 槽 delivered 标准=sha256:b1241d357… 特制=sha256:5c6ddaa53…
   全部可核：是
```
