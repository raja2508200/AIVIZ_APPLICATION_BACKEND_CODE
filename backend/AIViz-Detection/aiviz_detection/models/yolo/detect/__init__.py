# AIViz 🚀 AGPL-3.0 License - https://aiviz_detection.com/license

from .predict import DetectionPredictor
from .train import DetectionTrainer
from .val import DetectionValidator

__all__ = "DetectionPredictor", "DetectionTrainer", "DetectionValidator"
