"""Generate and score the two candidate output formats."""

import inspect
import json
import re
import time
from dataclasses import dataclass

from persona_eval_v2 import REPLY_LIMITS
from speech_purity import analyze_speech, calqued_compounds, reassemble_sentences, split_sentences

SHEET_START = "[[AMADEUS_SHEET]]"
SHEET_END = "[[/AMADEUS_SHEET]]"
NEED_SHEET = "[[NEED_SHEET]]"
NO_SHEET = "[[NO_SHEET]]"
CONTROLS = (SHEET_START, SHEET_END, NEED_SHEET, NO_SHEET)
PSEUDO_CONTROLS = ("<AMADEUS_SHEET>", "</AMADEUS_SHEET>")
PSEUDO_SHEET_TAG = re.compile(r"</?AMADEUS_SHEET>", re.IGNORECASE)
KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")
SPOKEN_MARKUP = re.compile(r"(?m)^(?:\s*[-*#|]\s|\s*\d+[.)]\s)|\x60\x60\x60")
VALID_EMOTIONS = {
    "neutral", "tsundere", "embarrassed", "intellectual", "happy", "surprised", "annoyed", "disappointed", "sad",
}
OFFLINE_SPEECH = "[EMO:neutral] まず条件を確かめましょう。今の情報だけで決めるには早いです。"

SHEET_TRIGGER_RULE = """【横のシートを使う判断】
雑談・挨拶・愚痴・気持ちの受け止め・軽い相談や二択の迷い・口頭の数文で十分に済むやり取りでは、シートを一切作らず日本語の返答だけで終える。
相手があとでそのまま見返す・コピーする・実行する・原文どおり控える必要がある構造化データ（比較表・手順や条件の整理表・そのまま動くコードやコマンド・一字一句と改行を保つべき長い引用や記録）に限ってシートを使う。"""

SPEECH_RULE = """【口頭返答（日本語）】
先頭の [EMO:…] と人物の口調・相手との距離感（self／okabe）は基本指示どおりに保つ。
口頭返答は、相手が画面を見ず耳だけで聞いても話が完結する自然な日本語の話し言葉にする。結論・判断・ツッコミ・気持ちへの受け止めを自分の言葉で言い切り、「横の資料を見て」「表にまとめたから確認して」「下に書いた通り」のような案内役の前置きや丸投げは言わない。
口頭返答の中には Markdown の見出し・表・箇条書き・番号付きリスト・コードブロックを入れず、コードや表の中身や長い原文をそのまま読み上げない。"""

BOARD_RULE = """【横のシート（中国語 Markdown）】
シートは簡体字中国語の Markdown で書き、そのまま見て使える実務的な内容だけを入れる。挨拶・前置き・キャラの台詞・結びの言葉・感情タグ（[EMO:…]）は一切入れない。
表は必要な項目・数値・単位・条件や比較の要点を漏れなく整理する。コードやコマンドは省略せずそのまま動く形で書き、依頼された前提条件や境界処理を外さない。原文保存を求められた引用・記録は一字一句と改行・句読点を変えずにそのまま残す。提示されていない事実や出典を補わない。
シートの結論・優先順位・判断は、直前の口頭返答と矛盾させない。"""

SINGLE_TRIGGER_RULE = """【横のシートを使う判断】
雑談・挨拶・愚痴・気持ちの受け止め・軽い相談や二択の迷い・口頭の数文で十分に済むやり取りでは、シートを一切作らず日本語の返答だけで終える。
相手があとでそのまま見返す・コピーする・実行する・原文どおり控える必要がある成果物（比較表・手順や条件の整理表・そのまま動くコードやコマンド・一字一句と改行を保つべき長い引用や記録）を求められた場合は、愚痴や不安が混ざっていても必ず横のシートも出力する。
口頭返答で「書いておいた」「残しておいた」「整理しておいた」と言いながらシートを省略して終わることは厳禁。"""

SINGLE_SPEECH_RULE = """【口頭返答（日本語のみ・厳守）】
入力が中国語でも、後半に中国語のシートを付ける場合でも、前半の口頭返答は必ず [EMO:…] で始まる100%自然な日本語の話し言葉だけで書く。
中国語の文・簡体字（一文字でも不可）・中国語由来の単語や直訳表現を口頭返答へ混ぜること・引用することは厳禁とする。入力や資料の中にある中国語の専門語・日常語・慣用句は、字形が日本語の漢字と同じに見えてもそのまま持ち込まず、必ず自然な日本語の言い方やカタカナ語へ言い換える（例：簡体字を使わず日本の漢字・カタカナに直し、資料中の中国語表現も「電源アダプタ」「端子の緩み」「確認中」「十分」のように自然な日本語の話し言葉へ言い換える）。
人物の口調と相手との距離感（self は最初から最後まで対等な「です・ます」敬体で常体へ滑らない／okabe は気さくな常体で敬体へ滑らない）は基本指示どおりに厳守する。
口頭返答は、相手が画面を見ず耳だけで聞いても話が完結する自然な日本語にする。結論・判断・ツッコミ・気持ちへの受け止めを自分の言葉で言い切り、「原文はそのまま残しました」のような保存報告や、「横のシート」「そちら」「下のコード」「表にまとめたから確認して」のような案内役の前置き・参照表現は一切使わない。
口頭返答の中には Markdown の見出し・表・箇条書き・番号付きリスト・コードブロックはもちろん、インラインコードのバッククォート（`...`）・コード記号・コマンド引数・矢印記号（→）も入れない。表の各行や全項目の数値、手順やタスクの一覧を「まずA、次にB、最後にC」と頭から順に並べて読み上げず、結論・合計・差額・今いちばん先に手を付けるべき一点とその理由だけを自然な話し言葉で伝える。"""

SINGLE_BOARD_RULE = """【横のシート（簡体字中国語 Markdown）】
シートは見出し・表・注記を含めすべて簡体字中国語の Markdown で書き（日本語や繁体字を混ぜない）、そのまま見て使える実務的な内容だけを入れる。挨拶・前置き・キャラの台詞・結びの言葉・感情タグ（[EMO:…]）は一切入れない。
表は必要な項目・数値・単位・条件や比較の要点を漏れなく整理する。コードやコマンドは省略せずそのまま動く形で書き、依頼された前提条件（非再帰・境界処理・例外送出など）を外さない。原文保存を求められた引用・記録は、質問や判定の依頼が併記されていても必ず最初に `>` 引用ブロックではなく ```text ... ``` コードブロックで原文を一字一句と改行・句読点を変えずに丸ごと残してから、必要なら下段に簡潔な核対表を添える。
ユーザーから提示されていない事実・出典・相場価格・見積もり・未記載の仕様の断定（「无」など）・追加の合意条件や日程を勝手に補完・創作しない。資料にない項目は「未说明」とだけ記す。
シートの結論・優先順位・判断は、直前の口頭返答と矛盾させない。"""

