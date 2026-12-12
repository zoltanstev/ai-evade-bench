"""Judges: free AI-text detectors that run on this computer and score the bench's rounds.

Sapling is the guide: its sentence scores pick what gets rewritten. The judges never steer. They
score the original, every round and the final text, so a run shows whether lowering Sapling's
score also lowers detectors the rewriting never saw (what RAID calls held-out detectors).

Both run offline once ./setup.sh has downloaded them (about 1.9 GB, once):

  GPTTrace Ettin-150M   nakas/gpttrace-ettin150-text-v5e   CC BY-SA 4.0   int8 ONNX, 151 MB
  DeBERTa-ConPara       SES-Lab-OTH/deberta-conpara        MIT            PyTorch, 1.7 GB

Each reads at most 512 tokens, so a longer text is cut into chunks of whole sentences, every chunk
is scored, and the chunk scores are averaged by length. A judge's score is 0 to 1, higher meaning
more AI-like:
  - GPTTrace: its AI probability.
  - ConPara: the model gives a margin, not a probability. The score is that margin squashed around
    the model's own flag line, so 0.5 sits exactly on the line and above it is flagged. The raw
    margin is logged too.

Third-party files are downloaded at pinned versions and never copied into this repository. The two
small text-normalising scripts the models need are checked against the hashes below before use.

  python judges.py --download   fetch the files (setup.sh runs this)
  python judges.py --check      load both judges and score two built-in test paragraphs
"""
import hashlib
import importlib.util
import math
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXTRA_DIR = ROOT / "models"      # downloaded files that don't come from Hugging Face (gitignored)
WINDOW = 512                     # tokens each model reads
CHUNK_TOKENS = 480               # tokens per chunk, leaving room for the special tokens

GPTTRACE = {
    "id": "gpttrace", "label": "GPTTrace Ettin-150M", "license": "CC BY-SA 4.0",
    "repo": "nakas/gpttrace-ettin150-text-v5e", "revision": "9dadc95474b74a7be285866203788a6568b3c216",
    "files": ("onnx/model_quantized.onnx", "tokenizer.json", "normalize.py"),
    "normalize_sha256": "4609c79558e4bed7555cde16c8b1f5a5ef5105a02bf1b5444d2d98306fd27eb5",
}
CONPARA = {
    "id": "conpara", "label": "DeBERTa-ConPara", "license": "MIT",
    "repo": "SES-Lab-OTH/deberta-conpara", "revision": "a5f896f20f14259cf8a966fa4ae2012bd8d80164",
    "files": ("rawguard.pt",),
    "backbone": "microsoft/deberta-v3-large", "backbone_revision": "64a8c8eab3e352a784c658aef62be1662607476f",
    "normalize_url": ("https://raw.githubusercontent.com/SES-Lab-OTH/deberta-conpara/"
                      "b6388ca8b95b75c057f5e6dfa3ee5b7c3f92eced/src/unicode_preprocessing_v2.py"),
    "normalize_file": "conpara/unicode_preprocessing_v2.py",
    "normalize_sha256": "b93a6c43cb061d833d1f0cfca3d0e2f5000672e4a214740a34be75c4386384be",
}
SPECS = (GPTTRACE, CONPARA)


class Missing(Exception):
    """A judge's files aren't downloaded (or don't match): run ./setup.sh."""


def describe():
    """What the judges are, for the run log."""
    return [{"id": s["id"], "label": s["label"], "repo": s["repo"], "revision": s["revision"],
             "license": s["license"], "chunk_tokens": CHUNK_TOKENS} for s in SPECS]


# ---------------------------------------------------------------- files

