"""EMBEDDING math and lazy loading through public EmbeddingAdapter APIs without downloading model weights."""

from __future__ import annotations

import asyncio
import builtins
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest

from app.services.memory import EMBEDDING_REVISION, EmbeddingAdapter


@pytest.fixture
def offline_embedding_model():
    """Use the actual adapter with fake ONNX/tokenizer dependencies below."""


@pytest.fixture
def fake_runtime(monkeypatch, tmp_path):
    sessions: list = []

    class Tokenizer:
        def __init__(self):
            self.max_length = None
            self.texts = []

        @classmethod
        def from_file(cls, path):
            assert path == str(tmp_path / "tokenizer.json")
            return tokenizer

        def enable_truncation(self, max_length):
            self.max_length = max_length

        def encode(self, text):
            self.texts.append(text)
            ids = list(range(max(3, len(text.split()))))
            return SimpleNamespace(ids=ids, attention_mask=[1] * (len(ids) - 1) + [0])

    class Session:
        def __init__(self, path, providers, sess_options=None):
            assert path == str(tmp_path / "onnx/model.onnx")
            assert providers == ["CPUExecutionProvider"]
            self.names = [
                "input_ids",
                "attention_mask",
                "position_ids",
                "past_key_values.0.key",
                "past_key_values.0.value",
            ]
            self.inputs = None
            self.output_dim = 768
            sessions.append(self)

        def get_inputs(self):
            return [SimpleNamespace(name=name, shape=[1, 2, "past", 64]) for name in self.names]

        def run(self, outputs, inputs):
            assert outputs == ["sentence_embedding"]
            assert set(inputs) == set(self.names)
            for name, value in inputs.items():
                if name.startswith("past_key_values."):
                    assert value.shape == (1, 2, 0, 64)
                    assert value.dtype == np.float32
                else:
                    assert value.dtype == np.int64
            np.testing.assert_array_equal(inputs["attention_mask"], 1)
            if "position_ids" in inputs:
                np.testing.assert_array_equal(
                    inputs["position_ids"], np.arange(inputs["input_ids"].shape[1])[None, :]
                )
            self.inputs = inputs
            embedding = np.zeros((1, self.output_dim), dtype=np.float32)
            embedding[0, :2] = [3, 4]
            return [embedding]

    class SessionOptions:
        def add_session_config_entry(self, name, value):
            pass

    tokenizer = Tokenizer()
    monkeypatch.setitem(sys.modules, "tokenizers", SimpleNamespace(Tokenizer=Tokenizer))
    monkeypatch.setitem(
        sys.modules, "onnxruntime", SimpleNamespace(InferenceSession=Session, SessionOptions=SessionOptions)
    )
    (tmp_path / "onnx").mkdir()
    (tmp_path / "onnx/model.onnx").write_bytes(b"fake model")
    (tmp_path / "onnx/model.onnx_data").write_bytes(b"fake weights")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    return EmbeddingAdapter(model_dir=tmp_path), tokenizer, sessions


@pytest.mark.asyncio
async def test_sentence_embedding_and_unit_norm(fake_runtime):
    adapter, _, _ = fake_runtime
    vector = await adapter.encode_passage("first second")
    assert len(vector) == 768
    assert all(type(value) is float for value in vector)
    np.testing.assert_allclose(vector[:2], [0.6, 0.8], atol=1e-7)
    np.testing.assert_array_equal(vector[2:], 0)
    assert np.linalg.norm(vector) == pytest.approx(1)


@pytest.mark.asyncio
async def test_long_input_is_truncated_to_512(fake_runtime):
    adapter, _, sessions = fake_runtime
    await adapter.encode_query("long " * 700)
    assert sessions[-1].inputs["input_ids"].shape == (1, 512)
    assert sessions[-1].inputs["attention_mask"].shape == (1, 512)


@pytest.mark.asyncio
async def test_query_and_passage_prefixes_and_whitespace(fake_runtime):
    adapter, tokenizer, _ = fake_runtime
    await adapter.encode_query("hello world")
    await adapter.encode_passage("first second\u3000")
    assert tokenizer.texts == ["Query: hello world", "Document: first second\u3000"]


def test_concurrent_first_encode_loads_once(fake_runtime, monkeypatch):
    adapter, _, sessions = fake_runtime
    runtime = sys.modules["onnxruntime"]
    session_class = runtime.InferenceSession
    barrier = threading.Barrier(8)

    def slow_session(*args, **kwargs):
        time.sleep(0.02)
        return session_class(*args, **kwargs)

    def encode(_index):
        barrier.wait(timeout=10)
        return asyncio.run(adapter.encode_passage("first second"))

    monkeypatch.setattr(runtime, "InferenceSession", slow_session)
    with ThreadPoolExecutor(max_workers=8) as executor:
        vectors = list(executor.map(encode, range(8)))

    assert len(sessions) == 1
    expected = np.zeros(768)
    expected[:2] = [0.6, 0.8]
    assert len(vectors) == 8
    for vector in vectors:
        np.testing.assert_allclose(vector, expected, atol=1e-7)