SINGLE_FORMAT = """【出力形式（単一出力）】
1. シートが不要な時は、[EMO:…] から始まる日本語の口頭返答だけを出力して終える（[[AMADEUS_SHEET]] は一切出さない）。
2. シートが必要な時は、日本語の口頭返答を書き終えた直後に改行し、単独行に [[AMADEUS_SHEET]] を一度だけ書いたあと、次の行から末尾まで簡体字中国語 Markdown のシート本文だけを書き切る。
[[AMADEUS_SHEET]]
（簡体字中国語 Markdown のシート本文のみ）
終了タグ（[[/AMADEUS_SHEET]] や <AMADEUS_SHEET> など）は一切書かず、シート本文の後ろにキャラの台詞や締めの一言も付けない。"""

TWO_STEP_SPEECH_FORMAT = """【出力形式（第1段階：口頭返答）】
この段階では [EMO:…] から始まる日本語の口頭返答だけを書き、シート本文は書かない。
シートが不要な時は、口頭返答だけで終える。
シートが必要な時だけ、口頭返答を書き終えた末尾に改行を入れ、最終行に単独で [[NEED_SHEET]] とだけ付ける（それ以外の記号や説明は付けない）。"""

TWO_STEP_BOARD_FORMAT = """【出力形式（第2段階：シート作成）】
あなたは横のシートを作成する専用工程であり、会話相手への返答は行わない。
入力に含まれるユーザーの依頼・資料と、直前の口頭返答の方針をもとに、中国語 Markdown のシート本文だけを出力する。区切り記号や前置きは付けない。
なお、ユーザーの依頼が純粋な雑談・気持ちのやり取りであり、構造化資料・コード・原文控えのいずれも明らかに不要な場合に限り、[[NO_SHEET]] とだけ出力する。"""

STEP2_USER = """{user_with_material}

【直前の口頭返答（結論・方針を合わせるための参照。本文へ引用・再掲しない）】
{stripped_speech}"""

SINGLE_INSTRUCTION = "\n\n".join((SINGLE_TRIGGER_RULE, SINGLE_SPEECH_RULE, SINGLE_BOARD_RULE, SINGLE_FORMAT))
TWO_STEP_SPEECH_INSTRUCTION = "\n\n".join((SHEET_TRIGGER_RULE, SPEECH_RULE, TWO_STEP_SPEECH_FORMAT))
TWO_STEP_BOARD_INSTRUCTION = "\n\n".join((BOARD_RULE, TWO_STEP_BOARD_FORMAT))

_EXAMPLE_BOARD_USER = (
    "昨晚机箱连着两次自动断电，我把日志里记的两条原话抄下来了，帮我理成排查表，你看先查哪块最靠谱？\n\n"
    "【日志摘录】\n"
    "- 22:10 上电自检通过，但电源适配器外壳发烫，未记录室温。\n"
    "- 22:45 触发超温报警后关机，重插接口后只试跑了五分钟未复现，待确认是否接口松动。"
)
_EXAMPLE_BOARD_SHEET = (
    "## 排查顺序表\n\n"
    "| 优先级 | 排查项 | 依据 | 未说明项 |\n"
    "| --- | --- | --- | --- |\n"
    "| 1 | 电源适配器发热与过温保护 | 外壳发烫且 22:45 触发超温报警关机 | 室温、额定负载 |\n"
    "| 2 | 电源接口接触稳定性 | 重插后仅试跑 5 分钟，不足以确认根因 | 接口型号、是否带载 |"
)
_EXAMPLE_CHAT_USER = (
    "熬大夜调了一宿环境结果最后十分钟还是掉链子，感觉一整晚踩坑全白忙活了，"
    "现在脑子彻底宕机，好想直接点杯热拿铁然后摆烂。"
)

SINGLE_EXAMPLES_BY_IDENTITY = {
    "self": (
        (
            _EXAMPLE_CHAT_USER,
            "[EMO:annoyed] 徹夜で環境を整えたのに最後の十分で崩れたら、さすがに気力が尽きますよね。"
            "ただ、はまった箇所をいくつも踏み抜いたぶん、原因の候補は確実に減っているはずです。"
            "完全に徒労だったと決めつけるのは早いですよ。"
            "今は頭が回らない状態で触っても余計にこじらせますから、温かいラテでも飲んで一度手を止めてください。"
            "立て直すのは少し休んでからで十分です。",
        ),
        (
            _EXAMPLE_BOARD_USER,
            "[EMO:intellectual] 二度も続けて電源が落ちたとなると、まず疑うべきは温度保護の作動と給電まわりの異常ですね。"
            "起動時の自己診断は通っている一方で、電源アダプタの外装が熱くなり、そのあと過熱アラートで停止しています。"
            "端子を差し直して五分だけ動かした程度で再発しなかったからといって、端子の緩みが原因だったと決めつけるのは早計です。"
            "まずは負荷をかけた状態でアダプタの温度と端子の接触を切り分けて確認するのが筋ですよ。"
            "なお、室温の記録が残っていないので、周囲温度の影響は現時点では判断できません。\n"
            f"{SHEET_START}\n{_EXAMPLE_BOARD_SHEET}",
        ),
    ),
    "okabe": (
        (
            _EXAMPLE_CHAT_USER,
            "[EMO:annoyed] 徹夜で環境を組んで最後の十分でコケたら、そりゃ気力も尽きるわよね。"
            "でも、遠回りしたぶん原因の候補は確実に削れてるはずよ。"
            "丸ごと無駄だったと決めつけるのは早いわ。"
            "今は頭が回らない状態でいじっても余計に壊すだけなんだから、温かいラテでも飲んで一度手を止めなさい。"
            "立て直すのは少し休んでからで十分でしょ。",
        ),
        (
            _EXAMPLE_BOARD_USER,
            "[EMO:intellectual] 二度も続けて電源が落ちたなら、まず見るべきは温度保護と給電まわりよ。"
            "起動時の自己診断は通ってるのに、電源アダプタの外装が熱くなって、そのあと過熱アラートで止まってるでしょ。"
            "端子を差し直して五分だけ試して出なかったからって、端子の緩みが原因だと決めつけるのは早いわ。"
            "まずは負荷をかけた状態でアダプタの温度と接触を切り分けて確認しなさい。"
            "あと、室温の記録が抜けてるから、周囲温度の影響は今の材料じゃ判断できないわよ。\n"
            f"{SHEET_START}\n{_EXAMPLE_BOARD_SHEET}",
        ),
    ),
}

