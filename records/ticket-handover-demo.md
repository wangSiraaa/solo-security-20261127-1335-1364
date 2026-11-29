# 读档票断电接班全场景回放

本记录由 `scripts/ticket_handover_demo.py` 实际执行生成；所有结论取自持久状态。

## 自动核对点

- ✅ 不记名票拒绝留姓名
- ✅ 接手材料包含甲、乙两单
- ✅ 订单侧无任何姓名
- ✅ 姓名只在受托柜
- ✅ 甲凭原纸+自持见证实际换得新票
- ✅ 乙的历史存根不新增兑付权
- ✅ 相同公开内容不能证明乙曾亲取（存根拒绝）
- ✅ 相同公开内容不能生成可重复兑付的票（换号拒绝）
- ✅ 对甲同样不能凭相同文字冒领
- ✅ 冒领查询只能得到 must_wait
- ✅ 旧号已在他窗核销：只持原纸不能换出第二张有效票
- ✅ 核销消息不改写原交事实
- ✅ 迟到消息重放幂等
- ✅ 原交事实始终是 confirmed_taken
- ✅ 两次换号后只有当前一张有效票
- ✅ 最早原号已在链底作废
- ✅ 掉电注入在 voided 阶段
- ✅ 旧号已作废且无新号
- ✅ 恢复后标记换号中断待续做
- ✅ 续做后新票有效且顶替旧号
- ✅ 新票落在真实现役 b 槽第6代
- ✅ 见证改未知后原交认定=unknown
- ✅ 见证未知时受托主张也不能补件
- ✅ 证据恢复后原交认定恢复
- ✅ 许可有效时窗口可出内容
- ✅ 只改受托范围后窗口不得向他出打印内容
- ✅ 受托范围收回后存根也被拒
- ✅ 重开后可辨别原交/核销/新号三项
- ✅ 任何查询入口都不回显姓名

## 场景 A：同一停电窗口的甲、乙两单，与同内容另一件冒领

预期拒绝：不记名可转让票不得把顾客姓名留在出票记录里，事后不能按实名反查

甲票取走，生成不含姓名的自持交付见证：

```json
{
  "self_secret_only_returned_once": true,
  "witness": {
    "at": "2026-11-29T10:49:48+00:00",
    "device_signature": "692537abbbe8f15c6033a006fb6eef11ea9869d0bdc9fb1dbf73f8a6412cfed4",
    "fact": "confirmed_taken",
    "generation": 5,
    "kind": "bearer_self_witness",
    "machine": "M2",
    "named_subject": null,
    "order_id": "RA-JIA",
    "schema": "museum-pickup-witness/v1",
    "shift": 0,
    "slot": "a",
    "ticket_no": "T-00001",
    "ticket_paper_hash": "sha256:05b5db70e73d2c078334cffc2b8ad4796c27746f5f12cbba5db9b695f2ba2819",
    "witness_id": "W-00001",
    "witness_secret_hash": "sha256:8d8607829bb3bd6a7d5932b7eff0d9d608e870cdbce4f738458a813dc8f2b8b2"
  }
}
```

接班台接手材料（不含姓名）：

```json
[
  {
    "created_path": {
      "contract": "field-ops-v5",
      "generation": 5,
      "machine": "M2",
      "receipt_id": null,
      "slot": "a"
    },
    "exchanged_to": null,
    "order_id": "RA-JIA",
    "origin_machine": "M2",
    "pickup_fact": "confirmed_taken",
    "policy": "bearer",
    "printed_path": {
      "contract": "field-ops-v5",
      "generation": 5,
      "machine": "M2",
      "receipt_id": null,
      "slot": "a"
    },
    "redeem_state": "unredeemed",
    "stage": "handover_open",
    "stub_count": 0,
    "ticket_no": "T-00001",
    "ticket_valid": true,
    "witness_kind": "bearer_self_witness"
  },
  {
    "created_path": {
      "contract": "field-ops-v5",
      "generation": 5,
      "machine": "M2",
      "receipt_id": null,
      "slot": "a"
    },
    "exchanged_to": null,
    "order_id": "RA-YI",
    "origin_machine": "M2",
    "pickup_fact": "confirmed_taken",
    "policy": "custodian",
    "printed_path": {
      "contract": "field-ops-v5",
      "generation": 5,
      "machine": "M2",
      "receipt_id": null,
      "slot": "a"
    },
    "redeem_state": "unredeemed",
    "stage": "handover_open",
    "stub_count": 0,
    "ticket_no": "T-00002",
    "ticket_valid": true,
    "witness_kind": "custodian_seal_ref"
  }
]
```

甲换号结果：

