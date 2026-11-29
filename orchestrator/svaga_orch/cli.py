"""Command line: python -m svaga_orch run "<request>" --out runs/demo [--plant-bug]

Defaults: Ollama at http://localhost:11434/v1 with qwen3-coder:30b for every agent, the Docker gate,
and the repair service at SVAGA_REPAIR_URL if set (otherwise repair runs in-process with the same model).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .emitter import Emitter, jsonl_sink, print_sink
from .gate import DockerGateRunner, LocalGateRunner
from .llm import OpenAICompatLLM, RecordingLLM, ScriptedLLM, llm_from_env
from .pipeline import Deps, Options, new_run_id, run_pipeline
from .repair_client import HttpRepairClient, InProcessRepairClient


def _deps(run_id: str, run_dir: Path, args, emit_print: bool = True) -> Deps:
    if args.fixture:
        from .fixtures.inventory import RESPONSES

        llm = ScriptedLLM(RESPONSES)
    else:
        llm = llm_from_env()
    llm = RecordingLLM(llm, run_dir / "llm")  # every prompt and answer, for debugging rejected output
    base_repair = InProcessRepairClient(llm)  # the base model; TypeScript repairs always use it
    repair_client = HttpRepairClient(args.repair_url) if args.repair_url else base_repair
    gate = DockerGateRunner() if args.gate == "docker" else LocalGateRunner()
    sinks = [print_sink] if emit_print else []
    emitter = Emitter(run_id, [*sinks, jsonl_sink(run_dir / "events.jsonl")])
    return Deps(llm=llm, emitter=emitter, gate_runner=gate, repair_client=repair_client, ui_repair_client=base_repair,
                options=Options(max_repair_rounds=args.max_repair_rounds, plant_bug=args.plant_bug,
                                critic=args.critic, failure_judge=not args.no_judge))


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--gate", choices=["docker", "local"], default=os.environ.get("SVAGA_GATE_RUNNER", "docker"))
    p.add_argument("--repair-url", default=os.environ.get("SVAGA_REPAIR_URL"))
    p.add_argument("--max-repair-rounds", type=int, default=2)
    p.add_argument("--plant-bug", action="store_true", help="demo: break create's status code to exercise repair")
    p.add_argument("--critic", action="store_true", help="Tier 2: LLM review after the gate passes (advice only)")
    p.add_argument("--no-judge", action="store_true",
                   help="turn off the failure judge (an LLM that decides whether a failing generated test or the app is wrong)")
    p.add_argument("--fixture", choices=["inventory"], help="use recorded responses instead of a model (tests only)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="svaga_orch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="generate, verify and package one app")
    run.add_argument("request", help="plain-English app request")
    run.add_argument("--out", default=None, help="run folder (default runs/<run id>)")
    _common(run)
    batch = sub.add_parser("batch", help="several requests x repeats, with a summary")
    src = batch.add_mutually_exclusive_group(required=True)
    src.add_argument("--fullstack-bench", type=int, metavar="N", help="first N in-scope FullStack-Bench apps")
    src.add_argument("--fullstack-bench-ids", help="comma-separated FullStack-Bench ids, e.g. 000003,000022")
    src.add_argument("--requests", type=Path, help="text file, one request per line")
    batch.add_argument("--repeats", type=int, default=3)
    batch.add_argument("--out", required=True, type=Path)
    _common(batch)
    snap = sub.add_parser("snapshots", help="the snapshot repair experiment: freeze, replay per model, compare")
    snap_sub = snap.add_subparsers(dest="snap_cmd", required=True)
    fr = snap_sub.add_parser("freeze", help="collect failing-app snapshots from batch runs into one frozen set")
    fr.add_argument("runs", nargs="+", type=Path)
    fr.add_argument("--out", required=True, type=Path)
    fr.add_argument("--language", default="python", help="python (default; the fine-tuned model) or all")
    rp = snap_sub.add_parser("replay", help="send every frozen case to one repair model and score it")
    rp.add_argument("set", type=Path)
    rp.add_argument("--label", required=True, help="model name for the comparison table")
    rp.add_argument("--out", required=True, type=Path)
    rp.add_argument("--gate", choices=["docker", "local"], default=os.environ.get("SVAGA_GATE_RUNNER", "docker"))
    rp.add_argument("--repair-url", default=os.environ.get("SVAGA_REPAIR_URL"),
                    help="repair API serving the model; without it the base model runs in-process")
    cp = snap_sub.add_parser("compare", help="one table across replay folders")
    cp.add_argument("results", nargs="+", type=Path)
    pg = sub.add_parser("pregate-replay", help="run a repair model on the Python pre-gate rejections recorded in past runs")
    pg.add_argument("runs", nargs="+", type=Path, help="batch or run folders (their llm/ recordings are read)")
    pg.add_argument("--label", required=True)
    pg.add_argument("--out", required=True, type=Path)
    pg.add_argument("--repair-url", default=os.environ.get("SVAGA_REPAIR_URL"),
                    help="repair API serving the model; without it the generation model runs in-process")
    je = sub.add_parser("judge-eval", help="replay labelled past failures through the failure judge and score it")
    je.add_argument("cases", type=Path, help="jsonl of labelled failures (runs/judge-eval/cases.jsonl)")
    je.add_argument("--out", required=True, type=Path)
    mu = sub.add_parser("mutants", help="break passing apps SWE-smith style; freeze the caught breaks as repair cases")
    mu_sub = mu.add_subparsers(dest="mu_cmd", required=True)
    mk = mu_sub.add_parser("make", help="mutate the passing apps under the given run folders")
    mk.add_argument("runs", nargs="+", type=Path)
    mk.add_argument("--out", required=True, type=Path)
    mk.add_argument("--per-app", type=int, default=8, help="caught, localized mutants to keep per app")
    mk.add_argument("--max-tries", type=int, default=30, help="gate runs per app at most")
    mk.add_argument("--seed", type=int, default=17)
    mk.add_argument("--gate", choices=["docker", "local"], default=os.environ.get("SVAGA_GATE_RUNNER", "docker"))
    args = ap.parse_args(argv)

    if args.cmd == "pregate-replay":
        from .pregate_repair import replay
        from .repair_client import HttpRepairClient, InProcessRepairClient

        client = HttpRepairClient(args.repair_url) if args.repair_url else InProcessRepairClient(llm_from_env())
        s = replay(args.runs, client, args.out, args.label)
        print(f"{args.label}: {s['fixed']} of {s['cases']} pre-gate rejections fixed by {s['model']}. "
              f"Details: {args.out / 'results.jsonl'}")
        return 0
    if args.cmd == "judge-eval":
        from .judge_eval import run as judge_eval

        s = judge_eval(args.cases, llm_from_env(), args.out)
        print(f"{s['correct']} of {s['cases']} verdicts right; app bugs called test bugs: "
              f"{s['app_bugs_called_test (harmful)']}. Summary: {args.out / 'summary.md'}")
        return 0
    if args.cmd == "mutants":
        from . import mutants

        gate = DockerGateRunner() if args.gate == "docker" else LocalGateRunner()
        m = mutants.make(args.runs, args.out, gate, per_app=args.per_app, max_tries=args.max_tries, seed=args.seed,
                         log=lambda s: print(s, flush=True))
        st = m["stats"]
        found = sum(json.loads((args.out / "cases" / c["id"] / "mutation.json").read_text())["localized_to_broken_function"]
                    for c in m["cases"])
        print(f"{st['kept']} cases from {st['apps']} apps ({st['tried']} mutants tried: {st['not_caught']} not caught by "
              f"the tests, {st['other_check']} failed another check, {st['not_localized']} not localized). "
              f"The localizer found the broken function in {found} of {st['kept']}.")
        return 0

    if args.cmd == "snapshots":
        from . import experiments

        if args.snap_cmd == "freeze":
            m = experiments.freeze(args.runs, args.out, None if args.language == "all" else args.language)
            print(f"froze {len(m['cases'])} cases into {args.out} (set {m['set_sha256'][:12]})")
            return 0
        if args.snap_cmd == "replay":
            base = InProcessRepairClient(RecordingLLM(OpenAICompatLLM(), args.out / "llm"))
            client = HttpRepairClient(args.repair_url) if args.repair_url else base
            gate = DockerGateRunner() if args.gate == "docker" else LocalGateRunner()
            # With a repair API, TypeScript ranges and whole files still go to the base model, as in the pipeline.
            s = experiments.replay(args.set, args.label, client, gate, args.out,
                                   ui_client=base if args.repair_url else None)
            print(f"{args.label}: fixed {s['target_fixed']} of {s['cases']}, regressions {s['regressions']}")
            return 0
        print(experiments.compare(args.results))
        return 0

    if args.cmd == "batch":
        from .batch import fetch_fullstack_bench, load_requests_file, run_batch

        if args.requests:
            requests = load_requests_file(args.requests)
        elif args.fullstack_bench_ids:
            requests = fetch_fullstack_bench(0, ids=[i.strip() for i in args.fullstack_bench_ids.split(",")])
        else:
            requests = fetch_fullstack_bench(args.fullstack_bench)

        def run_one(req: dict, run_dir: Path):
            deps = _deps(new_run_id(), run_dir, args, emit_print=False)
            return run_pipeline(req["request"], run_dir, deps), deps.emitter.events

        summary = run_batch(requests, args.repeats, args.out, run_one)
        print(f"\n{summary['passed']} of {summary['runs']} runs passed. Summary: {args.out / 'summary.md'}")
        return 0

    run_id = new_run_id()
    run_dir = Path(args.out or f"runs/{run_id}")
    result = run_pipeline(args.request, run_dir, _deps(run_id, run_dir, args))
    print(f"\nstatus: {result.status}")
    if result.bundle_path:
        print(f"bundle: {result.bundle_path}")
        print(f"build hash: {result.build_hash}")
    if result.error:
        print(f"error: {result.error}")
    return 0 if result.status == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())
