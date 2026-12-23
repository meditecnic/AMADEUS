# Third-party notices

The root MIT license applies to this project's original source code. Third-party software, models and fonts retain their own licenses. STEINS;GATE characters, names and original materials are not licensed by this project's MIT license.

## Worldline transition runtime

- `desktop/src/worldline-engine/` vendors the procedural WebGL2 runtime from [meditecnic/worldline-transition](https://github.com/meditecnic/worldline-transition), copyright (c) 2026 meditecnic, under MIT. Its original [LICENSE](desktop/src/worldline-engine/LICENSE) and [source/trim notes](desktop/src/worldline-engine/README.vendor.md) are retained. Demo font binaries and recorded media are excluded; the upstream font notices remain in `assets/OFL.txt`.

## Model catalog and protocol adapters

- [models.dev](https://github.com/anomalyco/models.dev/tree/3472c6cf78acd35e94b7af2654441cff51ba82ee) supplies the bundled v2 model metadata. The [MIT notice](backend/vendor/models-dev/LICENSE) accompanies the snapshot.
- The provider catalog and protocol rules adapt code from [magpie](https://github.com/yetone/magpie/tree/639629cbf746905c34929546a8e878d9e986ed84). The [MIT notice](backend/vendor/magpie/LICENSE) accompanies the backend.

## Fonts

- `desktop/public/assets/fonts/s4-ds/`: Oxanium, IBM Plex Mono and Noto Sans CJK families use SIL Open Font License 1.1. Copyright and license text are preserved in [OFL.txt](desktop/public/assets/fonts/s4-ds/OFL.txt).
- The root font file `ShareTechMono-Regular.woff2` also uses SIL Open Font License 1.1. Upstream copyright and license reference: [Share Tech Mono](https://github.com/google/fonts/blob/main/ofl/sharetechmono/OFL.txt).
- `desktop/public/assets/fonts/memory/LXGWNeoXiHei.ttf` uses IPA Font License 1.0. Its [license](desktop/public/assets/fonts/memory/LICENSE.md) and [provenance](desktop/public/assets/fonts/memory/PROVENANCE.md) are preserved.
- Fontsource EB Garamond, Noto Serif JP and Noto Serif SC retain the OFL notices supplied in their npm packages.

## Speech and memory models

- [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) source uses Apache 2.0. Windows installers bundle the official sherpa-onnx 1.13.8 wheels, which statically include [eSpeak NG](https://github.com/csukuangfj/espeak-ng/blob/ed530aa113046142eb5115cf2fc9157854d0ffe1/COPYING) under GPLv3. The installation directory contains the GPLv3 text at `licenses/copyleft/eSpeak-NG-COPYING` and source locations and hashes at `licenses/copyleft/SPEECH-SOURCE.md` and `licenses/copyleft/SPEECH-SOURCE.json`. The corresponding `amadeus-<version>-speech-sources.zip`, generated with `packaging/windows/source_materials.py`, will accompany each version on GitHub Releases. The repository itself does not contain these wheels.
- [SenseVoice](https://github.com/FunAudioLLM/SenseVoice) source uses MIT; official weights have the separate FunASR Model Open Source License v1.1. The [converted sherpa-onnx package](https://k2-fsa.github.io/sherpa/onnx/sense-voice/pretrained.html) is downloaded separately, and its license reference is retained with the model. Model weights are not bundled in the repository.
- Silero VAD uses the [upstream MIT license](https://github.com/snakers4/silero-vad/blob/master/LICENSE); its ONNX file is downloaded separately.
- [jina-embeddings-v5-text-nano-retrieval](https://huggingface.co/jinaai/jina-embeddings-v5-text-nano-retrieval) by Jina AI uses [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/). Windows installers bundle the unmodified fp32 ONNX model, external weights, tokenizer and model card (including its license declaration) at revision `ac5d898c8d382b17167c33e5c8af644a3519b47d`, with attribution. The model card and attribution are retained; the [full license text](https://creativecommons.org/licenses/by-nc/4.0/legalcode) is linked separately. The bundled model is for noncommercial use; contact Jina AI for commercial licensing. Development downloads the same revision on first use.
- [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) uses MIT. It runs as a separate local server; the repository does not vendor or distribute it.
- The optional voice model [TTS-KurisuMakise](https://huggingface.co/bysq/TTS-KurisuMakise) is published by bysq and labeled Apache-2.0 by its uploader. This project does not include or download its weights or any reference audio. The model imitates the voice of the STEINS;GATE character Makise Kurisu; rights in the character, the original recordings and the voice actor's performance belong to their respective owners and are not licensed by this project.

## Installed dependencies

Windows installers place the unified inventory in `licenses/manifest.json`. It records distributed components, versions, sources, installed paths and license-file SHA-256 values. `python/` retains the frozen backend's wheel notices and pinned upstream supplements; `cpython/` contains the base interpreter license and native-library supplements; `vc-runtime/` records the selected Build Tools Redist files, versions and applicable Microsoft terms. `rust/` contains notices from Windows runtime crate dependencies, while `npm/`, `frontend/` and `fonts/` cover production frontend packages, vendored code and fonts. `models/` preserves the bundled Jina AI model card (including its license declaration) and attribution. `copyleft/` contains eSpeak NG's GPLv3 text, speech source locations and hashes, and GCC runtime materials. Missing notice files, version differences and source-verification gaps are listed explicitly in the inventory.

- [ONNX Runtime](https://pypi.org/project/onnxruntime/) uses MIT. Preserve the wheel's license and third-party notices in the installer inventory.
- [Tokenizers](https://github.com/huggingface/tokenizers) uses Apache 2.0. Preserve the wheel's license and notices in the installer inventory.
- NumPy uses BSD-3-Clause. Its wheels may bundle OpenBLAS and GCC runtimes; retain the wheel's complete license inventory and the applicable [GCC runtime exception](https://www.gnu.org/licenses/gcc-exception-3.1.html).
- [Pillow](https://pypi.org/project/pillow/) uses the MIT-CMU license (`LICENSE` in the wheel metadata). Preserve the wheel's license and bundled codec notices in the installer inventory (`licenses/manifest.json` under `python/`).
- [pypdfium2](https://pypi.org/project/pypdfium2/) uses Apache-2.0 or BSD-3-Clause, and its wheel bundles [PDFium](https://pdfium.googlesource.com/pdfium/) (Apache-2.0) with that library's own third-party components. Preserve the license texts in the wheel metadata (`licenses/`) in the installer inventory (`licenses/manifest.json` under `python/`).

MPL 2.0 components include `certifi`, `tqdm`, `cssparser`, `cssparser-macros`, `dtoa-short`, `option-ext` and `selectors`. These licenses apply to the respective components. `r-efi` offers MIT or Apache 2.0 alternatives. `dompurify` offers MPL 2.0 or Apache 2.0 alternatives.

The connection page uses [Lobe Icons](https://github.com/lobehub/lobe-icons) (MIT). Vendor names and marks belong to their owners.

Sheets render Markdown with [Streamdown](https://github.com/vercel/streamdown) and its code, math and CJK plugins (Apache 2.0), highlight code with [Shiki](https://github.com/shikijs/shiki) (MIT), typeset math with [KaTeX](https://github.com/KaTeX/KaTeX) (MIT, including its bundled fonts) and draw diagrams with [Mermaid](https://github.com/mermaid-js/mermaid) (MIT). [DOMPurify](https://github.com/cure53/DOMPurify), which Mermaid uses to sanitize its output, offers MPL 2.0 or Apache 2.0 alternatives. Their license texts are in the installer inventory under `npm/`.

## Evaluation lexicons

- `backend/evals/lexicons/speech_purity_lexicon.zip` bundles derived character and Kanji-word lookup tables used exclusively by the offline/evaluation speech-purity detector (`backend/evals/speech_purity.py`), built from two pinned permissive upstream releases; full license texts and notices are distributed alongside the archive in `backend/evals/lexicons/`:
  - [OpenCC](https://github.com/BYVoid/OpenCC) `ver.1.4.2` (`STCharacters.txt`, `TSCharacters.txt`, `JPShinjitaiCharacters.txt`), copyright BYVoid and contributors, licensed under Apache License 2.0 ([OpenCC-LICENSE.txt](backend/evals/lexicons/OpenCC-LICENSE.txt)).
  - [SudachiDict](https://github.com/WorksApplications/SudachiDict) `v20261015` (`small_lex.csv`), copyright Works Applications Co., Ltd., licensed under Apache License 2.0 ([SudachiDict-LICENSE-2.0.txt](backend/evals/lexicons/SudachiDict-LICENSE-2.0.txt)). `small_lex.csv` incorporates a portion of [UniDic](https://unidic.ninjal.ac.jp/), copyright (c) 2011-2013, The UniDic Consortium, licensed under the BSD 3-Clause License; the complete copyright notice, conditions, and disclaimer are preserved verbatim in [SudachiDict-LEGAL.txt](backend/evals/lexicons/SudachiDict-LEGAL.txt).
