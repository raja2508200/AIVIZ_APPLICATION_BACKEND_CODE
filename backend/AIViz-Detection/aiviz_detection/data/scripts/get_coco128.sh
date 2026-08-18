#!/bin/bash
# AIViz AGPL-3.0 License - https://aiviz_detection.com/license

# Download COCO128 dataset, the first 128 images from COCO train2017.
# Example usage: bash aiviz_detection/data/scripts/get_coco128.sh
# parent
# |-- aiviz_detection
# `-- datasets
#     `-- coco128  <- downloads here

# Download/unzip images and labels.
d='../datasets' # unzip directory
url=https://github.com/ultralytics/assets/releases/download/v0.0.0/
f='coco128.zip' # or 'coco128-segments.zip', 68 MB
echo 'Downloading' $url$f ' ...'
curl -L $url$f -o $f -# && unzip -q $f -d $d && rm $f &

wait # finish background tasks