def _hf(spec, name, local=True):
    from huggingface_hub import hf_hub_download
    try:
        return hf_hub_download(spec["repo"], name, revision=spec["revision"], local_files_only=local)
    except Exception as e:
        if local:
            raise Missing(f"{spec['label']}: {name} is not downloaded (run ./setup.sh)") from e
        raise


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _import_checked(path, sha, name):
    """Import a downloaded helper script, but only the exact version that was reviewed."""
    if _sha256(path) != sha:
        raise Missing(f"{Path(path).name} doesn't match the reviewed version; not loading it "
                      f"(run ./setup.sh to fetch it again)")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def download():
    """Fetch every judge file at its pinned version. Safe to run again."""
    for f in GPTTRACE["files"]:
        _hf(GPTTRACE, f, local=False)
    if _sha256(_hf(GPTTRACE, "normalize.py")) != GPTTRACE["normalize_sha256"]:
        sys.exit("GPTTrace's normalize.py doesn't match the reviewed version; judges not installed.")
    print(f"  {GPTTRACE['label']}: ready")
    for f in CONPARA["files"]:
        _hf(CONPARA, f, local=False)
    from transformers import AutoConfig, AutoTokenizer
    AutoConfig.from_pretrained(CONPARA["backbone"], revision=CONPARA["backbone_revision"])
    AutoTokenizer.from_pretrained(CONPARA["backbone"], revision=CONPARA["backbone_revision"])
    dest = EXTRA_DIR / CONPARA["normalize_file"]
    if not (dest.exists() and _sha256(dest) == CONPARA["normalize_sha256"]):
        import httpx
        r = httpx.get(CONPARA["normalize_url"], timeout=60, follow_redirects=True)
        r.raise_for_status()
        if hashlib.sha256(r.content).hexdigest() != CONPARA["normalize_sha256"]:
            sys.exit("ConPara's normaliser doesn't match the reviewed version; not saved.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(r.content)
    print(f"  {CONPARA['label']}: ready")


# ---------------------------------------------------------------- chunks

_BREAK = re.compile(r"(?<=[.!?…])[\"”’)\]]*\s+|\n\s*")


def _sentences(text):
    """The text cut at sentence and line breaks, every piece kept with its trailing space."""
    out, start = [], 0
    for m in _BREAK.finditer(text):
        out.append(text[start:m.end()])
        start = m.end()
    out.append(text[start:])
    return [s for s in out if s.strip()]


def _chunks(text, count, limit=CHUNK_TOKENS):
    """Whole sentences packed into chunks of about equal size, each under `limit` tokens
    (a single longer sentence becomes its own chunk and is cut at the window)."""
    sents = _sentences(text)
    if not sents:
        return []
    sizes = [max(1, count(s)) for s in sents]
    n = max(1, math.ceil(sum(sizes) / limit))
    target = sum(sizes) / n
    chunks, cur, size = [], [], 0
    for s, k in zip(sents, sizes):
        if cur and (size + k > limit or (size >= target and len(chunks) < n - 1)):
            chunks.append(("".join(cur), size))
            cur, size = [], 0
        cur.append(s)
        size += k
    chunks.append(("".join(cur), size))
    return chunks


def _sigmoid(x):
    return 1.0 / (1.0 + math.exp(-max(-60.0, min(60.0, x))))


class Judge:
    id = label = ""

    def count(self, text):
        raise NotImplementedError

    def margins(self, chunks):
        raise NotImplementedError

    def to_score(self, margin):
        return _sigmoid(margin)

    def score(self, text):
        """{"score": 0-1 (higher = more AI-like), "margin": length-weighted raw margin,
        "chunks": how many chunks, "short": under 75 words (less reliable)}"""
        t = self.normalize(text)
        chunks = _chunks(t, self.count)
        if not chunks:
            return {"score": None, "margin": None, "chunks": 0, "short": True}
        margins = self.margins([c for c, _ in chunks])
        total = sum(k for _, k in chunks)
        return {"score": sum(self.to_score(m) * k for m, (_, k) in zip(margins, chunks)) / total,
                "margin": sum(m * k for m, (_, k) in zip(margins, chunks)) / total,
                "chunks": len(chunks), "short": len(text.split()) < 75}


class GPTTrace(Judge):
    id, label = GPTTRACE["id"], GPTTRACE["label"]

    def __init__(self):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
        p = {f: _hf(GPTTRACE, f) for f in GPTTRACE["files"]}
        self.normalize = _import_checked(p["normalize.py"], GPTTRACE["normalize_sha256"],
                                         "gpttrace_normalize").normalize_text
        self.tok = Tokenizer.from_file(p["tokenizer.json"])
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        self.sess = ort.InferenceSession(p["onnx/model_quantized.onnx"], opts,
                                         providers=["CPUExecutionProvider"])
        self.inputs = [i.name for i in self.sess.get_inputs()]
        self.np = np

    def count(self, text):
        return len(self.tok.encode(text, add_special_tokens=False).ids)

    def margins(self, chunks):
        np, out = self.np, []
        for c in chunks:   # one at a time: no padding, exactly as the model card scores a text
            ids = self.tok.encode(c).ids
            if len(ids) > WINDOW:
                ids = ids[:WINDOW - 1] + ids[-1:]   # keep the closing [SEP], as in training
            feeds = {}
            for name in self.inputs:
                if "mask" in name:
                    feeds[name] = np.ones((1, len(ids)), np.int64)
                elif "type" in name:
                    feeds[name] = np.zeros((1, len(ids)), np.int64)
                else:
                    feeds[name] = np.array([ids], np.int64)
            human, ai = self.sess.run(None, feeds)[0][0]
            out.append(float(ai - human))
        return out


class ConPara(Judge):
    id, label = CONPARA["id"], CONPARA["label"]

    def __init__(self, device="cpu"):
        import torch
        import torch.nn as nn
        from transformers import AutoConfig, AutoModel, AutoTokenizer
        ck_path = _hf(CONPARA, "rawguard.pt")
        norm_path = EXTRA_DIR / CONPARA["normalize_file"]
        if not norm_path.exists():
            raise Missing(f"{self.label}: its normaliser is not downloaded (run ./setup.sh)")
        unicode_normalize = _import_checked(norm_path, CONPARA["normalize_sha256"],
                                            "conpara_unicode").unicode_normalize
        self.normalize = lambda t: re.sub(r"\s+", " ", unicode_normalize(str(t))).strip()
        rev = {"revision": CONPARA["backbone_revision"], "local_files_only": True}
        try:
            cfg = AutoConfig.from_pretrained(CONPARA["backbone"], **rev)
            self.tok = AutoTokenizer.from_pretrained(CONPARA["backbone"], **rev)
        except OSError as e:
            raise Missing(f"{self.label}: the DeBERTa tokenizer is not downloaded (run ./setup.sh)") from e
        # weights_only: the file is unpickled with PyTorch's safe loader, so it can hold tensors and
        # plain values but can't run code. Beside the weights it keeps a few numpy arrays, so the
        # three numpy pieces that rebuild an array are allowed, and nothing else. mmap: read from
        # disk as needed instead of making a second copy in memory.
        import numpy as np
        from numpy._core.multiarray import _reconstruct
        allowed = [(_reconstruct, "numpy.core.multiarray._reconstruct"), np.ndarray, np.dtype,
                   np.dtypes.Int64DType, np.dtypes.Int32DType, np.dtypes.Float64DType,
                   np.dtypes.Float32DType, np.dtypes.BoolDType]   # plain number types, nothing callable
        with torch.serialization.safe_globals(allowed):
            ck = torch.load(ck_path, map_location="cpu", weights_only=True, mmap=True)
        sd = ck["model_state_dict"] if "model_state_dict" in ck else ck
        try:   # every weight comes from the checkpoint: skip the random start values (saves ~13 s)
            from transformers.initialization import no_init_weights
        except ImportError:
            from transformers.modeling_utils import no_init_weights
        model = nn.Module()
        with no_init_weights():
            model.encoder = AutoModel.from_config(cfg)
        model.classifier = nn.Sequential(nn.Linear(1024, 512), nn.GELU(), nn.Dropout(0.1),
                                         nn.Linear(512, 2))
        model.load_state_dict(sd, strict=True)     # strict: a silent mismatch would be a wrong model
        self.threshold = float(ck.get("threshold_margin", 0.0))
        del ck, sd
        self.model = model.to(device).eval()
        self.device, self.torch = device, torch

    def count(self, text):
        return len(self.tok(text, add_special_tokens=False)["input_ids"])

    def margins(self, chunks):
        torch = self.torch
        enc = self.tok(chunks, return_tensors="pt", padding=True, truncation=True, max_length=WINDOW)
        enc.pop("token_type_ids", None)
        enc = enc.to(self.device)
        with torch.inference_mode():
            cls = self.model.encoder(input_ids=enc["input_ids"],
                                     attention_mask=enc["attention_mask"]).last_hidden_state[:, 0]
            logits = self.model.classifier(cls).float()
        return (logits[:, 1] - logits[:, 0]).cpu().tolist()

    def to_score(self, margin):
        return _sigmoid(margin - self.threshold)   # 0.5 = the model's own flag line


def load(device="cpu", report=print):
    """Every judge whose files are present, loaded. One that can't load is reported and left out."""
    out = []
    for cls, kw in ((GPTTrace, {}), (ConPara, {"device": device})):
        t = time.monotonic()
        try:
            out.append(cls(**kw))
            report(f"  judge {cls.label}: loaded in {time.monotonic() - t:.1f}s")
        except Missing as e:
            report(f"  judge {cls.label}: not used ({e})")
        except Exception as e:   # a judge is a view: never stop a run over one
            report(f"  judge {cls.label}: not used (failed to load: {type(e).__name__}: {e})")
    return out


CHECK_TEXTS = {   # made up for this check; not samples
    "AI-style": ("Effective time management is essential for success in today's fast-paced world. "
                 "By prioritizing tasks, setting clear goals, and minimizing distractions, individuals "
                 "can significantly enhance their productivity. Furthermore, regular breaks and a "
                 "healthy work-life balance contribute to sustained performance and overall "
                 "well-being. In conclusion, mastering time management empowers people to achieve "
                 "their objectives while reducing stress and fostering personal growth."),
    "plain": ("We got to the lake late, maybe half past six, and the guy at the gate had already "
              "gone home so we just drove in. Dad swore the campsite was by the big rock. It wasn't. "
              "We ended up pitching the tent in the dark next to a family with three dogs, one of "
              "which barked at every single owl until about midnight. Still, the pancakes the next "
              "morning were the best I've had, burnt edges and all."),
}


def main():
    if "--download" in sys.argv[1:]:
        print("Downloading the judges (about 1.9 GB, once):")
        download()
        return
    if "--check" in sys.argv[1:]:
        judges = load()
        if not judges:
            sys.exit("No judge could be loaded. Run ./setup.sh.")
        for name, text in CHECK_TEXTS.items():
            for j in judges:
                t = time.monotonic()
                r = j.score(text)
                print(f"  {name:8s} {j.label:20s} score {r['score']:.3f}  margin {r['margin']:+.2f}  "
                      f"({time.monotonic() - t:.2f}s)")
        return
    print(__doc__)


if __name__ == "__main__":
    main()
