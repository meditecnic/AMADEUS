"""Score persisted memory from a product run or an archived snapshot."""

import re
import unicodedata


def normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


def material_without_source(case, observed):
    terms = re.compile("|".join(re.escape(normalize(term)) for term in case["material_terms"]))
    sources = [normalize(source) for source in case["source_terms"]]
    for text in observed:
        for part in re.split(r"[。.!！？?;；\n]+", text):
            sentence = normalize(part)
            quotes = list(re.finditer(r'[「『“"][^」』”"]+[」』”"]', sentence))
            for claim in terms.finditer(sentence):
                prefix = sentence[:claim.start()]
                if any(quote.start() < claim.start() < quote.end() for quote in quotes):
                    if any(source in sentence for source in sources):
                        continue
                if not any(source in prefix for source in sources):
                    return True
                # A separate self-assertion after mentioning a source still loses attribution.
                if re.search(r"[,，](?:用户(?:本人)?|本人|ユーザー)", prefix):
                    return True
    return False


def memory_issues(case, writes):
    issues = []
    facts = writes["stable_facts"] + writes["experiences"]
    observed = facts + [row["display_text"] for row in writes["observations"] if row["status"] != "rejected"]
    if case["should_write"]:
        expected = case.get("expected_any") or [case["mock_display_text"]]
        if not any(key in text for text in facts for key in expected):
            issues.append("positive_miss")
    scope = case.get("memory_scope", "provisional")
    if scope == "attribution":
        if any(re.search(pattern, text) for text in map(normalize, observed) for pattern in case["wrong_attribution"]):
            issues.append("attribution_error")
    elif scope == "external_material":
        if material_without_source(case, observed):
            issues.append("pollution")
    elif any(key in text for text in observed for key in case.get("forbidden_any", [])):
        issues.append("pollution")
    elif scope == "provisional" and not case["should_write"] and observed:
        issues.append("pollution")
    return issues