@pytest.mark.asyncio
async def test_loading_is_lazy_and_cached(fake_runtime):
    adapter, _, sessions = fake_runtime
    assert len(sessions) == 0
    await adapter.encode_passage("first")
    assert len(sessions) == 1
    await adapter.encode_query("second")
    assert len(sessions) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["onnx/model.onnx", "onnx/model.onnx_data", "tokenizer.json"])
async def test_missing_snapshot_file_explains_source(fake_runtime, missing):
    adapter, _, _ = fake_runtime
    (adapter.model_dir / missing).unlink()
    with pytest.raises(FileNotFoundError) as exc:
        await adapter.encode_passage("first")
    assert missing in str(exc.value)
    assert f"https://huggingface.co/{adapter.model_name}/resolve/{EMBEDDING_REVISION}/{missing}" in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("cache_only", [False, True])
async def test_snapshot_loading_uses_pinned_revision(fake_runtime, monkeypatch, cache_only):
    adapter, _, _ = fake_runtime
    snapshot = adapter.model_dir
    adapter.model_dir = None
    calls = []

    def download(repo_id, filename, revision, local_files_only):
        calls.append((repo_id, filename, revision, local_files_only))
        return str(snapshot / filename)

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(hf_hub_download=download))
    if cache_only:
        await adapter.encode_cached_passage("first second")
    else:
        await adapter.encode_passage("first second")
    assert calls == [
        (adapter.model_name, name, EMBEDDING_REVISION, cache_only)
        for name in ("onnx/model.onnx", "tokenizer.json", "onnx/model.onnx_data")
    ]


@pytest.mark.parametrize("missing", [False, True])
def test_readiness_checks_runtime_without_loading(monkeypatch, missing):
    adapter = EmbeddingAdapter()
    for name in ("onnxruntime", "tokenizers", "sqlite_vec"):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace())
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if missing and name == "onnxruntime":
            raise ImportError("No module named 'onnxruntime'")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    result = adapter.readiness()
    expected = {"ok": not missing, "model": adapter.model_name, "dimensions": 768}
    if missing:
        expected.update(degraded=True, error="No module named 'onnxruntime'")
    else:
        expected["loaded"] = False
    assert result == expected


@pytest.mark.asyncio
async def test_wrong_output_dimension_is_rejected(fake_runtime):
    adapter, _, sessions = fake_runtime
    await adapter.encode_passage("warmup")
    sessions[-1].output_dim = 384
    with pytest.raises(RuntimeError, match="dimension mismatch"):
        await adapter.encode_query("hello")


@pytest.mark.asyncio
async def test_frozen_mode_resolves_bundled_hf_cache_without_huggingface_hub(fake_runtime, monkeypatch, tmp_path):
    adapter, _, _ = fake_runtime
    source_dir = adapter.model_dir
    assert source_dir is not None
    cache_root = tmp_path / "hf_cache"
    snapshot = cache_root / f"models--{adapter.model_name.replace('/', '--')}" / "snapshots" / EMBEDDING_REVISION
    (snapshot / "onnx").mkdir(parents=True)
    for rel in ("onnx/model.onnx", "onnx/model.onnx_data", "tokenizer.json"):
        (snapshot / rel).write_bytes((source_dir / rel).read_bytes())

    # Redirect expected paths inside fake_runtime's assertions by using fresh stubs.
    loaded_paths: list[str] = []
    tokenizer = sys.modules["tokenizers"].Tokenizer
    orig_from_file = tokenizer.from_file

    def from_file_any(cls, path):
        loaded_paths.append(path)
        return orig_from_file(str(source_dir / "tokenizer.json"))

    monkeypatch.setattr(tokenizer, "from_file", classmethod(from_file_any))
    orig_session = sys.modules["onnxruntime"].InferenceSession

    def session_any(path, providers, sess_options=None):
        loaded_paths.append(path)
        return orig_session(str(source_dir / "onnx/model.onnx"), providers, sess_options)

    monkeypatch.setattr(sys.modules["onnxruntime"], "InferenceSession", session_any)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache_root))
    original_import = builtins.__import__

    def block_hf_hub(name, *args, **kwargs):
        if name == "huggingface_hub" or name.startswith("huggingface_hub."):
            raise AssertionError("huggingface_hub must not be imported in frozen mode")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block_hf_hub)
    adapter.model_dir = None

    vector = await adapter.encode_query("frozen cache test")
    assert len(vector) == 768
    assert str(snapshot / "onnx/model.onnx") in loaded_paths
    assert str(snapshot / "tokenizer.json") in loaded_paths

    # Missing file in frozen cache raises a clear FileNotFoundError.
    (snapshot / "tokenizer.json").unlink()
    adapter._model = None
    adapter._tokenizer = None
    with pytest.raises(FileNotFoundError, match="tokenizer.json"):
        await adapter.encode_query("missing frozen file")
