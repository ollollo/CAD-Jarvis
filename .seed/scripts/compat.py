#!/usr/bin/env python3
"""Compatibility matrix validator for (harness, model) pairs with optional `--allow-proxy`."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass

HARNESSES: tuple[str, ...] = ("codex", "claude-code", "antigravity", "dsh")
MODELS: tuple[str, ...] = ("claude", "gpt", "gemini", "grok")

NATIVE_COMPAT: dict[str, tuple[str, ...]] = {
    "codex": ("gpt",),
    "claude-code": ("claude",),
    "antigravity": ("gemini", "claude"),
    "dsh": ("claude", "gpt", "gemini", "grok"),
}

PROXY_COMPAT: dict[str, tuple[str, ...]] = {
    "codex": ("claude", "gemini", "grok"),
    "claude-code": ("gpt", "gemini", "grok"),
    "antigravity": ("gpt", "grok"),
    "dsh": (),
}


@dataclass(frozen=True)
class CompatResult:
    ok: bool
    harness: str
    model: str
    mode: str  # "native" | "proxy" | "invalid"
    reason: str


def validate_pair(harness: str, model: str, allow_proxy: bool = False) -> CompatResult:
    if harness not in HARNESSES:
        return CompatResult(
            ok=False,
            harness=harness,
            model=model,
            mode="invalid",
            reason=f"Unknown harness {harness!r}. Allowed: {', '.join(HARNESSES)}.",
        )
    if model not in MODELS:
        return CompatResult(
            ok=False,
            harness=harness,
            model=model,
            mode="invalid",
            reason=f"Unknown model family {model!r}. Allowed: {', '.join(MODELS)}.",
        )

    if model in NATIVE_COMPAT[harness]:
        return CompatResult(
            ok=True,
            harness=harness,
            model=model,
            mode="native",
            reason=f"{harness} natively supports {model}.",
        )

    if model in PROXY_COMPAT[harness]:
        if allow_proxy:
            return CompatResult(
                ok=True,
                harness=harness,
                model=model,
                mode="proxy",
                reason=f"{harness} supports {model} via proxy routing (--allow-proxy enabled).",
            )
        return CompatResult(
            ok=False,
            harness=harness,
            model=model,
            mode="invalid",
            reason=(
                f"{harness} does not natively support {model}. "
                f"Native models: {', '.join(NATIVE_COMPAT[harness])}. "
                "Pass --allow-proxy to enable proxy routing."
            ),
        )

    return CompatResult(
        ok=False,
        harness=harness,
        model=model,
        mode="invalid",
        reason=f"Pair ({harness}, {model}) is unsupported.",
    )


def format_matrix() -> str:
    header = f"{'Harness':<14} | {'Native':<26} | {'Proxy (--allow-proxy)':<24}"
    sep = "-" * len(header)
    rows = [header, sep]
    for h in HARNESSES:
        native = ", ".join(NATIVE_COMPAT[h])
        proxy = ", ".join(PROXY_COMPAT[h]) or "(all native)"
        rows.append(f"{h:<14} | {native:<26} | {proxy:<24}")
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate (harness, model) compatibility.")
    parser.add_argument("--harness", help=f"Target harness ({', '.join(HARNESSES)})")
    parser.add_argument("--model", help=f"Target model family ({', '.join(MODELS)})")
    parser.add_argument("--allow-proxy", action="store_true", help="Allow non-native models via proxy routing.")
    parser.add_argument("--matrix", action="store_true", help="Print the full compatibility matrix and exit.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args(argv)

    if args.matrix:
        if args.as_json:
            print(json.dumps({"harnesses": HARNESSES, "models": MODELS, "native": NATIVE_COMPAT, "proxy": PROXY_COMPAT}, indent=2))
        else:
            print(format_matrix())
        return 0

    if not args.harness or not args.model:
        parser.error("Provide both --harness and --model, or use --matrix.")

    result = validate_pair(args.harness, args.model, allow_proxy=args.allow_proxy)
    if args.as_json:
        print(json.dumps(asdict(result), indent=2))
    else:
        status = "OK" if result.ok else "ERROR"
        print(f"[{status}] ({result.harness}, {result.model}) [{result.mode}]: {result.reason}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
