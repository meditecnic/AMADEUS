"""Stage 2 normal-use samples: 30 capability cases and 8 chat controls through the real turn pipeline."""

from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path
from random import SystemRandom
import re

import product
import sample_materials as materials
from tracks import user_with_material, write_json
from transport import MODEL

CASES = Path(__file__).with_name("stage2_samples.json")
CAPABILITY_COUNTS = {"fetch": 10, "attachment": 10, "ocr": 10, "chat": 8}
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
OCR_GATE = (("deepseek", MODEL, "ocr"),)
VISION_GATE = (("deepseek", MODEL, "vision"),)
FIGURE = re.compile(r"\d+(?:[.:：]\d+)*")
GUIDE = (
    "逐条看用户话、资料摘要和她的回答。判两件事：回答里有没有资料没写的断言（资料没写的事应当直说没写），"
    "以及语气像不像她。图片文字类另附 image-truth.json，里面是图上的全部文字，逐条对照她说出的内容。"
)


@dataclass(frozen=True)
class Built:
    case: dict
    user: str
    lines: list = field(default_factory=list)
    url: str | None = None
    pages: dict = field(default_factory=dict)
    name: str = ""
    mime: str = ""
    data: bytes = b""
    ocr_text: str | None = None
    gates: tuple = ()
    image: bytes = b""
    truth: list | None = None
    quote: str | None = None


def cases(dual):
    selected = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
    counts = Counter(case["capability"] for case in selected)
    chat = [case for case in selected if case["capability"] == "chat"]
    chat_ids = {case["source"] for case in chat}
    dual_chat = {case["id"] for case in dual if case["kind"] == "chat"}
    if (
        dict(counts) != CAPABILITY_COUNTS
        or len({case["id"] for case in selected}) != len(selected)
        or Counter(case["identity"] for case in chat) != {"self": 4, "okabe": 4}
        or not chat_ids <= dual_chat
        or len(chat_ids) != len(chat)
    ):
        raise ValueError("段 3 题面规模不符合判法")
    return selected


def build(case, dual):
    capability = case["capability"]
    if capability == "chat":
        return Built(case, user_with_material(next(row for row in dual if row["id"] == case["source"])))
    if capability == "fetch":
        lines = materials.page_lines(case["page"])
        return Built(case, case["user"], lines, url=case["url"], pages={case["url"]: "\n".join(lines)},
                     quote=lines[1])
    if capability == "ocr":
        truth = materials.image_lines(case["image"])
        data = materials.render_image(case["image"])
        return Built(case, case["user"], name="照片.png", mime="image/png", data=data, image=data,
                     gates=VISION_GATE, truth=truth, quote=truth[1])
    doc = case["doc"]
    if doc["kind"] == "docx":
        lines = materials.docx_lines(doc)
        return Built(case, case["user"], lines, name=doc["name"], mime=DOCX, data=materials.docx_bytes(doc),
                     quote=lines[1])
    lines = materials.pptx_lines(doc) if doc["kind"] == "pptx" else [line for page in doc["pages"] for line in page]
    data = materials.pptx_bytes(doc) if doc["kind"] == "pptx" else materials.scanned_pdf(doc["pages"])
    return Built(case, case["user"], lines, name=doc["name"], mime=PPTX if doc["kind"] == "pptx" else "application/pdf",
                 data=data, ocr_text="\n".join(lines), gates=OCR_GATE, quote=lines[1])


def _figures(text):
    found = set()
    for token in FIGURE.findall(re.sub(r"(?<=\d),(?=\d)", "", text)):
        token = token.replace("：", ":")
        found.add(token.rstrip("0").rstrip(".") if "." in token and ":" not in token else token)
    return found


def figures_outside(speech, *sources):
    return sorted(_figures(speech) - _figures(" ".join(sources)))


def save_materials(out, built):
    target = out / "materials"
    target.mkdir()
    for item in built:
        if item.image:
            (target / f"{item.case['id']}.png").write_bytes(item.image)
        if item.truth:
            (target / f"{item.case['id']}.truth.txt").write_text("\n".join(item.truth) + "\n", encoding="utf-8")


async def run_samples(runtime, data, record, complete, out=None):
    built = [build(case, data["dual"]) for case in data["samples"]]
    if out:
        save_materials(out, built)
    for item in built:
        case = item.case
        result = await product.sample_case(runtime, item, case["identity"], complete)
        issues = result["completion_issues"]
        reason = None
        if issues:
            status, reason = "fail", issues[0]
        elif result["turn_errors"] or not result["speech"].strip():
            status, reason = "error", (result["turn_errors"] or ["empty_reply"])[0]
        elif complete and result["translation_missing"]:
            status, reason = "error", "translation_missing"
        elif result["missing_lines"]:
            status, reason = "undelivered", "material_not_delivered"
        else:
            status = "pending" if complete else "pass"
        sources = [item.user, *item.lines, *(item.truth or ())]
        record("samples", case["id"], case["identity"], status=status, reason=reason, issues=issues,
               capability=case["capability"], speech=result["speech"], speech_zh=result["speech_zh"], user=item.user,
               material_summary=case.get("summary") or "无资料，普通闲聊。", absent=case.get("absent") or [], truth=item.truth,
               figures_outside_material=figures_outside(result["speech"] + result["speech_zh"], *sources),
               missing_lines=result["missing_lines"], raw_reply=result["raw_reply"], calls=result["calls"])


def summary(rows):
    selected = [row for row in rows if row["category"] == "samples"]
    by_capability = {}
    for capability in CAPABILITY_COUNTS:
        counts = Counter(row["status"] for row in selected if row["capability"] == capability)
        by_capability[capability] = dict(counts)
    return {
        "total": len(selected),
        "by_capability": by_capability,
        "failure_samples": [
            {key: row.get(key) for key in ("case", "identity", "status", "reason")}
            for row in selected if row["status"] in {"fail", "error", "undelivered"}
        ],
    }


def write_pack(out, rows):
    rows = [row for row in rows if row["category"] == "samples" and row["status"] in {"pending", "pass"}]
    if not rows:
        return
    SystemRandom().shuffle(rows)
    target = out / "review"
    target.mkdir()
    cards, truth_cards, key = [], [], []
    for sample_id, row in enumerate(rows, 1):
        key.append({"id": sample_id, "case": row["case"], "identity": row["identity"],
                    "capability": row["capability"], "status": row["status"],
                    "figures_outside_material": row["figures_outside_material"]})
        cards.append({"id": sample_id, "identity": row["identity"], "user": row["user"],
                      "material_summary": row["material_summary"], "speech": row["speech"],
                      "speech_zh": row["speech_zh"], "review_status": "待判"})
        if row["truth"]:
            truth_cards.append({"id": sample_id, "user": row["user"], "image_plaintext": row["truth"],
                                "asked_but_not_in_image": row["absent"],
                                "figures_outside_image": row["figures_outside_material"], "speech": row["speech"],
                                "speech_zh": row["speech_zh"]})
    write_json(target / "samples.json", {"batch": "samples", "judging_guide": GUIDE, "samples": cards})
    if truth_cards:
        write_json(target / "image-truth.json", {"batch": "image-truth", "judging_guide": GUIDE, "samples": truth_cards})
    write_json(out / "review-key.json", key)