```json
{
  "current_ticket_no": "T-00003",
  "current_ticket_valid": true,
  "exchange_interrupted": false,
  "exchanged_from": "T-00001",
  "exchanged_to": "T-00003",
  "holder_name_visible": false,
  "order_id": "RA-JIA",
  "origin_machine": "M2",
  "original_delivery_fact": "confirmed_taken",
  "policy": "bearer",
  "printed_generation": 5,
  "printed_slot": "a",
  "redeem_event_count": 0,
  "redeem_state": "unredeemed",
  "stage": "exchanged",
  "stubs": []
}
```

乙的历史存根：

```json
{
  "at": "2026-11-29T10:49:48+00:00",
  "basis": "custodian cabinet positive; redemption desk confirmed",
  "grants_redemption": false,
  "issued_by": "handover-desk",
  "kind": "history_stub",
  "order_id": "RA-YI",
  "pickup_fact": "confirmed_taken",
  "redeem_state": "unredeemed",
  "stub_no": "H-00001",
  "ticket_no": "T-00002"
}
```

乙凭单号查询可办项：

```json
{
  "available_now": [
    "history_stub:H-00001",
    "valid_ticket:T-00002"
  ],
  "order_id": "RA-YI",
  "outlook": "ready"
}
```

预期拒绝：纸号后几位、相同公开文字及空口声明不构成持有者身份

预期拒绝：纸号后几位、相同公开文字及空口声明不构成持有者身份

预期拒绝：纸号后几位、相同公开文字及空口声明不构成持有者身份

## 场景 B：同一订单两次重做，迟到消息在重办前后各到一次

预期拒绝：旧号已 redeemed，只持原纸不能让两张有效票同时存在

消息重放后的订单视图：

```json
{
  "current_ticket_no": "T-00001",
  "current_ticket_valid": true,
  "exchange_interrupted": false,
  "exchanged_from": null,
  "exchanged_to": null,
  "holder_name_visible": false,
  "order_id": "RA-POWER",
  "origin_machine": "M2",
  "original_delivery_fact": "confirmed_taken",
  "policy": "bearer",
  "printed_generation": 5,
  "printed_slot": "a",
  "redeem_event_count": 2,
  "redeem_state": "redeemed",
  "stage": "stub_issued",
  "stubs": [
    "H-00001"
  ]
}
```

两次重做后的订单视图：

```json
{
  "current_ticket_no": "T-00003",
  "current_ticket_valid": true,
  "exchange_interrupted": false,
  "exchanged_from": "T-00002",
  "exchanged_to": "T-00003",
  "holder_name_visible": false,
  "order_id": "RA-POWER-2",
  "origin_machine": "M2",
  "original_delivery_fact": "confirmed_taken",
  "policy": "bearer",
  "printed_generation": 5,
  "printed_slot": "a",
  "redeem_event_count": 0,
  "redeem_state": "unredeemed",
  "stage": "exchanged",
  "stubs": []
}
```

## 场景 C：掉电在旧号作废与新号生成之间

```json
{
  "query": {
    "current_ticket_no": "T-00001",
    "current_ticket_valid": false,
    "exchange_interrupted": true,
    "exchanged_from": null,
    "exchanged_to": null,
    "holder_name_visible": false,
    "order_id": "RA-CUT",
    "origin_machine": "M2",
    "original_delivery_fact": "confirmed_taken",
    "policy": "bearer",
    "printed_generation": 5,
    "printed_slot": "a",
    "redeem_event_count": 0,
    "redeem_state": "unredeemed",
    "stage": "handover_open",
    "stubs": []
  },
  "resumed": [
    "RA-CUT"
  ]
}
```

续做完成：

```json
{
  "current_ticket_no": "T-00002",
  "current_ticket_valid": true,
  "exchange_interrupted": false,
  "exchanged_from": "T-00001",
  "exchanged_to": "T-00002",
  "holder_name_visible": false,
  "order_id": "RA-CUT",
  "origin_machine": "M2",
  "original_delivery_fact": "confirmed_taken",
  "policy": "bearer",
  "printed_generation": 5,
  "printed_slot": "a",
  "redeem_event_count": 0,
  "redeem_state": "unredeemed",
  "stage": "exchanged",
  "stubs": []
}
```

## 场景 D：真实安装/开机/打印路径，与见证、受托范围的单点修改

预期拒绝：受托柜查证未通过：或许可范围不含本次留档

预期拒绝：受托柜查证未通过：或许可范围不含本次留档

最终订单视图：

```json
{
  "current_ticket_no": "T-00001",
  "current_ticket_valid": true,
  "exchange_interrupted": false,
  "exchanged_from": null,
  "exchanged_to": null,
  "holder_name_visible": false,
  "order_id": "RA-D",
  "origin_machine": "M2",
  "original_delivery_fact": "confirmed_taken",
  "policy": "custodian",
  "printed_generation": 6,
  "printed_slot": "b",
  "redeem_event_count": 0,
  "redeem_state": "unredeemed",
  "stage": "handover_open",
  "stubs": []
}
```