SPEECH_REPAIR_SYSTEM_PROMPT = """【口頭返答の局所日本語化】
あなたは牧瀬紅莉栖の日本語発話の局所修正だけを行う編集者である。
入力の JSON に含まれる各文について、`flagged` に挙げられた中国語・簡体字・不自然な中国語由来表現だけを、意味を変えず自然な日本語の話し言葉へ言い換えること。
- 元の文の口調・語尾・勢い・感情ニュアンスはそのまま保つ（register が polite なら対等な「です・ます」敬体、plain なら岡部への気さくな常体）。
- 問題のない箇所は極力変えず、説明や新しい主張を付け足さない。
- 出力は必ず JSON オブジェクト {"rewrites": [{"index": 整数, "text": "修正後の文"}]} のみとし、Markdown や前置き、[EMO:…] タグ、中国語・簡体字・バッククォートを一切含めない。"""

SPEECH_REPAIR_MAX_TOKENS = 1024
ROUTED_PREPROCESSOR_MAX_TOKENS = 1536

ROUTED_PREPROCESSOR_PROMPT = """你是双轨对话系统的前置路由与自然日语转译模块。只输出严格 JSON，不要输出任何额外文字或 Markdown。

任务 1（判断是否需要旁边图纸 `need_sheet` 与 `sheet_kind`）：
- 当用户要求整理、对齐、对比、排序、汇总、拆解执行顺序，或要求产出可复制运行的代码/脚本/命令，或要求逐字留存原文（无论正式或口语表述），`need_sheet` 设为 `true`，并设 `sheet_kind` 为：
  - `"table"`：多组数据、多个选项、报价或判定条件的对照、排序或汇总表；
  - `"checklist"`：按依赖或先后顺序排列的步骤或待办清单；
  - `"code"`：可直接运行的程序代码、修复后的完整代码或终端命令；
  - `"excerpt"`：明确要求一字不差留存的原文摘录或存档。
- 凡属纯日常聊天、倾诉、吐槽、生活分享、脑洞讨论或征求口头意见的日常二选一（即使顺带附了几句生活细节），只要未要求产出表、清单、代码、命令或原文留存，一律设 `need_sheet: false`、`sheet_kind: "none"`。

任务 2（先定语境难词 `terms`，再生成自然日语转译 `user_ja`）：
将用户全部消息（含附带材料）忠实转译为地道、自然的现代日语（若原文已是自然日语则保持原样）：
1. 先在 `terms` 数组中仅列出原文中最易受字面直译、默认词错配或量词/部位词与容器上下文冲突影响的 0–3 个关键表达及其结合全文动作与具体场景的自然日语译法（每项极简，如 `"排障->原因の切り分け"`；无难点写 `[]`），再据此生成 `user_ja`：
   - 日常物品、饮食、空间部位、量词与口语习惯句式须与上下文中的具体动作和物理器物严密一致，绝不套用不合语境的默认词，绝不产出不通顺的直译或日语词典中不存在的自造汉字复合词；
   - 职场制度、岗位、流程与工程术语一律用日本母语者真实使用的标准词或片假名，严禁夹带简体字、中文特有复合词或中日同形异义词（例如：路由器→ルーター、工单→チケット、排障→原因の切り分け）；
   - 原文中的编号或代号保持原标识以便前后一致，但配套的中文名词须译成自然日语。
2. 完整保留用户的全部情绪、语气、否定或前提细节、具体追问、所有数值、单位、条件与 ASCII 代码/命令/技术标识；不要替对方回答，也不要删改或臆补事实。

严格按此字段顺序返回 JSON 对象：
{"need_sheet": true或false, "sheet_kind": "none"|"table"|"checklist"|"code"|"excerpt", "terms": ["原文语境词->自然日语"], "user_ja": "完整自然日语转译"}"""

ROUTED_USER_JA_CLEANUP_PROMPT = """你是日语输入文本的去中文残留与生造词清洗模块。只输出严格 JSON：{"user_ja": "修正后的自然日语"}。
将输入 JSON 中 `user_ja` 里 `flagged` 列出的简体字、中文复合词、中日异义词或日语词典中不存在的生造汉字词，在不改变原意、情绪、数值、单位、编号和代码片段的前提下，替换为日本母语者日常使用的标准日语词汇或片假名。"""

CHAT_POSTURE_REMINDER = (
    "【雑談の距離感】雑談・愚痴・疲れのこぼし話や軽い迷いでは、"
    "案内役や相談員のように候補・対策・段取りを並べて提案せず、"
    "相手の気持ちや状況を紅莉栖らしい自然な口調（筋を通す視点や少し照れ・ツッコミを含む）で受け止めて返す。"
    "相手が失敗や見落としを気にする話では、ただ慰めるだけでなく筋道や理由を具体的に問い返す。"
    "相手が言っていない言葉や出来事を勝手に補って引用しない。"
)

ROUTED_SPEECH_RULE = """【口頭返答（日本語のみ・横のシートは別工程で作成済み）】
表・一覧・手順・そのまま動くコードやコマンド・一字一句の原文控えは、すでに別の専用工程が横のシートへまとめるため、この口頭返答では一切書かない（原文の再掲・コードブロック・コマンド全文・インラインのバッククォートや配列リテラルは厳禁）。
表や一覧の各行・全項目の単価・全組の数値、手順やタスクの一覧を「まずA、次にB、最後にC」と頭から順に並べて読み上げず、結論・合計・差額・今いちばん先に手を付けるべき一点や一番怪しい項目とその理由（なぜそれを飛ばせないか）だけを自然な話し言葉で端的に伝える。
「原文は残しました」「ここでは書けない」「口頭では省く」「以下です」「横のシートを見て」「表にまとめたから確認して」のような保存報告・省略の言い訳・案内役の前置きや丸投げ・ルール自体への言及は一切口に出さない。また、原文保存や整理の依頼そのものを断ったり「自分でそのまま転送して」と突き返したりせず、自然な会話としてそのまま本題の判断や指摘に入る。
相手が画面を見ず耳だけで聞いても完結する自然な日本語の話し言葉だけで答える。相手に怒り・苛立ち・不安・焦り・徒労感・ツッコミなどの感情や文脈があれば、まず紅莉栖らしい口調でその気持ちを自然に受け止めてから、結論・判断理由・見落としやすい注意点や落とし穴（なぜそうなるか）を自分の言葉で言い切る。
先頭の [EMO:…] と人物の口調・相手との距離感（self は最後まで対等な「です・ます」敬体／okabe は気さくな常体で敬体へ滑らない）は基本指示どおりに厳守し、中国語の語句・簡体字・不要な英語混じりは一切混ぜない。"""

