"""附证准入子系统：整数卡纸之外，凭精确有理附证做公差判决。

这是探头认证站的下游环节，回答“卡纸只容得下整数，装模窗口为何还能正确
发准入证”。全程只用标准库、只用精确有理数（``fractions.Fraction``），
台面数据只由小整数测点和分数构成，任何一步都可以独立重跑。

角色与寓言对应：

* 采样台/制件窗口 :class:`~probestation.tolerance.sampling.SamplingStation`
  从当前探头台取一份**认证读数**，经分段标定得到带单位、带版本的有理值，
  同时发一张只印整数的旧卡纸和一张可验的电子附证。
* 装模窗口 :class:`~probestation.tolerance.window.ModeAWindow` /
  :class:`ModeBWindow` 持有客户订单的真实单位、界值相等策略和当前所领
  器具，只凭真实附证比较：交货或开超差单。
* 普通柜员 :class:`~probestation.tolerance.sampling.Role` 无权查看任何探头
  的标定表，也无权对别人的读数任意试问；授权判决接口不是普通精度查询。

两种附证（任选其一，判决必须一致）见 :mod:`probestation.tolerance.credential`。
"""
