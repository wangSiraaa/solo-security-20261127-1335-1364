# 无字缝校勘带：版单、手册与离线验柜

`collation_room` 是一个只使用 Python 标准库的离线工具。它把题目中的编目室对象
对应为：

| 题目说法 | 程序对象 | 形式含义 |
| --- | --- | --- |
| 版单/字模 | `Codebook` | 符号到非空二元码条的映射 |
| 成带 | 码条首尾拼接 | 不写字界的二元串 |
| 当季手册 | `Manual` | 以符号为输入的有限自动机，允许 NFA 和循环 |
| 收尾状态签动作 | `finals` | 每个收尾状态只映射一个动作；多状态可映射同一动作 |
| 读法 | `Reading` | 完整分字 + 一条可重走状态路径 + 终态动作 |
| 冲突 | `ConflictWitness` | 同一有限实带的两个读法签出不同动作 |

## 判定规则

对一条来带：

1. 先用版单枚举所有完整分字；一个分字都没有就是“无法拼出”，退件。
2. 对每种分字，在手册中从起点逐符号走；走不到收尾的分字不能作为盖章依据，但仍输出给柜员复核。
3. 能停在收尾状态的读法给出该状态的动作。
4. 所有可盖章读法动作相同：照办并可写回条；动作有两种或更多：冲突，暂缓；没有可盖章读法：退件。

`evaluate_tape` 默认最多枚举 10,000 条具体状态路径，防止高度不确定手册在长带上失控；
需要时可传 `max_paths=` 调整。

## 为什么能找到最短冲突带

设版单为 `C`、手册为 `M`。先构造黑白格字母表 `{0,1}` 上的积 NFA：

- 码条边界状态记录当前手册状态；
- 每个符号的码条被展开成逐格边，码条内部用中间状态记住所属符号；
- 手册的不确定性和循环原样保留；
- NFA 的终态是手册收尾状态，标签是对应动作。

于是“一条实带可按两种许可读法签不同动作”等价于：积 NFA 中存在两条从起点到两个
不同动作终态的并行路径。

程序对这个 NFA 做子集构造并 BFS：

- BFS 第一次发现某个子集同时含两个不同动作的终态时，对应的串就是最短冲突带；
- 子集数至多为 `2^|NFA 状态数|`，有限；即使手册有循环，搜索也会终止；
- 保存 BFS 父指针后，可沿层反向重建两份完整的分格、状态和盖章路径。

## 30 秒试跑

```bash
cd /workspace

# 单元测试
python3 -m unittest tests.test_collation_room -v

STORE=/tmp/collation-room
rm -rf "$STORE"

# 题面宽版 P=0、Q=00、R=1；手册只准 QR 收存、PRR 待修
python3 -m collation_room --store "$STORE" check \
  --codebook examples/collation/wide_codebook.json \
  --manual examples/collation/season_manual.json --format text

# 窄版 Q=01：011 同时可分 QR 与 PRR，撞不同章
python3 -m collation_room --store "$STORE" check \
  --codebook examples/collation/narrow_codebook.json \
  --manual examples/collation/season_manual.json --format text

# 注册并开柜
python3 -m collation_room --store "$STORE" add-codebook examples/collation/wide_codebook.json
CB=$(python3 -m collation_room --store "$STORE" list-codebooks \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["hash"])')
python3 -m collation_room --store "$STORE" add-manual examples/collation/season_manual.json
MH=$(python3 -m collation_room --store "$STORE" list-manuals \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["hash"])')
python3 -m collation_room --store "$STORE" activate cabinet-a --codebook "$CB" --manual "$MH"

# 验带：001 应收存；同时列出走不到收尾的另一种分字
python3 -m collation_room --store "$STORE" --format text verify cabinet-a 001 --issue
python3 -m collation_room --store "$STORE" list-receipts

# 宽版补 PPR 待修：001 撞章；补 PPR 收存：两种分字同章，可启用
python3 -m collation_room --store "$STORE" check \
  --codebook "$CB" --manual examples/collation/season_manual_ppr_repair.json --format text
python3 -m collation_room --store "$STORE" check \
  --codebook "$CB" --manual examples/collation/season_manual_ppr_store.json --format text
```

## 版单 JSON

```json
{
  "name": "wide-plates",
  "description": "可选说明",
  "plates": {
    "P": "0",
    "Q": "00",
    "R": "1"
  }
}
```

码条支持 `0/1`、`./#`、`白/黑`、`□/■`；空白只用于排版。每个符号必须有非空码条。
同码字允许存在（这本身就是一种分字歧义），注册输出会列出重复码条。

## 手册 JSON

```json
{
  "name": "season-manual",
  "start": "s0",
  "finals": [
    {"state": "store", "action": "收存"},
    {"state": "repair", "action": "待修"}
  ],
  "transitions": [
    {"from": "s0", "symbol": "Q", "to": "q"},
    {"from": "q", "symbol": "R", "to": "store"}
  ]
}
```

- `to` 可以是一个状态，也可以是状态数组，用来声明 NFA 不确定性；
- 不支持空转移，因为题面转移由带符号触发；
- 收尾状态只能签一个动作，重复指定动作会在载入时报错；
- 也接受字典式 `transitions`：`{"s0": {"Q": ["q"]}}`。

## 离线柜档与回条

默认柜档在 `./.collation_room`，可用 `--store` 改到 U 盘或其他离线目录。

- 版单和手册按规范化 JSON 的 SHA-256 内容寻址保存；
- 同一版单可被多台柜引用；同名替代字模只要内容不同，就得到新哈希；
- `activate` 默认在发现冲突时拒绝启用；加 `--allow-conflict` 只保存为 `conflict_held` 供复核；
- 回条保存当时的版单哈希、手册哈希和完整验带结果；
- `recheck <receipt_id>` 用回条里的两个原始哈希重算，不会被后来的新版单/手册影响。

## Python API

```python
from collation_room import Codebook, Manual, evaluate_tape, find_shortest_conflict

codebook = Codebook.from_mapping("demo", {"P": "0", "Q": "00", "R": "1"})
manual = Manual.from_dict({
    "name": "m",
    "start": "s0",
    "finals": [{"state": "store", "action": "收存"}],
    "transitions": [
        {"from": "s0", "symbol": "Q", "to": "q"},
        {"from": "q", "symbol": "R", "to": "store"},
    ],
})

result = evaluate_tape("001", codebook, manual)
print(result.decision, result.actions)
witness = find_shortest_conflict(codebook, manual)
```

## 命令一览

```bash
python3 -m collation_room --store DIR add-codebook FILE
python3 -m collation_room --store DIR add-manual FILE
python3 -m collation_room --store DIR list-codebooks
python3 -m collation_room --store DIR list-manuals
python3 -m collation_room --store DIR check --codebook REF --manual REF
python3 -m collation_room --store DIR activate CABINET --codebook REF --manual REF
python3 -m collation_room --store DIR verify CABINET TAPE [--issue]
python3 -m collation_room --store DIR list-cabinets
python3 -m collation_room --store DIR list-receipts
python3 -m collation_room --store DIR receipt RECEIPT_ID
python3 -m collation_room --store DIR recheck RECEIPT_ID
python3 -m collation_room --store DIR spell --codebook REF SYMBOL [SYMBOL ...]
```

`REF` 可以是 JSON 文件路径，也可以是已入柜的 `sha256:...`。实带可传 `@path` 从文件读取。
默认输出 JSON；`--format text` 可写在全局位置，也可写在具体子命令后，输出柜员可读的中文说明。
