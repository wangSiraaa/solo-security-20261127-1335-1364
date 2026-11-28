"""夜班校准件签收程序：授权人员到班核验 + 双人校准报告归档。

模块划分
--------
intervals   含两端的整数分钟区间
models      许可证 / 读数 / 参考带 / 工单 / 核验结果等数据模型
receipts    合成可信机构回执替身（HS256 密封信封，可整体替换为成熟凭据库）
authority   机构侧发证权威：班前托管凭据、逐单短期回执、提前离岗
attestation 校准室侧：按两条路别对读数做具名核验
reports     独立参考带阈值判定与双人双工位报告配对
pipeline    从 JSON 材料到可归档报告 / 待补读数的编排
cli         命令行入口
"""

__all__ = ["intervals", "models", "receipts", "authority", "attestation", "reports", "pipeline"]
