"""CPU inference for the local ONNX export of multilingual-e5-small."""
from __future__ import annotations

from hashlib import file_digest
from pathlib import Path

E5_REPOSITORY = "intfloat/multilingual-e5-small"
MODEL_FILE = "model_qint8_avx512_vnni.onnx"
TOKENIZER_FILE = "tokenizer.json"


class OnnxE5:
    def __init__(self, directory: Path) -> None:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model_path = directory / MODEL_FILE
        tokenizer_path = directory / TOKENIZER_FILE
        if not model_path.is_file() or not tokenizer_path.is_file():
            raise FileNotFoundError(f"E5_ONNX_DIR must contain {MODEL_FILE} and {TOKENIZER_FILE}")
        self.np = np
        self.tokenizer = Tokenizer.from_file(str(tokenizer_path))
        pad_id = self.tokenizer.token_to_id("<pad>")
        if pad_id is None:
            raise ValueError("E5 tokenizer is missing its padding token")
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=pad_id, pad_token="<pad>")

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(model_path), sess_options=options, providers=["CPUExecutionProvider"],
        )
        self.inputs = {item.name for item in self.session.get_inputs()}
        if not {"input_ids", "attention_mask"} <= self.inputs <= {
            "input_ids", "attention_mask", "token_type_ids"
        }:
            raise ValueError(f"Unexpected E5 ONNX inputs: {sorted(self.inputs)}")
        if "last_hidden_state" not in {item.name for item in self.session.get_outputs()}:
            raise ValueError("E5 ONNX export must provide last_hidden_state")

        hashes = {}
        for name, path in (("model_sha256", model_path), ("tokenizer_sha256", tokenizer_path)):
            with path.open("rb") as source:
                hashes[name] = file_digest(source, "sha256").hexdigest()
        self.metadata = {
            "model": E5_REPOSITORY, "artifact": f"onnx/{MODEL_FILE}",
            "runtime": f"onnxruntime {ort.__version__}",
            "providers": self.session.get_providers(), **hashes,
        }

    def encode(self, text: str | list[str], *, normalize_embeddings: bool = True):
        np = self.np
        single = isinstance(text, str)
        encoded = self.tokenizer.encode_batch([text] if single else text)
        ids = np.asarray([row.ids for row in encoded], dtype=np.int64)
        mask = np.asarray([row.attention_mask for row in encoded], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feeds["token_type_ids"] = np.asarray([row.type_ids for row in encoded], dtype=np.int64)
        hidden, = self.session.run(["last_hidden_state"], feeds)
        masked = np.where(mask[..., None] != 0, hidden, 0.0)
        pooled = masked.sum(axis=1) / np.maximum(mask.sum(axis=1, keepdims=True), 1)
        if normalize_embeddings:
            lengths = np.linalg.norm(pooled, axis=1, keepdims=True)
            pooled = pooled / np.maximum(lengths, np.finfo(np.float32).eps)
        return pooled[0] if single else pooled
