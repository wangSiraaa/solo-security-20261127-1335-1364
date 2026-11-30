# 本地协作字幕编辑器

一套无第三方依赖的本地双目录协作编辑器。馆内目录同时保存公开台词与私有旁注；合作社目录和交换包只包含经过白名单导出的公开数据。

## 选定的撤销权方案

采用题目中的第二种方案：

> **交付时给合作社分出一条自主的公开编辑史。**

具体权限是：

- 合作社端可以在断线时编辑、`undo`、`redo` **本人的公开操作**，这些操作有独立的 `PUB-C-####` 编号。
- 已交付公开分支的撤回权归合作社分支：它可用 `withdraw-delivered` 追加一笔新的合作社公开撤回；历史不会被馆内远程抹掉。
- 馆内对**尚未交付**的混合笔可以整笔撤销，公开字句和私有旁注在一次本地裁定中一起回退。
- 混合笔的公开半笔一旦交付并确认，馆内不能再把整笔事务从共同历史中抹除。馆内撤混合笔时：
  - 私有半笔在馆内撤销；
  - 同时生成一笔**新的、独立编号的公开订正提案**；
  - 该提案回到合作社端，按最后确认的共同公开底稿做三方合并。
- 合并始终只看公开锚点和公开字符区间，不读取、不导出私有旁注或其全文偏移。

这保留了合作社离线撤销/重做的确定性；代价是馆内已交付混合笔不再有跨边界的原子整笔撤销，只能做公开订正。

## 一键验证

```bash
bash ./demo.sh
```

它会运行：

1. 18 个单元测试；
2. 50 项内置端到端断言，生成在 `demo-run/`；
3. 独立进程的 CLI 场景，生成在 `cli-run/`。

只运行内置场景：

```bash
python3 -m collab_editor demo --root ./demo-run
cat ./demo-run/DEMO-REPORT.md
```

只运行两条同文句的真实 CLI 流程：

```bash
bash examples/scenario.sh ./cli-run
```

## 目录与信任边界

```text
museum/
  collab.json
  doc.json                 # 公开锚点和公开文本
  history.json             # 公开史
  public.txt               # 可发出的公开稿
  outbox/                  # 白名单公开包
  reports/                 # 公开合并答复
  conflicts/               # 公开冲突单
  private/                 # 0700
    private.json           # 旁注、全文位置、内部 MX/PV 序号和混合事务映射

coop/
  collab.json
  doc.json
  history.json             # 交付后自主的公开史
  stacks.json              # 本人 undo/redo 栈，只含公开 span
  undo-policy.json
  outbox/ reports/ conflicts/

exchange/
  *.json                   # 双方实际交换的公开包/答复
```

真正不能给对方读的是 `museum/private/`。合作社目录、`exchange/`、馆内 `outbox/`、公开报告和冲突单都可接受隐私扫描：

```bash
python3 -m collab_editor audit \
  --external ./cli-run/coop \
  --external ./cli-run/exchange \
  --external ./cli-run/museum/outbox \
  --canary '你的私有旁注特征串'
```

## 两条同文句的操作方式

初始化时给两句相同文字分配不同的稳定公开锚点，例如 `A1`、`A2`。因此“改第二句”不会因为字符串相同而误中第一句；私有旁注挂在 `A1` 上，也不会用会漂移的绝对全文偏移去改写公开稿。

```bash
./collab init --root /tmp/page/museum --role museum --author museum \
  --anchor 'A1=潮水退回桥下。' \
  --anchor 'A2=潮水退回桥下。'

./collab deliver --from /tmp/page/museum --to /tmp/page/coop \
  --packet /tmp/exchange/delivery.json

./collab edit --root /tmp/page/coop --anchor A2 \
  --old '潮水退回桥下。' --text '潮水漫过桥下。'
./collab undo --root /tmp/page/coop
./collab redo --root /tmp/page/coop
./collab push --root /tmp/page/coop --out /tmp/exchange/coop.json

./collab note --root /tmp/page/museum --anchor A1 \
  --text '私有双关考证，不能出门'
./collab merge --root /tmp/page/museum \
  --packet /tmp/exchange/coop.json \
  --answer-out /tmp/exchange/answer.json
```

合并答复中的 `affected_locations` 只包含公开锚点和锚点内字符位置，例如：

```json
{
  "anchor": "A2",
  "base_start": 2,
  "base_end": 4,
  "before": "退回",
  "after": "漫过"
}
```

随后馆内可在旁注所属的同一公开锚点 `A1` 改一个字：

```bash
./collab edit --root /tmp/page/museum --anchor A1 \
  --old '潮水退回桥下。' --text '潮光退回桥下。'
./collab push --root /tmp/page/museum --peer coop \
  --out /tmp/exchange/museum.json
./collab merge --root /tmp/page/coop --packet /tmp/exchange/museum.json
```

该答复只会指出 `A1` 的一处公开 hunk；私有注不会变成第二个位置，也不会制造公共冲突。

## 同一行被双方各自切开

初始公开锚点 `L1 = 一二三四五六七八`，双方离线分别在第 2、5 个字符处插入换行：

```text
共同底稿：一二三四五六七八
馆内切点：一二 / 三四五六七八
合作切点：一二三四五 / 六七八
合并结果：一二
          三四五
          六七八
```

