# 保存库、补件与“还是当年那一版”的论证

## 一句话答案

旧整件回条只能证明“拼起来的整稿存在过”。要把展柜标注为当年那一版，**还必须有封存时对每一页做的受保护定位与来源登记**；补件时只读取变化的那一块及其实际依赖，仍须落在登记名单内；并且实际用过的备件必须属于受托的恢复集合、在库且未下架、位移后的当前位置与补修时引用的一致；最后经一次实际调阅重组回原版整件摘要。缺任一层，就不能照单签“已恢复”。

## 为什么“整件回条”不够

整件回条把**拼成后**的全稿摘要固定住了，能证明“拼成的全稿”存在。但它：

- 不能指给修复工台：坏的第 2 页应当贴哪一块备份、贴什么标签；
- 不能证明后来挑中的那一块**原属受托的恢复集合**；
- 不能在“同名但后来重排”的异版页面混进来时，分辨这一页是否还是当年那版。

所以补件前新增一道“保全手续”：封存时对每一块做受保护的**定位**及**来源名单**，登记恢复依据。

## 甲乙两稿（只差一行）

- 甲稿 `jia-v1`：第 2 页题签作「推」。
- 乙稿 `yi-v1`：第 2 页题签作「敲」。
- 两稿除第 2 页那一行外逐字节相同；打包方式（文件名、envelope schema）也刻意做成一样。

甲第二页坏掉，**备用票据与实物都属甲**，修复台把完整的甲稿交读者——这是 `zhan-gui-ok`，验证退出码 `0`。

## 五个“现场还真不能签已恢复”的反例

| 变体 | 改动 | 验证断点 | 关键失败层/错误 |
|---|---|---|---|
| `basis-b2` | 发行侧备用依据改为**乙二**，现场备用片仍不动（仍是甲二） | `issuance-spare-basis` | `basis-disagrees-with-used-spare` |
| `spare-withdrawn` | 还原可信备件单，但只把现场那张甲二**下架** | `on-site-spare-stock` | `used-spare-withdrawn` |
| `reflowed-page` | 同名同封装，但交付的第 2 页是乙稿重排 | `segment-register` | `segment-digest-mismatch` |
| `unentrusted-spare` | 修复用了恢复集合之外、后来另挑的一块 `SP-LATER-P2-99` | `repair-record` | `spare-not-in-entrusted-set` |
| `rotation-stale-set` | 库房同次轮换把甲二挪位，补修仍引用轮换前的组 | `repair-record` | `stale-locator-after-rotation` |
| `whole-item-only` | 只有整件回条 + 旧设备能力，没有分段登记 | `segment-register` | `segment-register-missing` |

注意 `basis-b2` 正是题目点名的那条：**把发行侧备用依据改为乙二，现场备用片不动，核验应改变**。核验在 `basis` 层失败，而整件层、分段层仍保留有效——证明“哪一层失守、哪一层仍可信”是分开判定的。

## 同批藏品的成套情形

- `zhan-gui-two-repairs-ok`：一次馆藏有**两次单页补修 + 三次实体调阅**。第 2 页先补（甲二备件）；同次轮换把甲三挪到新位；第 3 页再补时，必须引用**轮换后刷新过的恢复集合**，并核对真正到库物的当前位置。验证退出码 `0`。
- `zhan-gui-two-repairs-stale-second`：若第二次补修仍套用轮换前的组，则**只有这第二件补修**在 `stock-locator` 层失败（断点 `repair-record-2`），第一件补修、整件证明与分段来源仍作为仍有效证明保留（`retained_valid_proofs`）。这正是“差异落在库房同次轮换库存后核的是哪一层、能否保留仍有效的证明”。

## 为什么可以“一片轮换便再验一遍该组”，但不能“移动位置脱离名单”

- 可提取的依据只能是馆内旧设备能做的**逐字节复制 + 摘要重算 + 签名核验**；`re-render / reflow / re-paginate` 被显式列为**不可提取**（`extraction-capability`）。所以“提前试拼并签发整套恢复件”是允许的，但一旦某片轮换，就必须对该组再验一遍。
- 移动位置可以，但**不得脱离受保护定位名单**：`stock-locator` 层会取补修时刻之前所有轮换的最终位置，要求与补修引用的位置一致，且仍在恢复集合授权的 `allowed_locators` 内。

## 谁持有、另一人如何独立复核

- `deliverables/bundles/zhan-gui-*.zip` 各自自包含：正文分页、整件回条、分段登记、恢复集合、损害报告、发行依据、现场库存、补修记录、调阅记录、策略、公钥/指纹，以及独立验证器 `verify_restoration.py`。
- 陌生复核者只需把 ZIP 解压到临时目录，用**包内**验证器运行，即得到与本库一致的恢复结论；不需要读取 `cabinet/private`。
- `scripts/restoration_review.py` 就是“另一人只凭柜台实际材料得到恢复结论”的实际演练：新进程、临时目录、包内验证器，逐案核对断点与保留证明。

机器结果见 `reviews/RESTORATION_REVIEW.md` 与 `reviews/restoration-review-summary.json`。

## 判定口径（八层）

`trust → whole-item → segment → spare-auth → basis → stock-locator → retrieval → coverage`

任一层失败即整体不能标为当年那一版；`break_at` 指出首个断点，`retained_valid_proofs` 列出仍未失效的证明片段。