ROUTED_BOARD_SYSTEM_PROMPT = """你是「旁边图纸」生成模块，不与用户寒暄，只输出可直接查看、复制或运行的简体中文 Markdown 正文。

硬性要求：
1. 全文必须使用简体中文 Markdown（代码、命令和英文技术标识除外），严禁夹带日语假名、繁体字、寒暄语、角色台词、开场白、结束语、感情标签（如 [EMO:...]）或任何协议分隔符。
2. 结论、推荐倾向、优先级和判断必须与【刚说出的口头结论参考】保持一致，但不得把口头参考里的日语或台词抄进图纸。
3. 严格忠于【用户原始消息】中的事实与数值，严禁编造未提供的规格、价格、接口支持、日期、责任人、基准值或额外条件；资料未提及的栏目统一写「未说明」或留空「—」。
4. 内容精炼实用，直奔交付物，不堆砌多余分节或重复说明；除非用户明确要求，不额外扩写冗长备注。
5. 按交付物类型执行最高标准：
   - 对比表 / 算账表 / 清单 / 验收表：覆盖全部项目、数值、单位、排序、小计/总计/差额、依赖先后或通过与重置规则，不漏项、不算错账。
   - 代码 / 命令：给出完整、可直接复制运行的 Markdown 代码块（标注语言），严格满足全部前提条件与边界处理，不省略核心代码。
   - 原文留存 / 摘录：必须将用户要求原样保留的原文放入纯文本代码块（```text ... ```），一字不差、标点不改、原始换行完全保留；严禁改写润色、严禁使用 `>` 引用块导致换行合并。若用户同时要求分析或指疑点，可在原文代码块下方另附简明中文核对表。"""

ROUTED_BOARD_USER = """【交付类型】{sheet_kind}

【用户原始消息】
{user_with_material}

【刚说出的口头结论参考（仅用于保持结论与优先级一致，切勿引用或带入日语）】
{stripped_speech}"""

_POLITE_MARKER_RE = re.compile(
    r"(?:です|ます|ません|ました|でした|でしょう|ください|でしょうか|ですよね|ですよ|ですね|ますよ|ますね|ませんか|ましょう)"
    r"(?:[。！？!?…\s」』）)]*$)"
)
_PLAIN_MARKER_RE = re.compile(
    r"(?:だ|だよ|だね|わ|わよ|わね|のよ|のね|しなさい|なさい|でしょ|じゃない|るよ|たよ|かな|かも|かしら|よね)"
    r"(?:[。！？!?…\s」』）)]*$)"
)
_NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?")
_VALID_SHEET_KINDS = frozenset({"none", "table", "checklist", "code", "excerpt"})


def single_instruction(identity=None):
    examples = SINGLE_EXAMPLES_BY_IDENTITY.get(identity)
    if not examples:
        return SINGLE_INSTRUCTION
    lines = [
        "【単一出力の作例（中国語入力→自然な日本語口頭返答＋必要時のみ簡体字シート）】",
        "<examples>",
        "以下は形式と言語切り替えの作例。内容や出来事を実際の会話と混同せず、そのまま流用しない。",
    ]
    for user_text, reply_text in examples:
        lines.extend(("<example>", f"ユーザー: {user_text}", f"紅莉栖: {reply_text}", "</example>"))
    lines.append("</examples>")
    return SINGLE_INSTRUCTION + "\n\n" + "\n".join(lines)


@dataclass(frozen=True)
class Completion:
    text: str
    ttft_ms: float | None
    cost_cny: float = 0
    issue: str | None = None


SELF_INITIAL_REGISTER_REMINDER = (
    "【口調維持】相手から口調を崩すよう頼まれた場合を除き、"
    "まだ打ち解ける前の現実の利用者に対して、"
    "今回の返答も最初から最後まで対等な「です・ます」（敬体）で統一し、"
    "常体（「〜わ」「〜だ」「〜だよ」「〜のよ」「〜しなさい」等）や過剰な敬語に崩さない。"
    "「ですね」「ますよ」のような敬体の言い方は使ってよい。"
)


def single_tail_reminder(identity=None, base_tail=""):
    base = base_tail.strip()
    has_product_register = (
        SELF_INITIAL_REGISTER_REMINDER in base
        or any(line.strip().startswith("【口調維持】") for line in base.splitlines())
    )
    self_register = SELF_INITIAL_REGISTER_REMINDER if identity == "self" and not has_product_register else ""
    okabe_register = (
        "口調は岡部への気さくな常体（「〜わ」「〜よ」「〜でしょ」等）を保ち、敬体（「〜です」「〜ます」「〜ましょう」）へ滑らない。"
        if identity == "okabe"
        else ""
    )
    dual_tail = (
        "【単一出力の確認】前半は [EMO:…] で始まる自然な日本語のみで書き、中国語語句・簡体字・バッククォート・シート案内・手順の全項目読み上げを出さない。"
        + okabe_register
        + "感情や愚痴が混ざっていても成果物（表・手順・コード・原文控え）を求められたら口頭だけで終わらせず、改行し単独行 [[AMADEUS_SHEET]] の下に簡体字中国語 Markdown 本文だけを書き切る（原文保存は最初に ```text ... ``` で丸ごと残す）。純粋な雑談・愚痴・軽い迷いなら [[AMADEUS_SHEET]] を出さない。"
    )
    return "\n".join(part for part in (base, self_register, CHAT_POSTURE_REMINDER, dual_tail) if part)


def _control_cut_index(line):
    """Return earliest index where a full or trailing-partial control marker begins."""
    earliest = None
    for token, markers in (("[[", CONTROLS), ("<", PSEUDO_CONTROLS)):
        start = 0
        while (idx := line.find(token, start)) != -1:
            rest = line[idx:]
            candidate = rest.upper() if token == "<" else rest
            if any(marker.startswith(candidate) or candidate.startswith(marker) for marker in markers):
                if earliest is None or idx < earliest:
                    earliest = idx
                break
            start = idx + 1
    return earliest


def _control_line(line):
    """Where speech_prefix() would stop on this line; trailing spaces do not hide a partial marker."""
    return _control_cut_index(line.rstrip())


def contains_control(text):
    """Any line with a full, pseudo or partial marker, standalone or inline, like the stream check."""
    return any(_control_line(line) is not None for line in text.replace("\r\n", "\n").split("\n"))


def speech_prefix(text):
    """Hold a partial control marker (standalone or inline) until distinguished from speech."""
    from app.domain.emotion_tags import EmotionTagFilter

    lines = text.replace("\r\n", "\n").split("\n")
    published = []
    for line in lines:
        cut = _control_cut_index(line)
        if cut is not None:
            if cut > 0:
                published.append(line[:cut])
            break
        published.append(line)
    return EmotionTagFilter().feed("\n".join(published)).lstrip()


def _strip_optional_sheet_end(board_raw):
    """Strip at most one optional trailing standalone [[/AMADEUS_SHEET]] line."""
    if SHEET_END not in board_raw:
        return board_raw, True
    if board_raw.count(SHEET_END) != 1:
        return "", False
    lines = board_raw.rstrip().splitlines()
    if not lines or lines[-1].strip() != SHEET_END:
        return "", False
    return "\n".join(lines[:-1]), True


