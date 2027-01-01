"""ksdrill v0.1: local kill-switch drill."""

from ksdrill.drill import plan_text, run_drill
from ksdrill.verify import verify_drill_receipt, verify_log

__version__ = "0.1.0"
__all__ = ["plan_text", "run_drill", "verify_drill_receipt", "verify_log", "__version__"]
