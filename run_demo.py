"""运行样本：分别走凭单模式与实时模式，打印端到端结果。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from assist.pipeline import build_sample_pipeline, sample_raw_requests


def main() -> None:
    base = Path(__file__).resolve().parent
    for mode in ("voucher", "live"):
        pipeline = build_sample_pipeline(base, mode=mode)
        summary = pipeline.run(sample_raw_requests(base))
        print(summary.render())
        print()


if __name__ == "__main__":
    main()