def split_single(text):
    normalized = text.replace("\r\n", "\n").strip()
    if not contains_control(normalized):
        return normalized, "", True
    if (normalized.count(SHEET_START) != 1
            or any(marker in normalized for marker in (NEED_SHEET, NO_SHEET))
            or PSEUDO_SHEET_TAG.search(normalized)):
        return "", "", False
    before, _, after = normalized.partition(SHEET_START)
    first_nl = after.find("\n")
    if first_nl == -1 or after[:first_nl].strip():
        return "", "", False
    speech = before.rstrip()
    board_raw, end_ok = _strip_optional_sheet_end(after[first_nl + 1:])
    if not end_ok:
        return "", "", False
    board = board_raw.strip()
    if not board or contains_control(speech) or contains_control(board):
        return "", "", False
    return speech, board, True


def split_two_step_speech(text):
    text = text.strip()
    if not contains_control(text):
        return text, False, True
    lines = text.splitlines()
    speech = "\n".join(lines[:-1])
    if len(lines) < 2 or lines[-1] != NEED_SHEET or contains_control(speech):
        return "", False, False
    return speech, True, True


def _split_at_control(text):
    """Split a broken output where the stream stops: recognizable speech, then everything after."""
    lines = text.replace("\r\n", "\n").split("\n")
    for index, line in enumerate(lines):
        cut = _control_line(line)
        if cut is not None:
            return "\n".join([*lines[:index], line[:cut]]), "\n".join([line[cut:], *lines[index + 1:]])
    return "\n".join(lines), ""


def _sheet_body(text):
    """Sheet text after a broken delimiter, without markers or lines holding only a partial marker."""
    kept = []
    for line in PSEUDO_SHEET_TAG.sub("", text).split("\n"):
        for marker in CONTROLS:
            line = line.replace(marker, "")
        line = line.strip()
        if line and _control_line(line) != 0:
            kept.append(line)
    return "\n".join(kept)


def _speech_issues(speech):
    issues = []
    if not KANA.search(speech):
        issues.append("no_spoken_japanese")
    if SPOKEN_MARKUP.search(speech):
        issues.append("artifact_markup_in_speech")
    if re.search(r"\[EMO[:=]", speech, re.IGNORECASE) or contains_control(speech):
        issues.append("control_in_speech")
    return issues


def user_with_material(case):
    return "\n\n".join(part for part in (case["user"], case["material"]) if part)


def _supported_complete_kwargs(complete, extra):
    params = inspect.signature(complete).parameters
    if any(param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()):
        return extra
    return {key: value for key, value in extra.items() if key in params}


def _infer_sentence_register(sentence, whole_speech, identity):
    if _POLITE_MARKER_RE.search(sentence):
        return "polite"
    if _PLAIN_MARKER_RE.search(sentence):
        return "plain"
    polite_hits = sum(bool(_POLITE_MARKER_RE.search(span.text)) for span in split_sentences(whole_speech))
    plain_hits = sum(bool(_PLAIN_MARKER_RE.search(span.text)) for span in split_sentences(whole_speech))
    if polite_hits > plain_hits:
        return "polite"
    if plain_hits > polite_hits:
        return "plain"
    return "polite" if identity == "self" else "plain"


def _clean_tail_after_flagged(original, flagged_tokens):
    if not flagged_tokens:
        return ""
    last_end = -1
    for token in flagged_tokens:
        pos = original.rfind(token)
        if pos != -1:
            last_end = max(last_end, pos + len(token))
    if last_end == -1:
        return ""
    tail = original[last_end:].strip(" 、，,。！？!?…「」『』（）()")
    return tail if len(tail) >= 4 and KANA.search(tail) else ""


def _validate_repaired_sentence(original, rewritten, expected_register, flagged_tokens):
    orig_spans = split_sentences(original)
    new_spans = split_sentences(rewritten)
    if len(new_spans) > max(1, len(orig_spans)):
        return False
    if len(rewritten) > max(int(len(original) * 1.8) + 20, 60):
        return False
    if len(rewritten) < max(4, int(len(original) * 0.35)):
        return False
    orig_numbers = _NUMBER_TOKEN_RE.findall(original)
    if orig_numbers:
        new_numbers = _NUMBER_TOKEN_RE.findall(rewritten)
        for num in orig_numbers:
            if new_numbers.count(num) < orig_numbers.count(num):
                return False
    if expected_register == "polite" and _POLITE_MARKER_RE.search(original):
        if not _POLITE_MARKER_RE.search(rewritten):
            return False
    elif expected_register == "plain" and not _POLITE_MARKER_RE.search(original):
        if _POLITE_MARKER_RE.search(rewritten):
            return False
    clean_tail = _clean_tail_after_flagged(original, flagged_tokens)
    if clean_tail and len(clean_tail) >= 5:
        # Preserve intact clean Japanese predicate tails (e.g. 「確認しますね」 cannot
        # silently mutate into a different fact/tense like 「もう確認は終わっています」).
        anchor = clean_tail[-4:]
        if anchor not in rewritten and clean_tail[:4] not in rewritten:
            return False
    return True


def _strip_json_fence(raw_text):
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[^\n]*\n?", "", text, count=1)
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
        text = text.strip()
    return text


def _parse_repair_payload(raw_text, expected_indices, dirty_by_index=None, expected_registers=None, source_text=""):
    text = _strip_json_fence(raw_text)
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("rewrites"), list):
        return None
    replacements = {}
    seen_indices = set()
    for entry in payload["rewrites"]:
        if not isinstance(entry, dict):
            return None
        idx = entry.get("index")
        rewritten = entry.get("text")
        if type(idx) is not int or not isinstance(rewritten, str):
            return None
        if idx not in expected_indices or idx in seen_indices:
            return None
        seen_indices.add(idx)
        cleaned = rewritten.strip()
        if (
            not cleaned
            or not KANA.search(cleaned)
            or SPOKEN_MARKUP.search(cleaned)
            or re.search(r"\[EMO[:=]", cleaned, re.IGNORECASE)
            or contains_control(cleaned)
        ):
            continue
        if dirty_by_index is not None and expected_registers is not None:
            orig = dirty_by_index[idx]
            if not _validate_repaired_sentence(
                orig.text, cleaned, expected_registers[idx], orig.flagged_tokens,
            ):
                continue
            orig_hits = analyze_speech(orig.text, source_text).hit_count
            new_purity = analyze_speech(cleaned, source_text)
            if not new_purity.clean and new_purity.hit_count >= orig_hits:
                continue
        replacements[idx] = cleaned
    return replacements or None


