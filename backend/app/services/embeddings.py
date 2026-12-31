import hashlib
import os
import tempfile
import urllib.request

from fastapi.concurrency import run_in_threadpool
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from core.config import getSettings
from core.logging import logger

MODEL_URL = "https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/main/onnx/model.onnx"
TOKENIZER_URL = "https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/main/tokenizer.json"

EXPECTED_MODEL_SHA256 = (
    "af4928a9b98be756aab9ee173511e4ed6c30a4a16b310687cf0901352fbfb13d"
)
EXPECTED_TOKENIZER_SHA256 = (
    "fdc154bbab2030fc5268e7e765203efd3253e38ac176aca0ddf87c0ab78c306a"
)


def sha256_file(path: str) -> str:
    """Compute SHA-256 hex digest of a local file."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download_verified_file(url: str, dest_path: str, expected_sha256: str) -> None:
    """Download a model artifact to a temporary file, verify SHA-256, and swap atomically."""
    dest_dir = os.path.dirname(dest_path)
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir, prefix=".download_", suffix=".tmp")
    os.close(fd)
    try:
        urllib.request.urlretrieve(url, tmp_path)
        actual_sha256 = sha256_file(tmp_path)
        if actual_sha256 != expected_sha256:
            raise RuntimeError(
                f"Checksum mismatch for {os.path.basename(dest_path)}: "
                f"expected {expected_sha256}, got {actual_sha256}"
            )
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def ensure_verified_model_file(
    *,
    path: str,
    url: str,
    expected_sha256: str,
    allow_download: bool,
) -> None:
    """Verify local artifact integrity; optionally download with checksum enforcement."""
    if os.path.exists(path):
        if sha256_file(path) == expected_sha256:
            return
        reason = f"Checksum verification failed for {os.path.basename(path)}"
    else:
        reason = f"Missing model artifact {os.path.basename(path)}"

    if not allow_download:
        raise RuntimeError(
            f"{reason} at '{path}'. Pre-provision verified model files or set "
            "ALLOW_RUNTIME_MODEL_DOWNLOAD=true."
        )

    logger.warning("%s; downloading verified artifact from %s", reason, url)
    _download_verified_file(url, path, expected_sha256)


class EmbeddingService:
    def __init__(self):
        settings = getSettings()
        self.model_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "models",
            "onnx",
            "baai-bge-small",
        )
        os.makedirs(self.model_dir, exist_ok=True)

        model_path = os.path.join(self.model_dir, "model.onnx")
        tokenizer_path = os.path.join(self.model_dir, "tokenizer.json")

        ensure_verified_model_file(
            path=model_path,
            url=MODEL_URL,
            expected_sha256=EXPECTED_MODEL_SHA256,
            allow_download=settings.ALLOW_RUNTIME_MODEL_DOWNLOAD,
        )
        ensure_verified_model_file(
            path=tokenizer_path,
            url=TOKENIZER_URL,
            expected_sha256=EXPECTED_TOKENIZER_SHA256,
            allow_download=settings.ALLOW_RUNTIME_MODEL_DOWNLOAD,
        )

        self.tokenizer = Tokenizer.from_file(tokenizer_path)
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL

        self.session = ort.InferenceSession(
            model_path,
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )

    def _embed_batch_sync(self, texts: list[str]) -> list[list[float]]:
        embeddings = []
        for text in texts:
            encoded = self.tokenizer.encode(text)

            inputs = {
                "input_ids": np.array([encoded.ids], dtype=np.int64),
                "attention_mask": np.array([encoded.attention_mask], dtype=np.int64),
                "token_type_ids": np.array([encoded.type_ids], dtype=np.int64),
            }

            outputs = self.session.run(None, inputs)

            cls_embedding = outputs[0][0][0]
            norm = np.linalg.norm(cls_embedding)
            normalized = (cls_embedding / norm).tolist()
            embeddings.append(normalized)

        return embeddings

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return await run_in_threadpool(self._embed_batch_sync, texts)

    async def embed_query(self, text: str) -> list[float]:
        if not text:
            return []
        instruction_text = (
            f"Represent this sentence for searching relevant passages: {text}"
        )
        embeddings = await self.embed_texts([instruction_text])
        return embeddings[0]
