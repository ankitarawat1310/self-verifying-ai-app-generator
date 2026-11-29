"""Serve a fine-tuned candidate through Ollama (plan Dec 3: register in MLflow, serve via Ollama).

Merges the LoRA adapter into the base weights (on the CPU, about 16 GB of RAM for a 7B model) and writes an
Ollama Modelfile next to them. Ollama imports the merged safetensors and quantizes them itself, so llama.cpp
is not needed. The repair API then uses it with REPAIR_MODEL=<name> (a configuration change only).

    python ml/training/export_ollama.py --model qwen2.5-coder-7b --adapter adapters/qwen2.5-coder-7b/adapter-epoch1 \
        --out exports/svaga-repair-qwen
    ollama create svaga-repair-qwen -q int8 -f exports/svaga-repair-qwen/Modelfile

Ollama's own safetensors import (-q) does not support every architecture (Qwen2 fails with "unsupported MLX
architecture"). Then convert with llama.cpp instead: --llama-cpp <llama.cpp checkout> writes a q8_0 GGUF
(--quant int8) and the Modelfile points at it; create the model without -q.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from svaga_ml.models import by_key  # noqa: E402

# Runtime repair prompts are a localized function plus context, a little longer than the 3072-token training
# examples; 8192 leaves room for the answer.
SERVE_CTX = 8192

# The prompt layout the model was trained on (Hugging Face chat template), written as an Ollama template, so
# serving matches training token for token. Qwen2.5 uses ChatML. Other families rely on Ollama's own
# detection of the template from the imported tokenizer; check `ollama show <name> --template` for those.
TEMPLATES = {
    "qwen2.5-coder-7b": (
        # No "{{-" after a newline here: it would trim the newline ChatML needs between turns.
        '{{- if .System }}<|im_start|>system\n{{ .System }}<|im_end|>\n{{ end }}'
        '{{ range .Messages }}'
        '{{ if eq .Role "user" }}<|im_start|>user\n{{ .Content }}<|im_end|>\n'
        '{{ else if eq .Role "assistant" }}<|im_start|>assistant\n{{ .Content }}<|im_end|>\n'
        '{{ end }}{{ end }}<|im_start|>assistant\n',
        ["<|im_end|>", "<|endoftext|>"],
    ),
    # Rendered from the Hugging Face templates with a system and a user message (checked by check_served.py):
    # Ollama's own guess for Granite was 2 tokens off.
    "granite-3.3-8b": (
        '<|start_of_role|>system<|end_of_role|>{{ .System }}<|end_of_text|>\n'
        '{{ range .Messages }}'
        '{{ if eq .Role "user" }}<|start_of_role|>user<|end_of_role|>{{ .Content }}<|end_of_text|>\n'
        '{{ else if eq .Role "assistant" }}<|start_of_role|>assistant<|end_of_role|>{{ .Content }}<|end_of_text|>\n'
        '{{ end }}{{ end }}<|start_of_role|>assistant<|end_of_role|>',
        ["<|end_of_text|>"],
    ),
    "deepseek-coder-6.7b": (
        '{{ if .System }}{{ .System }}{{ end }}'
        '{{ range .Messages }}'
        '{{ if eq .Role "user" }}### Instruction:\n{{ .Content }}\n'
        '{{ else if eq .Role "assistant" }}### Response:\n{{ .Content }}\n<|EOT|>\n'
        '{{ end }}{{ end }}### Response:\n',
        ["<|EOT|>"],
    ),
}

TOKENIZER_FILES = ["tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "tokenizer.model",
                   "vocab.json", "merges.txt"]


def copy_base_tokenizer(merged: Path, hf_id: str, revision: str | None) -> list[str]:
    """Put the base model's own tokenizer files next to the merged weights. The copy re-saved by transformers 5
    can differ in how it serializes the pre-tokenizer, and llama.cpp then refuses it ("BPE pre-tokenizer was not
    recognized", DeepSeek-Coder). The vocabulary is the same: LoRA training does not change the tokenizer."""
    from huggingface_hub import hf_hub_download

    copied = []
    for name in TOKENIZER_FILES:
        try:
            src = hf_hub_download(hf_id, name, revision=revision)
        except Exception:  # not every model has every file
            continue
        (merged / name).write_bytes(Path(src).read_bytes())
        copied.append(name)
    return copied


def modelfile(base: str, source: str, ctx: int, key: str | None = None) -> str:
    lines = [f"# SVAGA repair agent: {base} + LoRA fine-tune on SWE-smith-py function pairs",
             f"FROM ./{source}", f"PARAMETER num_ctx {ctx}", "PARAMETER temperature 0.1"]
    if key in TEMPLATES:
        template, stops = TEMPLATES[key]
        lines.append(f'TEMPLATE """{template}"""')
        lines += [f"PARAMETER stop {s}" for s in stops]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--adapter", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--revision", default=None, help="base revision; default: the one in the adapter's run.json")
    ap.add_argument("--llama-cpp", type=Path, default=None, help="llama.cpp checkout, only if Ollama cannot import")
    ap.add_argument("--skip-merge", action="store_true", help="reuse <out>/merged from an earlier run")
    ap.add_argument("--base-only", action="store_true",
                    help="serve the base model without the adapter (same revision, template and quantization), "
                         "the not-fine-tuned baseline for the held-out benchmarks; requires --llama-cpp")
    ap.add_argument("--convert-python", type=Path, default=None,
                    help="Python of a venv with llama.cpp's own requirements (transformers 4.57) for the GGUF "
                         "conversion; DeepSeek-Coder's tokenizer is not recognized under transformers 5")
    ap.add_argument("--quant", default="int8",
                    help="Ollama --quantize type (current Ollama: int4, int8, nvfp4, mxfp4, mxfp8); with --llama-cpp a GGUF type such as Q4_K_M")
    args = ap.parse_args()

    import json

    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    cand = by_key(args.model)
    revision = args.revision
    run_json = args.adapter.parent / "run.json"
    if revision is None and run_json.exists():
        revision = json.loads(run_json.read_text()).get("base_revision")  # the exact base it was trained on
    merged = args.out / "merged"
    if args.base_only:
        if not args.llama_cpp:
            raise SystemExit("--base-only converts with llama.cpp: pass --llama-cpp")
        from huggingface_hub import snapshot_download

        merged = Path(snapshot_download(cand.hf_id, revision=revision, allow_patterns=[
            "*.safetensors", "*.json", "tokenizer*", "*.model", "*.txt", "*.jinja"]))
        print(f"base weights (no adapter): {merged}", flush=True)
    elif args.skip_merge and (merged / "config.json").exists():
        print(f"reusing {merged}", flush=True)
    else:
        print(f"merging {args.adapter} into {cand.hf_id}@{(revision or 'latest')[:12]} on the CPU ...", flush=True)
        base = AutoModelForCausalLM.from_pretrained(cand.hf_id, revision=revision, dtype=torch.bfloat16,
                                                    device_map="cpu", low_cpu_mem_usage=True)
        model = PeftModel.from_pretrained(base, str(args.adapter)).merge_and_unload()
        model.save_pretrained(str(merged), safe_serialization=True)
        # LoRA does not change vocabulary. Use the pinned base tokenizer so adapters
        # serialized as Transformers 5 TokenizersBackend also export under the
        # Transformers 4 environment required by the GGUF converter.
        AutoTokenizer.from_pretrained(cand.hf_id, revision=revision).save_pretrained(str(merged))
        training_template = args.adapter / "chat_template.jinja"
        if training_template.exists():
            (merged / "chat_template.jinja").write_bytes(training_template.read_bytes())
        # The converter is a subprocess: retaining the merged 8B model here
        # would needlessly keep ~16 GB resident during GGUF conversion.
        del model, base
        import gc
        gc.collect()
    if not args.base_only:  # the base snapshot already holds its own tokenizer files
        copied = copy_base_tokenizer(merged, cand.hf_id, revision)
        print(f"base tokenizer files in place: {', '.join(copied)}", flush=True)
    source = "merged"
    if args.llama_cpp:
        # convert_hf_to_gguf.py writes q8_0, f16 or bf16 directly; other types need llama-quantize.
        gguf_type = {"int8": "q8_0", "int4": "Q4_K_M"}.get(args.quant, args.quant)
        direct = gguf_type.lower() in ("q8_0", "f16", "bf16")
        outtype = gguf_type.lower() if direct else "f16"
        converted = args.out / f"model-{outtype}.gguf"
        subprocess.run([str(args.convert_python or sys.executable), str(args.llama_cpp / "convert_hf_to_gguf.py"), str(merged), "--outfile",
                        str(converted), "--outtype", outtype, "--use-temp-file"], check=True)
        source = converted.name
        if not direct:
            quantize = next((p for p in args.llama_cpp.rglob("llama-quantize*") if p.is_file()), None)
            if quantize is None:
                raise SystemExit(f"{gguf_type} needs llama-quantize (a llama.cpp release build); or use --quant int8")
            source = f"model-{gguf_type.upper()}.gguf"
            subprocess.run([str(quantize), str(converted), str(args.out / source), gguf_type.upper()], check=True)
    (args.out / "Modelfile").write_text(modelfile(cand.hf_id, source, SERVE_CTX, cand.key), encoding="utf-8")
    name = args.out.name
    quant = "" if args.llama_cpp else f" -q {args.quant}"
    print(f"merged weights: {merged}\nModelfile: {args.out / 'Modelfile'}\nnext:\n"
          f"  ollama create {name}{quant} -f {args.out / 'Modelfile'}")


if __name__ == "__main__":
    main()
