"""What the keys of known services look like, for text that may repeat one."""

import re

KEY_SHAPES = re.compile(
    r"\b(?:"
    r"(?:sk-|tvly-|fc-|xai-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{8,}"
    r"|tp-[A-Za-z0-9_-]{12,}"
    r"|ms-[0-9a-fA-F-]{16,}"
    r"|(?:gsk_|tgp_v1_|fw_|csk-|nvapi-|pplx-|vck_)[A-Za-z0-9_-]{16,}"
    r"|hf_[A-Za-z0-9]{16,}"
    r"|AIza[A-Za-z0-9_-]{20,}"
    r"|AQ\.[A-Za-z0-9._-]{20,}"
    r"|bce-v3/[A-Za-z0-9_-]{10,}/[0-9a-fA-F]{32,}"
    r"|[0-9a-fA-F]{32}\.[A-Za-z0-9_-]{12,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|[a-fA-F0-9]{64}"
    r")\b"
)