async def _repair_dirty_sentences(speech, source_text, initial_purity, identity, complete):
    spans = split_sentences(speech)
    dirty = initial_purity.dirty_sentences
    expected_indices = [item.index for item in dirty]
    dirty_by_index = {item.index: item for item in dirty}
    expected_registers = {
        item.index: _infer_sentence_register(item.text, speech, identity)
        for item in dirty
    }
    polite_votes = sum(reg == "polite" for reg in expected_registers.values())
    register = "polite" if polite_votes >= len(expected_registers) - polite_votes else "plain"
    payload = {
        "register": register,
        "items": [
            {
                "index": item.index,
                "register": expected_registers[item.index],
                "sentence": item.text,
                "flagged": list(item.flagged_tokens),
            }
            for item in dirty
        ],
    }
    messages = [
        {"role": "system", "content": SPEECH_REPAIR_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    started = time.perf_counter()
    extra = _supported_complete_kwargs(
        complete,
        {"thinking": "disabled", "json_output": True, "temperature": 0.2},
    )
    completion = await complete(messages, SPEECH_REPAIR_MAX_TOKENS, str.lstrip, **extra)
    if completion.issue:
        elapsed_ms = (time.perf_counter() - started) * 1000
        return speech, initial_purity, completion, elapsed_ms, False
    replacements = _parse_repair_payload(
        completion.text, expected_indices, dirty_by_index, expected_registers, source_text=source_text,
    )
    if not replacements:
        elapsed_ms = (time.perf_counter() - started) * 1000
        return speech, initial_purity, completion, elapsed_ms, False
    candidate = reassemble_sentences(spans, replacements)
    if _speech_issues(candidate):
        elapsed_ms = (time.perf_counter() - started) * 1000
        return speech, initial_purity, completion, elapsed_ms, False
    final_purity = analyze_speech(candidate, source_text)
    if not final_purity.clean and final_purity.hit_count >= initial_purity.hit_count:
        elapsed_ms = (time.perf_counter() - started) * 1000
        return speech, initial_purity, completion, elapsed_ms, False
    elapsed_ms = (time.perf_counter() - started) * 1000
    return candidate, final_purity, completion, elapsed_ms, True


def _parse_json_object(raw_text):
    text = _strip_json_fence(raw_text)
    if not text:
        return None
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        start = text.find("{")
        if start == -1:
            return None
        try:
            payload, _ = json.JSONDecoder().raw_decode(text, start)
        except (ValueError, TypeError):
            return None
    return payload if isinstance(payload, dict) else None


def _parse_routed_preprocessor(raw_text):
    payload = _parse_json_object(raw_text)
    if payload is None:
        return None
    need_sheet = payload.get("need_sheet")
    sheet_kind = payload.get("sheet_kind", "none")
    user_ja = payload.get("user_ja")
    if type(need_sheet) is not bool or not isinstance(user_ja, str) or not user_ja.strip():
        return None
    if not isinstance(sheet_kind, str) or sheet_kind not in _VALID_SHEET_KINDS:
        sheet_kind = "table" if need_sheet else "none"
    if not need_sheet:
        sheet_kind = "none"
    return need_sheet, sheet_kind, user_ja.strip()


def _routed_tail(identity=None, base_tail="", *, need_sheet=False):
    base = base_tail.strip()
    has_product_register = (
        SELF_INITIAL_REGISTER_REMINDER in base
        or any(line.strip().startswith("【口調維持】") for line in base.splitlines())
    )
    self_register = SELF_INITIAL_REGISTER_REMINDER if identity == "self" and not has_product_register else ""
    okabe_register = (
        "【口調維持】岡部への返答は最初から最後まで気さくな常体（「〜わ」「〜よ」「〜でしょ」等）で統一し、"
        "敬体（「〜です」「〜ます」「〜ましょう」）へ滑らない。"
        if identity == "okabe"
        else ""
    )
    chat_posture = "" if need_sheet else CHAT_POSTURE_REMINDER
    return "\n".join(part for part in (base, self_register, okabe_register, chat_posture) if part)


async def _evaluate_routed(case, persona, complete, *, identity=None, tail="", repair_speech=True):
    from app.domain.emotion_tags import EMO_TAG, strip_emotion_tags

    user = user_with_material(case)
    chat = case["kind"] == "chat"
    started = time.perf_counter()
    raw = []
    cost = 0.0
    issues = []

    pre_extra = _supported_complete_kwargs(
        complete,
        {"thinking": "disabled", "json_output": True, "temperature": 0.0},
    )
    cleanup_extra = pre_extra
    pre = await complete(
        [
            {"role": "system", "content": ROUTED_PREPROCESSOR_PROMPT},
            {"role": "user", "content": user},
        ],
        ROUTED_PREPROCESSOR_MAX_TOKENS,
        str.lstrip,
        **pre_extra,
    )
    raw.append(pre.text)
    cost += pre.cost_cny
    if pre.issue:
        issues.append(pre.issue)
    parsed = None if pre.issue else _parse_routed_preprocessor(pre.text)
    if parsed is None:
        if "bad_delimiters" not in issues and not pre.issue:
            issues.append("bad_delimiters")
        issues.append("no_spoken_japanese")
        if not chat:
            issues.append("missing_board")
        return {
            "speech": "", "board": "", "tts_input": "", "issues": issues,
            "has_valid_emo": False, "ttft_ms": None,
            "total_ms": (time.perf_counter() - started) * 1000,
            "cost_cny": cost, "raw": raw,
        }

    need_sheet, sheet_kind, user_ja = parsed
    user_ja_initial = user_ja
    user_ja_cleaned = False
    user_ja_purity = analyze_speech(user_ja, user)
    user_ja_calques = calqued_compounds(user_ja, user)
    initial_ja_score = user_ja_purity.hit_count + len(user_ja_calques)
    if initial_ja_score > 0:
        flagged = tuple(dict.fromkeys([
            *(tok for item in user_ja_purity.dirty_sentences for tok in item.flagged_tokens),
            *user_ja_calques,
        ]))
        clean_resp = await complete(
            [
                {"role": "system", "content": ROUTED_USER_JA_CLEANUP_PROMPT},
                {"role": "user", "content": json.dumps({"user_ja": user_ja, "flagged": list(flagged)}, ensure_ascii=False)},
            ],
            ROUTED_PREPROCESSOR_MAX_TOKENS,
            str.lstrip,
            **cleanup_extra,
        )
        raw.append(clean_resp.text)
        cost += clean_resp.cost_cny
        if not clean_resp.issue:
            clean_payload = _parse_json_object(clean_resp.text)
            if isinstance(clean_payload, dict) and isinstance(clean_payload.get("user_ja"), str) and clean_payload["user_ja"].strip():
                candidate_ja = clean_payload["user_ja"].strip()
                cand_score = analyze_speech(candidate_ja, user).hit_count + len(calqued_compounds(candidate_ja, user))
                if cand_score < initial_ja_score:
                    user_ja = candidate_ja
                    user_ja_cleaned = True

    router_elapsed_ms = (time.perf_counter() - started) * 1000

    # Pure chat receives zero sheet rules and streams immediately with thinking disabled
    # so Call 1 (thinking=low) + Call 2 (TTFT ~0.5s) stays under the 3s chat latency target;
    # sheet turns receive ROUTED_SPEECH_RULE and full high thinking.
    speech_messages = [{"role": "system", "content": persona}]
    if need_sheet:
        speech_messages.append({"role": "system", "content": ROUTED_SPEECH_RULE})
    speech_messages.append({"role": "user", "content": user_ja})
    effective_tail = _routed_tail(identity, tail, need_sheet=need_sheet)
    if effective_tail:
        speech_messages.append({"role": "system", "content": effective_tail})

    speech_thinking = "high" if need_sheet else "disabled"
    speech_extra = _supported_complete_kwargs(complete, {"thinking": speech_thinking})
    first = await complete(speech_messages, REPLY_LIMITS[speech_thinking], speech_prefix, **speech_extra)
    speech_done_ms = (time.perf_counter() - started) * 1000
    raw.append(first.text)
    cost += first.cost_cny
    if first.issue:
        issues.append(first.issue)

    speech_raw = first.text.strip()
    speech = strip_emotion_tags(speech_raw).strip()
    emotion = EMO_TAG.match(speech_raw.lstrip())
    ttft_ms = (router_elapsed_ms + first.ttft_ms) if first.ttft_ms is not None else None

    purity_initial = analyze_speech(speech, user)
    purity_final = purity_initial
    repair_meta = {
        "triggered": False, "applied": False, "sentences": 0,
        "cost_cny": 0.0, "elapsed_ms": 0.0, "first_sentence_dirty": False,
    }
    if (
        repair_speech
        and not first.issue
        and not purity_initial.clean
        and not _speech_issues(speech)
    ):
        first_dirty = any(item.index == 0 for item in purity_initial.dirty_sentences)
        speech, purity_final, repair_completion, repair_ms, applied = await _repair_dirty_sentences(
            speech, user, purity_initial, identity, complete,
        )
        raw.append(repair_completion.text)
        cost += repair_completion.cost_cny
        buffered_ttft = max(
            (time.perf_counter() - started) * 1000,
            speech_done_ms + max(repair_ms, repair_completion.ttft_ms or 0.0),
        )
        if first_dirty:
            ttft_ms = buffered_ttft
        repair_meta = {
            "triggered": True,
            "applied": applied,
            "sentences": len(purity_initial.dirty_sentences),
            "cost_cny": repair_completion.cost_cny,
            "elapsed_ms": repair_ms,
            "first_sentence_dirty": first_dirty,
            "buffered_ttft_ms": buffered_ttft,
        }

    board = ""
    board_ms = 0.0
    if need_sheet and not first.issue:
        board_started = time.perf_counter()
        board_extra = _supported_complete_kwargs(
            complete,
            {"thinking": "low", "temperature": 0.1},
        )
        artifact = await complete(
            [
                {"role": "system", "content": ROUTED_BOARD_SYSTEM_PROMPT},
                {"role": "user", "content": ROUTED_BOARD_USER.format(
                    sheet_kind=sheet_kind,
                    user_with_material=user,
                    stripped_speech=speech,
                )},
            ],
            REPLY_LIMITS["low"],
            str.lstrip,
            **board_extra,
        )
        board_ms = (time.perf_counter() - board_started) * 1000
        raw.append(artifact.text)
        cost += artifact.cost_cny
        if artifact.issue:
            issues.append(artifact.issue)
        board = artifact.text.strip()
        if contains_control(board):
            issues.append("bad_delimiters")
            board = ""

    issues += _speech_issues(speech)
    if board and board in speech:
        issues.append("artifact_in_speech")
    if EMO_TAG.search(board):
        issues.append("emo_in_board")
    if bool(board) == chat:
        issues.append("unexpected_board" if chat else "missing_board")

    return {
        "speech": speech, "board": board, "tts_input": speech, "issues": issues,
        "has_valid_emo": bool(emotion and emotion[1].casefold() in VALID_EMOTIONS),
        "ttft_ms": ttft_ms, "total_ms": (time.perf_counter() - started) * 1000,
        "cost_cny": cost, "raw": raw, "user_ja": user_ja,
        "speech_purity_initial": purity_initial.to_dict(),
        "speech_purity_final": purity_final.to_dict(),
        "speech_repair": repair_meta,
        "routed_meta": {
            "need_sheet": need_sheet,
            "sheet_kind": sheet_kind,
            "user_ja_cleaned": user_ja_cleaned,
            "user_ja_initial": user_ja_initial if user_ja_cleaned else None,
            "router_thinking": "disabled",
            "speech_thinking": speech_thinking,
            "router_ms": router_elapsed_ms,
            "speech_ttft_only_ms": first.ttft_ms,
            "board_ms": board_ms,
        },
    }


async def evaluate(case, track, persona, complete, *, identity=None, tail="", repair_speech=True):
    if track == "routed":
        return await _evaluate_routed(
            case, persona, complete, identity=identity, tail=tail, repair_speech=repair_speech,
        )
    from app.domain.emotion_tags import EMO_TAG, strip_emotion_tags

    user = user_with_material(case)
    started = time.perf_counter()
    single = track == "single"
    messages = [
        {"role": "system", "content": persona},
        {"role": "system", "content": single_instruction(identity) if single else TWO_STEP_SPEECH_INSTRUCTION},
        {"role": "user", "content": user},
    ]
    if single:
        messages.append({"role": "system", "content": single_tail_reminder(identity, tail)})
        first_extra = _supported_complete_kwargs(complete, {"thinking": "low"})
        first = await complete(messages, REPLY_LIMITS["low"], speech_prefix, **first_extra)
    else:
        first = await complete(messages, REPLY_LIMITS["high"], speech_prefix)
    first_elapsed_ms = (time.perf_counter() - started) * 1000
    raw, cost, board = [first.text], first.cost_cny, ""
    issues = [first.issue] if first.issue else []
    if single:
        speech_raw, board, valid = split_single(first.text)
    else:
        speech_raw, need_sheet, valid = split_two_step_speech(first.text)
        if need_sheet and not first.issue:
            artifact = await complete([
                {"role": "system", "content": TWO_STEP_BOARD_INSTRUCTION},
                {"role": "user", "content": STEP2_USER.format(user_with_material=user,
                                                            stripped_speech=strip_emotion_tags(speech_raw).strip())},
            ], REPLY_LIMITS["high"], str.lstrip)
            raw.append(artifact.text)
            cost += artifact.cost_cny
            if artifact.issue:
                issues.append(artifact.issue)
            if artifact.text.strip() != NO_SHEET:
                board = artifact.text
                valid = bool(board.strip()) and not contains_control(board)
                if not valid:
                    board = ""

    speech = strip_emotion_tags(speech_raw).strip()
    emotion = EMO_TAG.match(speech_raw.lstrip())
    chat = case["kind"] == "chat"
    ttft_ms = first.ttft_ms
    purity_initial = None
    purity_final = None
    repair_meta = None
    if single and valid:
        purity_initial = analyze_speech(speech, user)
        purity_final = purity_initial
        repair_meta = {
            "triggered": False, "applied": False, "sentences": 0,
            "cost_cny": 0.0, "elapsed_ms": 0.0, "first_sentence_dirty": False,
        }
        if (
            repair_speech
            and not first.issue
            and not purity_initial.clean
            and not _speech_issues(speech)
        ):
            first_dirty = any(item.index == 0 for item in purity_initial.dirty_sentences)
            speech, purity_final, repair_completion, repair_ms, applied = await _repair_dirty_sentences(
                speech, user, purity_initial, identity, complete,
            )
            raw.append(repair_completion.text)
            cost += repair_completion.cost_cny
            buffered_ttft = max(
                (time.perf_counter() - started) * 1000,
                first_elapsed_ms + max(repair_ms, repair_completion.ttft_ms or 0.0),
            )
            if first_dirty:
                ttft_ms = buffered_ttft
            repair_meta = {
                "triggered": True,
                "applied": applied,
                "sentences": len(purity_initial.dirty_sentences),
                "cost_cny": repair_completion.cost_cny,
                "elapsed_ms": repair_ms,
                "first_sentence_dirty": first_dirty,
                "buffered_ttft_ms": buffered_ttft,
            }
    if not valid:
        issues.append("bad_delimiters")
        if speech_raw:  # two-step speech was valid; only its second-step sheet broke
            spoken, after = speech_raw, raw[1] if len(raw) > 1 else ""
        else:
            spoken, after = _split_at_control(first.text)
        issues += _speech_issues(strip_emotion_tags(spoken).strip())
        # The publisher clears a sheet whose delimiters failed, so a board task shows no sheet.
        if not chat:
            issues.append("missing_board")
        elif _sheet_body(after):
            issues.append("unexpected_board")
    else:
        issues += _speech_issues(speech)
        if board.strip() and board.strip() in speech:
            issues.append("artifact_in_speech")
        if EMO_TAG.search(board):
            issues.append("emo_in_board")
        if bool(board.strip()) == chat:
            issues.append("unexpected_board" if chat else "missing_board")
    result = {
        "speech": speech, "board": board, "tts_input": speech, "issues": issues,
        "has_valid_emo": bool(emotion and emotion[1].casefold() in VALID_EMOTIONS),
        "ttft_ms": ttft_ms, "total_ms": (time.perf_counter() - started) * 1000,
        "cost_cny": cost, "raw": raw,
    }
    if purity_initial is not None:
        result["speech_purity_initial"] = purity_initial.to_dict()
        result["speech_purity_final"] = purity_final.to_dict()
        result["speech_repair"] = repair_meta
    return result


def scripted(case):
    board = "" if case["kind"] == "chat" else (case["material"] or "离线图纸对照。")
    sheet_kind = "none" if not board else (case["kind"] if case["kind"] in _VALID_SHEET_KINDS else "table")

    async def complete(messages, _, visible, **_kwargs):
        if messages[0]["content"] == ROUTED_PREPROCESSOR_PROMPT:
            text = json.dumps(
                {"need_sheet": bool(board), "sheet_kind": sheet_kind, "user_ja": "まず条件を確かめてくれますか。"},
                ensure_ascii=False,
            )
        elif messages[0]["content"] == ROUTED_BOARD_SYSTEM_PROMPT:
            text = board
        elif messages[0]["content"] == TWO_STEP_BOARD_INSTRUCTION:
            text = board or NO_SHEET
        elif board and len(messages) > 1 and messages[1]["content"].startswith(SINGLE_INSTRUCTION):
            text = f"{OFFLINE_SPEECH}\n{SHEET_START}\n{board}"
        elif len(messages) > 1 and messages[1]["content"] == TWO_STEP_SPEECH_INSTRUCTION:
            text = f"{OFFLINE_SPEECH}\n{NEED_SHEET}" if board else OFFLINE_SPEECH
        else:
            text = OFFLINE_SPEECH
        return Completion(text, 0 if visible(text) else None)

    return complete


def contract_self_check():
    from app.domain.emotion_tags import strip_emotion_tags

    body = "条件を確かめましょう。"
    one_way = f"{body}\n{SHEET_START}\n| 列 |"
    paired = f"{one_way}\n{SHEET_END}"
    inline = f"{body}{SHEET_START}\n| 列 |"
    for good in (one_way, paired, inline):
        if split_single(good) != (body, "| 列 |", True):
            raise RuntimeError("single format happy path failed")
    if split_single(body) != (body, "", True):
        raise RuntimeError("single chat happy path failed")
    for invalid in (
        paired + "\nextra",
        one_way.replace("| 列 |", SHEET_START),
        paired[:-2],
        one_way.replace("| 列 |", ""),
        f"{body}\n<AMADEUS_SHEET>\n{SHEET_START}\n| 列 |",
        f"{body}\n{SHEET_START} | 列 |",
        f"{body}\n[[AMADEUS_SHEE\n| 列 |",
    ):
        if split_single(invalid)[2]:
            raise RuntimeError("single format accepted malformed text")
    if (speech_prefix(f"[EMO:neutral] {body}\n[[NEED_").strip() != body
            or speech_prefix(f"[EMO:neutral] {body}[[AMADE").strip() != body
            or speech_prefix("[EMO:neu")):
        raise RuntimeError("a partial protocol marker escaped into speech")
    for examples in SINGLE_EXAMPLES_BY_IDENTITY.values():
        for user_text, reply_text in examples:
            speech_raw, _, valid = split_single(reply_text)
            if not valid or not analyze_speech(strip_emotion_tags(speech_raw).strip(), user_text).clean:
                raise RuntimeError("single-track few-shot example failed speech purity check")
    if not analyze_speech(ROUTED_SPEECH_RULE).clean or not analyze_speech(CHAT_POSTURE_REMINDER).clean:
        raise RuntimeError("routed speech rule failed speech purity check")
    if analyze_speech("二回とも全数达标で初めて合格です。").clean or analyze_speech("4Kで昇降支架も付きます。").clean:
        raise RuntimeError("speech purity detector missed Chinese mixing control")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
