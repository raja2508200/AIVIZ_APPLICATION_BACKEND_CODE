#!/bin/bash
# AIViz AGPL-3.0 License - https://aiviz_detection.com/license

# Download configured AIViz model weights.
# Example usage: bash aiviz_detection/data/scripts/download_weights.sh
# parent
# `-- weights
#     |-- aiviz11n.pt  <- downloads here
#     |-- aiviz26n.pt
#     `-- ...

python << EOF
from aiviz_detection.utils.downloads import attempt_download_asset

assets = [
    f"aiviz{version}{size}{suffix}.pt"
    for version in ("11", "26")
    for size in "nsmlx"
    for suffix in ("", "-cls", "-seg", "-pose", "-obb")
]
for x in assets:
    attempt_download_asset(f"weights/{x}")
EOF
