import hashlib
import json
import re

from app import config
from app.services.persona_bible import persona_bible
from app.security.prompt import SYSTEM_PROMPT_BASE

def test_prompt_contains_daru_mapping():
    assert "桶子" in SYSTEM_PROMPT_BASE
    assert "ダル" in SYSTEM_PROMPT_BASE

def test_prompt_contains_worldline_terms():
    assert "世界线" in SYSTEM_PROMPT_BASE
    assert "萨列里" in SYSTEM_PROMPT_BASE

def test_fewshot_preserves_the_signed_japanese_dialogues():
    data = json.loads((config.PROMPTS_DIR / "kurisu_fewshot.json").read_text(encoding="utf-8"))
    base_ids = [f"{pair}{number}" for pair in "ABCDEF" for number in (1, 2)]
    assert [scene["id"] for scene in data] == [*base_ids, "G1", "G2"]
    signed_texts = []
    for scene in data:
        turns = scene["turns"]
        assert len(turns) in (4, 6, 8)
        assert [turn["role"] for turn in turns] == ["user", "assistant"] * (len(turns) // 2)
        for turn in turns:
            content = turn["content"]
            assert content.strip() and not any(word in content for word in ("何語", "翻訳して"))
            if turn["role"] == "assistant":
                match = re.match(r"^\[EMO:([a-z]+)\]\s+\S", content)
                assert match and match[1] in persona_bible.emotion_tones
            if scene["id"] in base_ids:
                signed_texts.append(content)
            else:
                assert not re.search(r"岡部|あんた|助手", content)

    # [471] Chinese user turns + verbatim [294] signed Japanese assistant replies remain untouched.
    assert len(signed_texts) == 76
    assert hashlib.sha256("\0".join(signed_texts).encode("utf-8")).hexdigest() == (
        "2cfb288a137443eb2ea4e5c7301df6cb49070fff176b4ac3786b25b6ec5b6ded"
    )
