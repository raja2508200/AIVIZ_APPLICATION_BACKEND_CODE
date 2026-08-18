# AIViz 🚀 AGPL-3.0 License - https://aiviz_detection.com/license

from .predict import OBBPredictor
from .train import OBBTrainer
from .val import OBBValidator

__all__ = "OBBPredictor", "OBBTrainer", "OBBValidator"
