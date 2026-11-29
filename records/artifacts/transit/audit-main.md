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
