# 离线候诊通知：通知封装 + 两种终端显示适配

为“纸面离线候诊网”做的通知封装、可转交版次报文、以及两类值班/公共终端的
锁屏显示适配。全程只依赖 Python 3 标准库 + 系统自带 `openssl`，除仓内文件
交换外不需要任何外部服务。

## 选择的通知合同（二选一，已选定）

题面给了两条路，本实现明确选择 **“已同意披露的紧急级作为公开的单一用途唤醒
标记”**，并 **保留密封通道** 供受信设备/新设备使用：

- 旧公共屏：锁屏时**只能**靠一个**已同意（consent）**的公开唤醒标记提前响铃，
  且锁屏只显示通用行（如 `有急件`）。没有同意或已撤回 → 只能等解锁，且只呈现
  通用待办（`有候诊事项，请查看`）。
- 受信值班端：可在**锁屏进程内解封**密封的紧急级别，以通用响铃唤醒；但在任何
  锁屏状态都**不显示姓名/诊情**。解锁后、且已解封当前版次，才显示真实个人内容。
- 新受信设备 / 跨网保密急件：`publish_level:false`，外部网关看不到级别，只有
  受信设备自己解封后按级别响铃。
- 旧屏“接受外部级别”的急件：走公开标记，早响、只显示通用行，永不打开任何
  密封、永不显示姓名。

“只写公开同意、或只改密封绑定代次之一；随后恢复原报文，只改终端自己的锁屏/
静音期限”——三组隔离实验都按这个顺序做了，并逐 tick 对比真正响铃与可显示行。

## 为什么信封里绝没有姓名/级别/固定接诊点

`view_contract.known_only_by_terminals = ["display_when_unlocked"]`：个人文案
（姓名+诊室）**只由终端本地持有**（离线预置），从不写进信封，连密封层里也不放。
外部网关可见的信封只含：路由/时窗、`public_wake`（仅在同意时为 `"urgent"`）、
以及一个**不透明密封块**（RSA-OAEP，绑到某设备**代次**的公钥）。

`lib/envelope.py::envelope_exposes()` 会扫描结构，确认外置可见部分不含
`display_when_unlocked / level / room / title / patient`；测试对每个发出的
信封逐字节断言个人文案不出现。

## 关键设计点

| 关注点 | 实现 |
| --- | --- |
| 同号通知合并 | `model.resolve()` 取最高版次为基，再叠加选定的修订（`public_revoked`、`replace_target`）并升版，记录 `merged_from` 溯源 |
| 可转交版次报文 | 每个（通知, 终端）一份签名信封，文件名为 `notice-vN-dest-gG.json` |
| 交付留痕 | 调度端 `office/ledger.jsonl` 记录“声称发出哪版给谁”；真正送达以**设备自己的 ack** 为准 |
| 密封绑代次 | RSA-OAEP 到 `keys/gen-<N>/pub.pem`；异代次设备解不开，且代次不符直接判 `generation_mismatch` |
| 旧屏只读公开头 | 锁屏只有 `public_wake` 与通用行，无法解封 |
| 受信设备锁屏进程解封 | `decode_level_when_locked:true` 才能在锁屏阶段解封级别 |
| 静音 | `mute_through` 抑制响铃；不响铃则锁屏不显示那行 |
| 取消只清自己显示行 | `terminal.cancel()` 只动本设备 `display` 与本地 `cancelled` |
| 禁止假装别端已收新版 | `terminal.receive(held_version=...)` 只接受本机持有的版次；ack 只记录真实持有的版次 |
| 解锁后真实内容 | 仅受信端、解封当前版后 `openable=True` 显示个人文案；公共屏始终通用待办 |

## 目录

```
lib/
  canonical.py   规范化 JSON（签名/指纹统一字节）
  crypto.py      OpenSSL 封装：RSA-OAEP 密封、RSA-PSS 签名
  keys.py        调度签名密钥 + 每代次密钥对（公钥给调度，私钥只在终端）
  model.py       合并/修订、目标展开、读写工具
  envelope.py    信封构建、网关可见性断言、解封
  gateway.py     外置转发者可见投影 + 证明它打不开密封
  screen.py      纯显示适配（合同规则的唯一真源）
  terminal.py    终端引擎：收信封、解封、本地文案、渲染、确认、取消
  dispatcher.py  调度端：生成版次报文、写外箱、记台账
  runner.py      正常白班 + 三组隔离实验 + 新/旧设备场景
  cli.py         命令行与可读转录
office/ledger.jsonl     调度台账（运行后生成）
exchange/outbox/        正常白班外箱
exchange/cases/<name>/  各实验隔离工作区（含 outbox/ledger/acks）
terminals/state|acks/   正常白班终端状态与确认
keys/                   调度签名密钥、各代次密钥对
tests/                  end-to-end + 单元测试
```

## 用法

```bash
python3 -m lib.cli setup        # 建密钥环（幂等）
python3 -m lib.cli normal       # 正常白班：west(旧公共屏) + east(受信值班端)
python3 -m lib.cli experiments  # 三组隔离实验：只改一处的 before/during/after
python3 -m lib.cli other        # 新受信 gen3 保密急件 + 旧外部屏接受级别急件
python3 -m lib.cli verify       # 用设备 ack 核对台账交付，退出码 0/1
python3 -m lib.cli all          # 全部
python3 -m unittest discover -s tests -v   # 测试
```

## 正常白班发生了什么（时间窗 tick 4..12）

- **west（旧公共屏，u1，同意公开）**：t5–7 锁屏靠同意标记早响，只显示 `有急件`；
  t8 解锁后仅 `有候诊事项，请查看`（不显示姓名）。t9 起 u2 解锁通用待办。
- **east（受信值班端，u3）**：t5–7 锁屏进程解封级别后通用响铃，仍只 `有急件`；
  t8 解锁后显示真实 `候诊者青石，请往 5 室`（`openable`）。
- 两份终端都在 t9 收到普通回执 `u2 v2`（`view_contract.ordinary_receipt`）。
- west 取消 u2 → 只清 west 自己那一行；east 的 u2 行仍在。

## 三组隔离实验结论

1. **只撤回 u1 的公开同意**（`public_revoked`）：west 锁屏早响消失（`silent_locked`，
   无行）；east 不受影响；恢复原报文后与基线完全一致。
2. **只改 u1 密封绑定代次 2→3**（`replace_target`）：west 收到异代次实例 →
   `generation_mismatch`，不响不显示；east 不受影响；恢复后与基线一致。
3. **恢复原报文、只改终端自己的锁屏/静音**：静音越过 tick 5 → west 锁屏不响、
   无行；锁屏延长 → west 一直保持 `有急件`；三种变体的调度台账版次签名完全一致
   （调度发的东西没变，只是终端本地状态变了）。

## 安全边界小结

- 外置网关：可路由、可据 `public_wake` 触发通用闹铃；看不到姓名/级别/诊室，
  也打不开密封块（测试对 gen-2/gen-3 私钥尝试解封均为失败，仅用正确代次可开）。
- 旧屏：无解封能力，锁屏只有通用行；永不显示个人文案。
- 受信端：只有锁屏进程可解封级别用于通用响铃；姓名仍需解锁后才出现。
