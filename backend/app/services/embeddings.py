import os
import onnxruntime as ort
from tokenizers import Tokenizer
import numpy as np
from fastapi.concurrency import run_in_threadpool

HF_BASE = "https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/main"
ONNX_URL = f"{HF_BASE}/onnx/model.onnx"
TOKENIZER_URL = f"{HF_BASE}/tokenizer.json"

# LFS pointer files start with this header. Any file smaller than these bounds
# is also treated as invalid (a truncated or pointer download must never be used).
LFS_POINTER_HEADER = b"version https://"
MIN_MODEL_BYTES = 1024 * 1024  # model.onnx is ~133 MB
MIN_TOKENIZER_BYTES = 1000  # tokenizer.json is ~740 KB


def _is_lfs_pointer(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(len(LFS_POINTER_HEADER)) == LFS_POINTER_HEADER
    except OSError:
        return False


class EmbeddingService:
    def __init__(self):
        # Resolve the local path to the ONNX model directory
        self.model_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "models",
            "onnx",
            "baai-bge-small",
        )
        os.makedirs(self.model_dir, exist_ok=True)

        model_path = os.path.join(self.model_dir, "model.onnx")
        tokenizer_path = os.path.join(self.model_dir, "tokenizer.json")

        # Self-healing: if weights are missing or are Git LFS pointers, download them.
        # A bad or truncated download must never silently become the live model: the
        # tokenizer and ONNX session are loaded immediately after and will raise on
        # corrupt files. TODO: pin a SHA-256 for each artifact and verify it here.
        is_model_invalid = (
            not os.path.exists(model_path)
            or _is_lfs_pointer(model_path)
            or os.path.getsize(model_path) < MIN_MODEL_BYTES
        )
        if is_model_invalid:
            print("Local model.onnx is missing or invalid. Downloading actual weights...")
            import urllib.request

            urllib.request.urlretrieve(ONNX_URL, model_path)
            print("Successfully downloaded model.onnx.")

        is_tokenizer_invalid = (
            not os.path.exists(tokenizer_path)
            or _is_lfs_pointer(tokenizer_path)
            or os.path.getsize(tokenizer_path) < MIN_TOKENIZER_BYTES
        )
        if is_tokenizer_invalid:
            print("Local tokenizer.json is missing or invalid. Downloading actual tokenizer...")
            import urllib.request

            urllib.request.urlretrieve(TOKENIZER_URL, tokenizer_path)
            print("Successfully downloaded tokenizer.json.")

        # Load the Hugging Face tokenizer configuration locally
        self.tokenizer = Tokenizer.from_file(tokenizer_path)
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        
        # Configure ONNX Runtime to use CPU execution and single-thread optimization
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        
        self.session = ort.InferenceSession(
            model_path, 
            sess_options=opts, 
            providers=["CPUExecutionProvider"]
        )

    def _embed_batch_sync(self, texts: list[str]) -> list[list[float]]:
        embeddings = []
        for text in texts:
            # Encode inputs using fast Rust tokenizers
            encoded = self.tokenizer.encode(text)

            inputs = {
                "input_ids": np.array([encoded.ids], dtype=np.int64),
                "attention_mask": np.array([encoded.attention_mask], dtype=np.int64),
                "token_type_ids": np.array([encoded.type_ids], dtype=np.int64),
            }

            # Run inference on CPU
            outputs = self.session.run(None, inputs)

            # extract first token [CLS] for BAAI/bge models and normalize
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
        # Prepend query instruction for BGE query-retrieval task
        instruction_text = (
            f"Represent this sentence for searching relevant passages: {text}"
        )
        embeddings = await self.embed_texts([instruction_text])
        return embeddings[0]
