"""Make the compressed form of the search model, for src/shaula/router/onnx_model.py.

    python benchmark/make_onnx_model.py OUT [--weights avx2|arm64|avx512|avx512_vnni] [--model NAME]

Exports the model to ONNX and stores its weights in 8 bits: multilingual-e5-base goes from
1,058 MB to 265 MB. OUT gets model.onnx, tokenizer.json and shaula_onnx.json; point
SHAULA_ONNX_MODEL at it. Pick the weights for the processor that will run it: avx2 for x86,
arm64 for Arm. Needs sentence-transformers and "optimum[onnxruntime]" on the machine that makes
it, not on the one that runs it. Only models that pool by the mean of their tokens (the e5
family) come out right.
"""
import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from shaula.router.onnx_model import INFO  # noqa: E402

DEFAULT_MODEL = "intfloat/multilingual-e5-base"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--weights", default="avx2", choices=("avx2", "arm64", "avx512", "avx512_vnni"))
    parser.add_argument("--model", default=DEFAULT_MODEL)
    args = parser.parse_args()

    from sentence_transformers import SentenceTransformer, export_dynamic_quantized_onnx_model

    try:
        model = SentenceTransformer(args.model, backend="onnx", local_files_only=True, model_kwargs={"export": True})
    except OSError:
        model = SentenceTransformer(args.model, backend="onnx", model_kwargs={"export": True})
    with tempfile.TemporaryDirectory() as temp:
        model.save_pretrained(temp)
        export_dynamic_quantized_onnx_model(model, args.weights, temp)
        made, = Path(temp, "onnx").glob(f"model_q*_{args.weights}.onnx")
        args.out.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(made, args.out / "model.onnx")
        shutil.copyfile(Path(temp, "tokenizer.json"), args.out / "tokenizer.json")
    tokenizer = model.tokenizer
    info = {"model": args.model, "weights": args.weights, "width": model.get_sentence_embedding_dimension(),
            "pad_id": tokenizer.pad_token_id, "pad_token": tokenizer.pad_token}
    (args.out / INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf8")
    (args.out / "NOTICE.txt").write_text(
        f"Made from {args.model} (see that model's page for its licence), exported to ONNX with its weights "
        "stored in 8 bits.\n", encoding="utf8")
    print(json.dumps({**info, "out": str(args.out), "mb": (args.out / "model.onnx").stat().st_size >> 20}))


if __name__ == "__main__":
    main()
