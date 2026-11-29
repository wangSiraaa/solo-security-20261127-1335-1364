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
