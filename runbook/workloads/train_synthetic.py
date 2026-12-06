"""SYNTHETIC training job for the real-VM run (N5.1, D-17). Runs inside the pinned pytorch/pytorch container.

A small MLP trained with AdamW on random inputs and random labels for a fixed wall time, in mixed precision (bf16
where the GPU supports it, else fp16 with a gradient scaler). It learns nothing; it exists to load one GPU the way a
training step does (matmuls forward and backward, optimizer state in GPU memory) while the DCGM exporter is scraped.
It stands in for the train-to-serve LoRA job, which is not published yet. Prints one JSON line every 30 s and a
summary line at the end.

    python train_synthetic.py --seconds 480
"""

from __future__ import annotations

import argparse
import json
import time


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seconds", type=float, required=True)
    ap.add_argument("--batch", type=int, default=4096)
    ap.add_argument("--width", type=int, default=4096)
    ap.add_argument("--depth", type=int, default=4)
    ap.add_argument("--classes", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--report-every-s", type=float, default=30.0)
    args = ap.parse_args(argv)

    import torch  # imported here so --help works without torch

    if not torch.cuda.is_available():
        raise SystemExit("train_synthetic: no CUDA device visible (run the container with --gpus all)")
    torch.manual_seed(args.seed)
    dev = torch.device("cuda")
    bf16 = torch.cuda.is_bf16_supported()
    dtype = torch.bfloat16 if bf16 else torch.float16
    layers: list[torch.nn.Module] = []
    for _ in range(args.depth):
        layers += [torch.nn.Linear(args.width, args.width), torch.nn.GELU()]
    model = torch.nn.Sequential(*layers, torch.nn.Linear(args.width, args.classes)).to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=1e-4)
    scaler = torch.amp.GradScaler("cuda", enabled=not bf16)
    loss_fn = torch.nn.CrossEntropyLoss()
    info = {"event": "start", "gpu": torch.cuda.get_device_name(0), "dtype": str(dtype).replace("torch.", ""),
            "params": sum(p.numel() for p in model.parameters()), "batch": args.batch, "seconds": args.seconds,
            "synthetic": True}
    print(json.dumps(info), flush=True)

    t0 = last = time.monotonic()
    steps = 0
    loss = torch.tensor(0.0)
    while time.monotonic() - t0 < args.seconds:
        x = torch.randn(args.batch, args.width, device=dev)
        y = torch.randint(0, args.classes, (args.batch,), device=dev)
        with torch.autocast("cuda", dtype=dtype):
            loss = loss_fn(model(x), y)
        opt.zero_grad(set_to_none=True)
        scaler.scale(loss).backward()
        scaler.step(opt)
        scaler.update()
        steps += 1
        if time.monotonic() - last >= args.report_every_s:
            torch.cuda.synchronize()
            last = time.monotonic()
            print(json.dumps({"event": "progress", "t_s": round(last - t0, 1), "steps": steps,
                              "steps_per_s": round(steps / (last - t0), 3), "loss": round(loss.item(), 4),
                              "max_mem_mib": torch.cuda.max_memory_allocated() // 2**20}), flush=True)
    torch.cuda.synchronize()
    wall = time.monotonic() - t0
    print(json.dumps({"event": "end", "wall_s": round(wall, 1), "steps": steps, "steps_per_s": round(steps / wall, 3),
                      "loss": round(loss.item(), 4), "max_mem_mib": torch.cuda.max_memory_allocated() // 2**20}),
          flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