合并器以最后确认的共同公开底稿为 base 做三方 span 合并。不同偏移的切点会同时保留；完全相同的切点和相同插入会幂等合并；同一点插入不同文本或重叠替换会生成一张公开冲突单，指出唯一的锚点和字符区间。

冲突单位于 `conflicts/CF-####.json` 和 `.txt`，可选择：

```bash
./collab resolve --root <workspace> --conflict CF-0001 --choice ours
./collab resolve --root <workspace> --conflict CF-0001 --choice theirs
```

## 混合修改

```python
from collab_editor import Workspace

museum = Workspace("./museum")
result = museum.mixed_edit(
    "A1",
    "新的公开句子",
    "新的私有旁注或对原旁注的修订",
    old="旧的公开句子",
    note_id="NT-0001",       # 可选：修订既有旁注
)

# 未交付：整笔撤销。
museum.undo_mixed(result["internal_id"])
```

若公开半笔已经交付并确认，再次调用 `undo_mixed` 会返回：

```json
{
  "policy": "public-correction-proposed",
  "public_correction": {
    "kind": "correction",
    "corrects": "PUB-M-0001"
  }
}
```

外部包经过 `privacy.public_op_view()` 白名单构造，不会复制内部对象，因此不会带出：

- `MX-####` / `PV-####` 内部编号；
- 旁注正文或 `annotations` 字段；
- `full_text_start` / `full_text_end`；
- `internal_seq`、纯私有操作次数或私有计数；
- 馆内混合事务到公开操作的映射。

公开编号只数公开变化；纯私有注不占用、不断开公开编号。

## 主要模块

- `collab_editor/document.py`：稳定锚点公开文档和 span 编辑。
- `collab_editor/merge.py`：只依赖公开 base/local/remote 的三方合并。
- `collab_editor/workspace.py`：目录存储、undo/redo、交付、包、确认、冲突和混合事务策略。
- `collab_editor/archive.py`：反转件、回执、档案柜、许可和分段摘要（无环依赖，只读公开字段）。
- `collab_editor/privacy.py`：白名单导出与泄漏扫描。
- `collab_editor/demo.py`：题目场景的可执行断言。
- `tests/test_collab_editor.py`：回归测试。

## 反转件、接稿台与月底关账

这一层把“撤回落笔”的权限与月结归档分开：反转权的证据是一张**脱离原簿也成立**的签名反转件，接稿台只经正常入口消费它；关账后日常目录不再保留整批旧账，新班只能凭**专用许可**代取**一个**公开区段。

### 反转件（reversal certificate）

反转件永远钉住**原操作的锚点与确切字符区间**（`base_start`/`base_end`/`removed`/`inserted`），而不是拿今天的整句去倒写——因此两段同文对白里改第二段，绝不会误中第一段。它还记录：

- `op_id` / `op_kind` / `author` / `base_head`：针对哪次真实公共编辑；
- `expected_current` 与 `occurrences`：文中唯一匹配数，歧义即拒；
- `expires_at` / `expired` / `expired_reason`：是否仍在可逆窗口；
- `preserve_later_edits`：之后他人合法编辑中必须保留的部分；
- `context_hash` + `mac:sha256:` 签名：原操作与原上下文的绑定，掉了就作废。

私有旁注不进反转件，纯私有次数也不参与月底检查点。

```bash
./collab reversal-status --root ./museum            # 月底证明：哪几笔仍可逆、范围、影响
./collab issue-certificate --root ./coop --op PUB-C-0001 --out cert.json
./collab apply-reversal --root ./museum --certificate cert.json   # 接稿台
./collab receipt --root ./museum --id RC-0001        # 按受理号查恢复后的公共版
```

`apply-reversal` 的规则：

- 签名或 `context_hash` 不过 → `rejected`，**不动现稿**；
- 依据不是已确认的公共编辑（只是推送过、未获接纳的同名操作）→ `rejected`（`basis-not-confirmed`）；
- 同锚点已有另一份已发订正/撤回（无论是否已归档）→ `conflict` 单，交编辑接手，**不自行覆盖**；
- 唯一匹配且无阻塞 → 经 `edit` 正常入口只撤去**那一笔**影响，同锚点/其他锚点的后续合法编辑照留，生成 `RC-####` 回执；
- 范围歧义或被他笔占用 → `conflict` 单。

### 月底关账与档案柜

```bash
./collab close-month --root ./museum --batch b1
./collab permit --root ./museum --batch b1 --anchor A2 --out permit.json
./collab fetch  --root ./museum --permit permit.json
```

- `close-month` 把整批公开史（含 `history.json` 原账）移入 `archive/<batch>/`，日常 `history.json` 只留清单指针；同时精确列出仍可逆的两笔与已到期的第三笔。
- 到期或不可逆的第三笔仍出**显式不可逆记录**，不能借档案柜重获撤改权。
- `permit` 绑定档案柜中某锚点区段的摘要，`fetch` 校验签名与摘要、且每班**最多取一个**区段；不能整簿回读。
- 仍有效的反转件可整份导出为脱离原簿的独立授权件，归档后新进程照样能凭它执行反转。

## 非目标

这是本地文件协作原型，不提供实时 CRDT 协同、服务端鉴权或恶意同机用户隔离。若要把目录边界变成操作系统级保密边界，应以另一个低权限用户运行合作社端，只通过权限受限的 `exchange/` 交换包，并且不要共享整个馆内目录。
