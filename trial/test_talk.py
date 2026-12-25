"""A page laid beside a line stays apart from what the person said, goes with that line only, and is stored nowhere."""
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).parent


def run(library, *arguments, typed=None):
    done = subprocess.run([sys.executable, str(HERE / "talk.py"), str(library), *map(str, arguments)], input=typed,
                          capture_output=True, text=True, encoding="utf-8", timeout=100)
    assert done.returncode == 0, done.stderr
    return done.stdout


def requests(printed):
    """What was sent for each line, as `--sent` prints it."""
    decoder, found = json.JSONDecoder(), []
    while (at := printed.find("\n[\n")) >= 0:
        sent, end = decoder.raw_decode(printed[at + 1:])
        found.append(sent[-1]["messages"])
        printed = printed[at + 1 + end:]
    return found


def library(tmp_path):
    subprocess.run([sys.executable, str(HERE / "world.py"), str(tmp_path / "lib"), "--past", str(HERE / "past/photo.json"), "--day", "40"],
                   check=True, capture_output=True)
    return tmp_path / "lib"


def test_a_script_gives_each_line_its_own_page_or_none(tmp_path):
    script = tmp_path / "talk.json"
    script.write_text(json.dumps([["在干嘛", "第一页"], "换个话题", ["说回来", "第二页"], ["嗯", " "]], ensure_ascii=False), encoding="utf-8")
    first, bare, other, blank = requests(run(library(tmp_path), "--new", "--sent", "--script", script, "--log", tmp_path / "log.jsonl"))
    pages = [[message["content"] for message in sent if message["content"] in ("第一页", "第二页")] for sent in (first, bare, other, blank)]
    assert pages == [["第一页"], [], ["第二页"], []]
    for sent, line in ((first, "在干嘛"), (other, "说回来")):
        assert (sent[-2]["role"], sent[-1]["role"]) == ("system", "user")
        assert sent[-1]["content"].endswith(line) and "页" not in sent[-1]["content"]
    kept = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(line["said"], line["page"]) for line in kept] == [("在干嘛", "第一页"), ("换个话题", ""), ("说回来", "第二页"), ("嗯", "")]


def test_a_page_laid_by_hand_goes_with_the_next_line_only(tmp_path):
    (tmp_path / "page.txt").write_text("手写的一页", encoding="utf-8")
    typed = f"/page {tmp_path / 'page.txt'}\n在干嘛\n换个话题\n/page\n说回来\n\n"
    sent = requests(run(library(tmp_path), "--new", "--sent", typed=typed))
    assert ["手写的一页" in json.dumps(messages, ensure_ascii=False) for messages in sent] == [True, False, True]


def test_voice_comparison_keeps_the_page_and_the_person_separate(tmp_path):
    page = tmp_path / "note.txt"
    page.write_text("二人の話", encoding="utf-8")
    for voice in ("current", "nudge", "visit", "company", "opening", "plain"):
        sent, = requests(run(tmp_path / voice, "晚上好", "--new", "--sent",
                             "--voice", voice, "--beside", page, "--max-tokens", 16000))
        assert sent[-2] == {"role": "system", "content": "二人の話"}
        assert sent[-1]["role"] == "user" and sent[-1]["content"].endswith("晚上好")
        assert "【安全と出力】" in sent[0]["content"]
        assert ("<examples>" in sent[0]["content"]) == (voice in ("current", "nudge"))
        clock = voice not in ("visit", "company", "opening")
        assert (sent[-1]["content"] == "晚上好") == (not clock)
        assert any("【今の時刻と前回から】" in m["content"] for m in sent) == clock
        assert ("自分から言いたくなった" in sent[-3]["content"]) == (voice == "nudge")


def test_an_empty_visit_keeps_the_clock_out_of_subsequent_turns(tmp_path):
    for voice in ("company", "opening"):
        first, second = requests(run(tmp_path / voice, "嗨。", "……", "--new", "--sent", "--voice", voice))
        for messages in (first, second):
            assert "【今の時刻と前回から】" not in str(messages)
            assert sum("【今、話すこと】" in m["content"] for m in messages) == (voice == "opening")
        assert [m["content"] for m in second if m["role"] == "user"] == ["嗨。", "……"]
