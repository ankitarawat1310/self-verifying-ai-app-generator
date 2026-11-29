"""Load a model for QLoRA the same way in the smoke run, training and evaluation.

Two things matter on a 16 GB Windows laptop GPU:
- The NVIDIA driver on Windows can quietly borrow system RAM when the card is full. Training then crawls
  instead of failing. `cap_gpu_memory` caps PyTorch at a share of the card, so a run that does not fit
  fails with an out-of-memory error instead.
- peft's prepare_model_for_kbit_training casts the embeddings and output layer to fp32. For Qwen2.5-7B
  (152K-token vocabulary, untied output layer) that is about 1.1B parameters, 4.4 GB in fp32 against 2.2 GB
  in bf16. `prepare(upcast=False)` keeps them in bf16 and only sets up gradient checkpointing.
"""

from __future__ import annotations


def cap_gpu_memory(fraction: float = 0.95) -> int:
    """Cap this process at `fraction` of the card; returns the card's total bytes."""
    import torch

    torch.cuda.set_per_process_memory_fraction(fraction, 0)
    return torch.cuda.get_device_properties(0).total_memory


def count_4bit_layers(model) -> int:
    try:
        import bitsandbytes as bnb
    except ImportError:
        return 0
    return sum(isinstance(m, bnb.nn.Linear4bit) for m in model.modules())


def prepare(model, upcast: bool = False):
    """Freeze the base model and turn on gradient checkpointing; optionally the standard fp32 upcast."""
    kwargs = {"use_reentrant": False}
    if upcast:
        from peft import prepare_model_for_kbit_training

        return prepare_model_for_kbit_training(model, use_gradient_checkpointing=True,
                                               gradient_checkpointing_kwargs=kwargs)
    for p in model.parameters():
        p.requires_grad_(False)
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs=kwargs)
    model.enable_input_require_grads()
    model.train()  # checkpointing only runs in training mode; the Trainer also sets this, a plain loop must too
    return model


def load_4bit(model_id: str, revision: str | None = None):
    """The base model in 4-bit NF4 on GPU 0, with a check that 4-bit loading really happened."""
    import torch
    from transformers import AutoModelForCausalLM, BitsAndBytesConfig

    bnb = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16,
                             bnb_4bit_use_double_quant=True)
    model = AutoModelForCausalLM.from_pretrained(model_id, revision=revision, quantization_config=bnb,
                                                 torch_dtype=torch.bfloat16, device_map={"": 0})
    n4 = count_4bit_layers(model)
    if n4 == 0:
        raise RuntimeError("the model loaded without any 4-bit layers: bitsandbytes is not working in this "
                           "environment (on Windows, try WSL 2)")
    return model, {"layers_4bit": n4, "footprint_gb": round(model.get_memory_footprint() / 2**30, 2),
                   "allocated_after_load_gb": round(torch.cuda.memory_allocated() / 2**30, 2)}


def is_oom(exc: BaseException) -> bool:
    import torch

    if isinstance(exc, torch.cuda.OutOfMemoryError):
        return True
    accel = getattr(torch, "AcceleratorError", None)  # newer torch reports some CUDA OOMs as this
    return accel is not None and isinstance(exc, accel) and "out of memory" in str(exc).lower()
